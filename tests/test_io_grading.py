import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.grading import grade_submission
from app.problems import PROBLEMS
from app.strace_parser import parse_strace_log


def _trace(calls):
    return parse_strace_log("\n".join(
        f"{pid} 10:00:01.{index:06d} {call} <0.000010>"
        for index, (pid, call) in enumerate(calls, 1)
    ))


class TestIOGrading(unittest.TestCase):
    def _run_case(self, problem_id, case_index, calls):
        problem = PROBLEMS[problem_id]
        case = problem.cases[case_index]
        status, checks = grade_submission(
            problem, "OK", case.expected_stdout + "\n", _trace(calls), case=case
        )
        return status, {item.id: item.outcome for item in checks}

    def test_file_round_trip_passes_for_short_long_and_empty_input(self):
        problem = PROBLEMS["fs_fd_rw"]
        for index, case in enumerate(problem.cases):
            with self.subTest(case=case.id):
                text = case.stdin_data.rstrip("\n")
                count = len(text)
                transfer = [] if not count else [(100, f'write(3, "{text}", {count}) = {count}')]
                reads = [] if not count else [(100, f'read(3, "{text}", 128) = {count}')]
                calls = [
                    (100, 'openat(AT_FDCWD, "/work/demo.txt", O_RDWR|O_CREAT|O_TRUNC, 0644) = 3'),
                    *transfer,
                    (100, "lseek(3, 0, SEEK_SET) = 0"),
                    *reads,
                    (100, 'read(3, "", 128) = 0'),
                    (100, "close(3) = 0"),
                ]
                self.assertEqual(self._run_case(problem.id, index, calls)[0], "PASSED")

    def test_file_requires_eof_on_the_opened_descriptor(self):
        calls = [
            (100, 'openat(AT_FDCWD, "demo.txt", O_RDWR|O_CREAT|O_TRUNC, 0644) = 3'),
            (100, 'write(3, "OS_FS_OK", 8) = 8'),
            (100, "lseek(3, 0, SEEK_SET) = 0"),
            (100, 'read(3, "OS_FS_OK", 128) = 8'),
            (100, 'read(3, "", 0) = 0'),
            (100, 'read(4, "", 128) = 0'),
            (100, "close(3) = 0"),
        ]
        status, checks = self._run_case("fs_fd_rw", 0, calls)
        self.assertEqual(status, "FAILED")
        self.assertEqual(checks["file_round_trip"], "failed")
        self.assertEqual(checks["file_closed"], "passed")

    def test_correct_text_alone_does_not_pass_the_file_lab(self):
        status, checks = self._run_case("fs_fd_rw", 0, [(100, 'write(1, "FILE=OS_FS_OK", 13) = 13')])
        self.assertEqual(status, "FAILED")
        self.assertEqual(checks["stdout"], "passed")
        self.assertEqual(checks["file_opened"], "failed")

    def test_file_omitting_truncation_loses_only_flag_check(self):
        calls = [
            (100, 'openat(AT_FDCWD, "/work/demo.txt", O_RDWR|O_CREAT, 0644) = 3'),
            (100, 'write(3, "OS_FS_OK", 8) = 8'),
            (100, 'lseek(3, 0, SEEK_SET) = 0'),
            (100, 'read(3, "OS_FS_OK", 128) = 8'),
            (100, 'read(3, "", 128) = 0'),
            (100, 'close(3) = 0'),
        ]
        status, checks = self._run_case("fs_fd_rw", 0, calls)
        self.assertEqual(status, "FAILED")
        self.assertEqual([name for name, result in checks.items() if result == "failed"], ["file_open_flags"])

    def test_file_tracks_partial_writes_and_split_reads(self):
        calls = [
            (100, 'openat(AT_FDCWD, "demo.txt", O_RDWR|O_CREAT|O_TRUNC, 0644) = 3'),
            (100, 'write(3, "OS_FS_OK", 8) = 3'),
            (100, 'write(3, "FS_OK", 5) = 5'),
            (100, 'lseek(3, 0, SEEK_SET) = 0'),
            (100, 'read(3, "OS_FS", 5) = 5'),
            (100, 'read(3, "_OK", 128) = 3'),
            (100, 'read(3, "", 128) = 0'),
            (100, 'close(3) = 0'),
        ]
        self.assertEqual(self._run_case("fs_fd_rw", 0, calls)[0], "PASSED")
        calls[4] = (100, 'read(3, "WRONG", 5) = 5')
        status, checks = self._run_case("fs_fd_rw", 0, calls)
        self.assertEqual(status, "FAILED")
        self.assertEqual(checks["file_round_trip"], "failed")

    def test_pipe_transfers_varying_input_and_reaches_eof(self):
        problem = PROBLEMS["ipc_pipe_comm"]
        for index, case in enumerate(problem.cases):
            with self.subTest(case=case.id):
                text = case.stdin_data.rstrip("\n")
                pieces = [text[:7], text[7:]] if text else []
                writes = [(100, f'write(4, "{part}", {len(part)}) = {len(part)}') for part in pieces]
                reads = [(101, f'read(3, "{part}", 128) = {len(part)}') for part in pieces]
                calls = [
                    (100, "pipe2([3, 4], 0) = 0"),
                    (100, "clone(child_stack=NULL, flags=SIGCHLD) = 101"),
                    (101, "close(4) = 0"),
                    (100, "close(3) = 0"),
                    *writes,
                    (100, "close(4) = 0"),
                    *reads,
                    (101, 'read(3, "", 128) = 0'),
                    (101, "close(3) = 0"),
                    (100, "wait4(101, [{WIFEXITED(s) && WEXITSTATUS(s) == 0}], 0, NULL) = 101"),
                ]
                self.assertEqual(self._run_case(problem.id, index, calls)[0], "PASSED")

    def test_pipe_requires_child_eof_and_actual_reaping(self):
        calls = [
            (100, "pipe2([3, 4], 0) = 0"),
            (100, "fork() = 101"),
            (101, "close(4) = 0"),
            (100, "close(3) = 0"),
            (100, "close(4) = 0"),
            (100, 'read(3, "", 8) = 0'),
            (101, 'read(3, "", 0) = 0'),
            (101, "close(3) = 0"),
            (100, "wait4(101, NULL, WNOHANG, NULL) = 0"),
        ]
        status, checks = self._run_case("ipc_pipe_comm", 2, calls)
        self.assertEqual(status, "FAILED")
        self.assertEqual(checks["pipe_reached_eof"], "failed")
        self.assertEqual(checks["children_reaped"], "failed")

    def test_pipe_accepts_write_before_fork_and_child_read_before_writer_close(self):
        calls = [
            (100, "pipe2([3, 4], 0) = 0"),
            (100, 'write(4, "PING_IPC", 8) = 8'),
            (100, "fork() = 101"),
            (100, "close(3) = 0"),
            (100, "close(4) = 0"),
            (101, 'read(3, "PING_IPC", 128) = 8'),
            (101, "close(4) = 0"),
            (101, 'read(3, "", 128) = 0'),
            (101, "close(3) = 0"),
            (100, "wait4(101, NULL, 0, NULL) = 101"),
        ]
        self.assertEqual(self._run_case("ipc_pipe_comm", 0, calls)[0], "PASSED")
        calls[1] = (100, 'write(4, "PONG_IPC", 8) = 8')
        calls[5] = (101, 'read(3, "PONG_IPC", 128) = 8')
        status, checks = self._run_case("ipc_pipe_comm", 0, calls)
        self.assertEqual(status, "FAILED")
        self.assertEqual(checks["pipe_reached_eof"], "failed")

    def test_pipe_accepts_closing_writer_before_child_inherits_only_reader(self):
        calls = [
            (100, "pipe2([3, 4], 0) = 0"),
            (100, 'write(4, "PING_IPC", 8) = 8'),
            (100, "close(4) = 0"),
            (100, "fork() = 101"),
            (100, "close(3) = 0"),
            (101, 'read(3, "PING_IPC", 128) = 8'),
            (101, 'read(3, "", 128) = 0'),
            (101, "close(3) = 0"),
            (100, "wait4(101, NULL, 0, NULL) = 101"),
        ]
        self.assertEqual(self._run_case("ipc_pipe_comm", 0, calls)[0], "PASSED")

    def test_shared_memory_requires_shared_flag_matching_unmap_and_wait(self):
        calls = [
            (100, "mmap(NULL, 4, PROT_READ|PROT_WRITE, MAP_SHARED|MAP_ANONYMOUS, -1, 0) = 0x7f00"),
            (100, "fork() = 101"),
            (100, "wait4(101, NULL, 0, NULL) = 101"),
            (100, "munmap(0x7f00, 4) = 0"),
            (100, r'write(1, "SHARED=42\n", 10) = 10'),
        ]
        self.assertEqual(self._run_case("mmap_shared_memory", 0, calls)[0], "PASSED")
        wrong_scope = calls.copy()
        wrong_scope[0] = (100, calls[0][1].replace("MAP_SHARED", "MAP_PRIVATE"))
        with self.subTest("private mapping"):
            status, checks = self._run_case("mmap_shared_memory", 0, wrong_scope)
            self.assertEqual(status, "FAILED")
            self.assertEqual(checks["shared_mapping"], "failed")
        wrong_length = calls.copy()
        wrong_length[3] = (100, "munmap(0x7f00, 4096) = 0")
        with self.subTest("different length"):
            status, checks = self._run_case("mmap_shared_memory", 0, wrong_length)
            self.assertEqual(status, "FAILED")
            self.assertEqual(checks["shared_unmapped"], "failed")
        early_output = [calls[0], calls[1], calls[4], calls[2], calls[3]]
        with self.subTest("output before waiting"):
            status, checks = self._run_case("mmap_shared_memory", 0, early_output)
            self.assertEqual(status, "FAILED")
            self.assertEqual(checks["shared_child_observation"], "failed")


if __name__ == "__main__":
    unittest.main()

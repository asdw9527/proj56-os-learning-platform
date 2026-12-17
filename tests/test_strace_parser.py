import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.strace_parser import MAX_TIMELINE_EVENTS, parse_strace_log


class TestStraceParser(unittest.TestCase):
    def test_records_futex_wait_during_timeout(self):
        log = """[pid 101] 10:00:01.000100 openat(AT_FDCWD, "/lib/x86_64-linux-gnu/libc.so.6", O_RDONLY) = 3 <0.000010>
[pid 101] 10:00:01.000500 futex(0x55a1, FUTEX_WAIT_PRIVATE, 2, NULL <unfinished ...>
[pid 102] 10:00:01.000510 futex(0x55a2, FUTEX_WAIT_PRIVATE, 2, NULL <unfinished ...>
"""
        summary = parse_strace_log(log, timed_out=True, exit_code=124)
        self.assertIn("EXECUTION_TIMEOUT", summary.diagnostic_tags)
        self.assertIn("FUTEX_WAIT_TIMEOUT", summary.diagnostic_tags)
        self.assertNotIn("POSSIBLE_MUTEX_DEADLOCK", summary.diagnostic_tags)
        self.assertEqual(summary.filtered_syscalls, 0)  # libc 加载噪声应被过滤

    def test_detect_segfault_and_file_error(self):
        log = """10:00:02.100000 openat(AT_FDCWD, "/root/secret.txt", O_RDONLY) = -1 EACCES (Permission denied) <0.000015>
10:00:02.100100 --- SIGSEGV {si_signo=SIGSEGV, si_code=SEGV_MAPERR, si_addr=NULL} ---
10:00:02.100120 +++ killed by SIGSEGV +++
"""
        summary = parse_strace_log(log, timed_out=False, exit_code=139)
        self.assertIn("FILE_ACCESS_OR_PATH_ERROR", summary.diagnostic_tags)
        self.assertIn("MEMORY_SEGFAULT", summary.diagnostic_tags)
        self.assertEqual(len(summary.failed_syscalls), 1)
        self.assertEqual(summary.failed_syscalls[0]["errno"], "EACCES")

    def test_detect_pipe_blocking(self):
        log = """[pid 201] 10:00:03.000100 pipe2([3, 4], 0) = 0 <0.000010>
[pid 202] 10:00:03.000200 read(3,  <unfinished ...>
"""
        summary = parse_strace_log(log, timed_out=True, exit_code=124)
        self.assertIn("POSSIBLE_PIPE_OR_IO_BLOCKING", summary.diagnostic_tags)

    def test_file_trace_pairs_resumed_calls_by_pid(self):
        log = """101   10:00:01.000100 execve("/work/app", ["/work/app"], 0x7ff) = 0 <0.000025>
102   10:00:01.000200 futex(0x55a1, FUTEX_WAIT_PRIVATE, 2, NULL <unfinished ...>
103   10:00:01.000300 futex(0x55a2, FUTEX_WAIT_PRIVATE, 2, NULL <unfinished ...>
102   10:00:01.000400 <... futex resumed>) = 0 <0.000200>
101   10:00:01.000500 read(3,  <unfinished ...>
101   10:00:01.000600 <... read resumed>"", 1) = 0 <0.000100>
"""
        summary = parse_strace_log(log, timed_out=True, exit_code=124)
        self.assertEqual(summary.syscall_counts, {"execve": 1, "futex": 2, "read": 1})
        self.assertEqual([(item["pid"], item["syscall"]) for item in summary.unfinished_tail], [("103", "futex")])
        self.assertIn("FUTEX_WAIT_TIMEOUT", summary.diagnostic_tags)
        self.assertNotIn("POSSIBLE_PIPE_OR_IO_BLOCKING", summary.diagnostic_tags)

    def test_timeout_keeps_interrupted_wait_as_blocking_evidence(self):
        log = """101   10:00:01.000100 wait4(-1,  <unfinished ...>
101   10:00:06.000200 <... wait4 resumed>0x7ffd, 0, NULL) = ? ERESTARTSYS (To be restarted if SA_RESTART is set) <5.000100>
101   10:00:06.000300 +++ killed by SIGTERM +++
"""
        summary = parse_strace_log(log, timed_out=True, exit_code=124)
        self.assertEqual(summary.syscall_counts["wait4"], 1)
        self.assertEqual(summary.unfinished_tail[0]["pid"], "101")
        self.assertIn("PROCESS_WAIT_TIMEOUT", summary.diagnostic_tags)

    def test_unfinished_futex_wake_does_not_indicate_wait(self):
        log = "[pid 101] 10:00:01.000100 futex(0x55a1, FUTEX_WAKE_PRIVATE, 2 <unfinished ...>"
        summary = parse_strace_log(log, timed_out=True, exit_code=124)
        self.assertEqual(summary.diagnostic_tags, ["EXECUTION_TIMEOUT"])

    def test_futex_value_change_is_not_a_resource_limit(self):
        log = """101 10:00:01.000100 futex(0x55a1, FUTEX_WAIT_PRIVATE, 2, NULL) = -1 EAGAIN (Resource temporarily unavailable)
102 10:00:02.000100 futex(0x55a2, FUTEX_WAIT_PRIVATE, 2, NULL <unfinished ...>
"""
        summary = parse_strace_log(log, timed_out=True, exit_code=124)
        self.assertEqual(summary.diagnostic_tags, ["EXECUTION_TIMEOUT", "FUTEX_WAIT_TIMEOUT"])

    def test_tracks_direct_clone_child_and_resumed_reaping(self):
        log = """100 10:00:01.000100 execve("/work/app", ["/work/app"], 0x7ff) = 0 <0.000025>
100 10:00:01.000200 clone(child_stack=NULL, flags=CLONE_CHILD_CLEARTID|CLONE_CHILD_SETTID|SIGCHLD, child_tidptr=0x7ff) = 101 <0.000015>
101 10:00:01.000300 fork() = 102 <0.000012>
100 10:00:01.000400 clone3({flags=CLONE_VM|CLONE_THREAD, exit_signal=0}, 88) = 103 <0.000011>
100 10:00:01.000500 wait4(101,  <unfinished ...>
101 10:00:01.000600 wait4(102, [{WIFEXITED(s) && WEXITSTATUS(s) == 0}], 0, NULL) = 102 <0.000015>
100 10:00:01.000700 <... wait4 resumed>[{WIFEXITED(s) && WEXITSTATUS(s) == 0}], 0, NULL) = 101 <0.000200>
"""
        summary = parse_strace_log(log)
        self.assertEqual(
            summary.process_lifecycle,
            {"tracked": True, "child_pids": ["101"], "reaped_child_pids": ["101"]},
        )
        self.assertIn("[PROCESS] pid=100 clone() 创建子进程 pid=101", summary.key_events_preview)
        self.assertIn("[PROCESS] pid=100 wait4() 回收子进程 pid=101", summary.key_events_preview)
        self.assertNotIn("POSSIBLE_UNREAPED_CHILD_PROCESS", summary.diagnostic_tags)

    def test_requires_terminal_wait_from_direct_parent(self):
        log = """100 10:00:01.000100 fork() = 101 <0.000012>
100 10:00:01.000200 wait4(101, 0x7ffc, WNOHANG, NULL) = 0 <0.000015>
100 10:00:01.000300 wait4(101, [{WIFSTOPPED(s) && WSTOPSIG(s) == SIGSTOP}], WUNTRACED, NULL) = 101 <0.000015>
100 10:00:01.000400 wait4(101, [{WIFCONTINUED(s)}], WCONTINUED, NULL) = 101 <0.000015>
100 10:00:01.000500 waitid(P_PID, 101, {si_signo=SIGCHLD, si_code=CLD_EXITED, si_pid=101, si_status=0}, WEXITED|WNOWAIT, NULL) = 0 <0.000015>
103 10:00:01.000600 wait4(101, [{WIFEXITED(s) && WEXITSTATUS(s) == 0}], 0, NULL) = 101 <0.000015>
"""
        summary = parse_strace_log(log)
        self.assertEqual(summary.process_lifecycle["child_pids"], ["101"])
        self.assertEqual(summary.process_lifecycle["reaped_child_pids"], [])
        self.assertIn("POSSIBLE_UNREAPED_CHILD_PROCESS", summary.diagnostic_tags)

    def test_accepts_waitid_exit_and_unambiguous_null_wait_status(self):
        log = """100 10:00:01.000100 fork() = 101 <0.000012>
100 10:00:01.000200 vfork() = 102 <0.000012>
100 10:00:01.000300 waitid(P_PID, 101, {si_signo=SIGCHLD, si_code=CLD_EXITED, si_pid=101, si_status=0}, WEXITED, NULL) = 0 <0.000015>
100 10:00:01.000400 wait4(102, NULL, WNOHANG, NULL) = 102 <0.000015>
"""
        summary = parse_strace_log(log)
        self.assertEqual(summary.process_lifecycle["reaped_child_pids"], ["101", "102"])

    def test_lifecycle_requires_pid_scope(self):
        summary = parse_strace_log("10:00:01.000100 fork() = 101 <0.000012>")
        self.assertFalse(summary.process_lifecycle["tracked"])
        self.assertEqual(summary.process_lifecycle["child_pids"], [])

    def test_timeline_contains_process_creation_write_exit_and_resumed_reap(self):
        log = """100 10:00:01.000100 execve("/work/app", ["/work/app"], 0x7ff) = 0 <0.000025>
100 10:00:01.000200 clone(child_stack=NULL, flags=SIGCHLD) = 101 <0.000015>
100 10:00:01.000300 wait4(101,  <unfinished ...>
101 10:00:01.000400 write(1, "CHILD_DONE\\n", 11) = 11 <0.000020>
101 10:00:01.000500 +++ exited with 0 +++
100 10:00:01.000600 <... wait4 resumed>[{WIFEXITED(s) && WEXITSTATUS(s) == 0}], 0, NULL) = 101 <0.000215>
100 10:00:01.000700 write(1, "PARENT_DONE\\n", 12) = 12 <0.000020>
100 10:00:01.000800 +++ exited with 0 +++
"""
        summary = parse_strace_log(log)
        self.assertEqual(summary.main_pid, "100")
        self.assertEqual([event["kind"] for event in summary.timeline],
                         ["exec", "spawn", "write", "exit", "reap", "write", "exit"])
        self.assertEqual(summary.timeline[1]["child_pid"], "101")
        self.assertEqual(summary.timeline[2]["pid"], "101")
        self.assertEqual(summary.timeline[2]["args"], r'1, "CHILD_DONE\n", 11')
        self.assertEqual(summary.timeline[3]["result"], "0")
        self.assertEqual(summary.timeline[4]["child_pid"], "101")
        self.assertEqual(summary.timeline[4]["timestamp"], "10:00:01.000600")
        self.assertEqual(summary.timeline[4]["id"], "trace-6")
        self.assertEqual(summary.to_dict()["timeline"], summary.timeline)
        self.assertNotIn("events", summary.to_dict())

    def test_private_io_events_keep_lseek_pipe_read_eof_and_failures(self):
        log = """100 10:00:01.000100 pipe2([3, 4], 0) = 0 <0.000025>
101 10:00:01.000200 read(3,  <unfinished ...>
100 10:00:01.000300 write(4, ") = 40", 6) = 6 <0.000015>
101 10:00:01.000400 <... read resumed>") = 40", 10) = 6 <0.000015>
100 10:00:01.000500 close(4) = 0 <0.000015>
101 10:00:01.000600 read(3, "", 10) = 0 <0.000015>
100 10:00:01.000700 openat(AT_FDCWD, "/work/demo.txt", O_RDWR|O_CREAT, 0644) = 3 <0.000015>
100 10:00:01.000800 lseek(3, 0, SEEK_SET) = 0 <0.000015>
100 10:00:01.000900 openat(AT_FDCWD, "/work/absent", O_RDONLY) = -1 ENOENT (No such file or directory) <0.000010>
"""
        summary = parse_strace_log(log)
        self.assertEqual([event["syscall"] for event in summary.events],
                         ["pipe2", "write", "read", "close", "read", "openat", "lseek", "openat"])
        self.assertEqual(summary.events[2]["result"], "6")
        self.assertEqual(summary.events[4]["result"], "0")
        self.assertTrue(summary.events[5]["args"].startswith('AT_FDCWD, "/work/demo.txt"'))
        self.assertEqual(summary.events[6]["args"], "3, 0, SEEK_SET")
        self.assertEqual(summary.events[7]["kind"], "error")

    def test_timeline_bounds_entries_and_fields_independently_of_grading(self):
        data = "x" * 300
        log = "\n".join(
            f'100 10:00:01.{index:06d} write(1, "{data}", 300) = 300 <0.000010>'
            for index in range(MAX_TIMELINE_EVENTS + 5)
        )
        summary = parse_strace_log(log)
        self.assertEqual(len(summary.events), MAX_TIMELINE_EVENTS + 5)
        self.assertEqual(len(summary.timeline), MAX_TIMELINE_EVENTS)
        self.assertTrue(summary.timeline_truncated)
        self.assertEqual(summary.timeline[0]["id"], "trace-1")
        self.assertEqual(summary.timeline[-1]["id"], f"trace-{MAX_TIMELINE_EVENTS + 5}")
        self.assertEqual(summary.events[0]["args"], f'1, "{data}", 300')
        self.assertTrue(summary.timeline[0]["args"].endswith("…"))


    def test_gap_keeps_thread_creation_and_current_wait_but_does_not_pair_across_gap(self):
        log = """100 10:00:01.000100 execve("/work/app", ["/work/app"], NULL) = 0
100 10:00:01.000200 clone(child_stack=0xff, flags=CLONE_VM|CLONE_THREAD) = 101
100 10:00:01.000300 clone(child_stack=0xfe, flags=CLONE_VM|CLONE_THREAD) = 102
101 10:00:01.000400 read(3,  <unfinished ...>
--- PROJ56 TRACE GAP ---
101 10:00:03.000100 <... read resumed>"discarded", 9) = 9
102 10:00:03.000200 futex(0x55a1, FUTEX_WAIT_PRIVATE, 2, NULL <unfinished ...>
102 10:00:06.000300 <... futex resumed>) = ? ERESTARTSYS (To be restarted if SA_RESTART is set)
"""
        summary = parse_strace_log(log, timed_out=True, exit_code=124)
        self.assertFalse(summary.process_lifecycle["tracked"])
        self.assertTrue(summary.timeline_truncated)
        self.assertEqual(summary.main_pid, "100")
        self.assertEqual([event["result"] for event in summary.events if event["kind"] == "thread"], ["101", "102"])
        self.assertFalse(any(event["syscall"] == "read" for event in summary.events))
        self.assertIn("FUTEX_WAIT_TIMEOUT", summary.diagnostic_tags)

    def test_futex_eagain_is_retained_without_resource_warning(self):
        log = """100 10:00:01.000100 futex(0x55a1, FUTEX_WAIT_PRIVATE, 2, NULL) = -1 EAGAIN (Resource temporarily unavailable)
"""
        summary = parse_strace_log(log)
        self.assertEqual(summary.failed_syscalls[0]["errno"], "EAGAIN")
        self.assertNotIn("RESOURCE_LIMIT_EXCEEDED", summary.diagnostic_tags)
        summary = parse_strace_log(log + "100 10:00:01.000200 fork() = -1 EAGAIN (Resource temporarily unavailable)")
        self.assertIn("RESOURCE_LIMIT_EXCEEDED", summary.diagnostic_tags)


if __name__ == "__main__":
    unittest.main()

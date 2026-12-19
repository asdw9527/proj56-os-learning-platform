import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.grading import grade_submission
from app.problems import PROBLEMS
from app.strace_parser import TraceSummary, parse_strace_log


def _trace(*calls):
    return parse_strace_log("\n".join(
        f"{pid} 10:00:01.{index:06d} {call}"
        for index, (pid, call) in enumerate(calls, 1)
    ))


FORK = (10, "clone(child_stack=NULL, flags=SIGCHLD) = 20")
REAP = (10, "wait4(20, [{WIFEXITED(s) && WEXITSTATUS(s) == 0}], 0, NULL) = 20")
CHILD_WRITE = (20, r'write(1, "CHILD_DONE\n", 11) = 11')
PARENT_WRITE = (10, r'write(1, "PARENT_DONE\n", 12) = 12')


class ProcessGradingTests(unittest.TestCase):
    def setUp(self):
        self.problem = PROBLEMS["proc_fork_wait"]

    def grade(self, children, reaped):
        trace = TraceSummary()
        trace.process_lifecycle.update(tracked=True, child_pids=children, reaped_child_pids=reaped)
        status, checks = grade_submission(self.problem, "OK", self.problem.expected_stdout, trace)
        return status, {check.id: check.outcome for check in checks}

    def test_passes_with_matching_output_and_reaped_child(self):
        trace = _trace(FORK, CHILD_WRITE, REAP, PARENT_WRITE)
        status, checks = grade_submission(self.problem, "OK", self.problem.expected_stdout, trace)
        self.assertEqual(status, "PASSED")
        self.assertTrue(all(check.outcome == "passed" for check in checks))
        self.assertEqual(checks[-1].id, "process_output_order")
        self.assertEqual(checks[-1].evidence_ids, ("trace-2", "trace-3", "trace-4"))

    def test_requires_parent_stdout_after_a_matching_reap(self):
        trace = _trace(FORK, CHILD_WRITE, PARENT_WRITE, REAP)
        status, checks = grade_submission(self.problem, "OK", self.problem.expected_stdout, trace)
        by_id = {check.id: check.outcome for check in checks}
        self.assertEqual(status, "FAILED")
        self.assertEqual(by_id["stdout"], "passed")
        self.assertEqual(by_id["children_reaped"], "passed")
        self.assertEqual(by_id["process_output_order"], "failed")

    def test_requires_child_to_emit_the_first_marker(self):
        trace = _trace(FORK, REAP, (10, r'write(1, "CHILD_DONE\nPARENT_DONE\n", 23) = 23'))
        status, checks = grade_submission(self.problem, "OK", self.problem.expected_stdout, trace)
        self.assertEqual(status, "FAILED")
        self.assertEqual(checks[-1].outcome, "failed")

    def test_reads_split_stdout_and_vector_writes_after_resumed_wait(self):
        trace = _trace(
            FORK,
            (10, "wait4(20,  <unfinished ...>"),
            (20, r'write(1, "CHILD_", 6) = 6'),
            (20, r'write(1, "DONE\n", 5 <unfinished ...>'),
            (20, "<... write resumed>) = 5 <0.000100>"),
            (10, "<... wait4 resumed>[{WIFEXITED(s) && WEXITSTATUS(s) == 0}], 0, NULL) = 20"),
            (10, r'writev(1, [{iov_base="PARENT_", iov_len=7}, {iov_base="DONE\n", iov_len=5}], 2) = 12'),
        )
        status, checks = grade_submission(self.problem, "OK", self.problem.expected_stdout, trace)
        self.assertEqual(status, "PASSED")
        self.assertEqual(checks[-1].evidence_ids, ("trace-3", "trace-5", "trace-6", "trace-7"))

    def test_matching_output_does_not_override_missing_reap(self):
        status, checks = self.grade(["20", "21"], ["20"])
        self.assertEqual(status, "FAILED")
        self.assertEqual(checks["stdout"], "passed")
        self.assertEqual(checks["children_reaped"], "failed")

    def test_requires_a_child_to_be_created(self):
        status, checks = self.grade([], [])
        self.assertEqual(status, "FAILED")
        self.assertEqual(checks["child_created"], "failed")

    def test_missing_trace_is_an_infrastructure_error_for_process_experiment(self):
        status, checks = grade_submission(self.problem, "OK", self.problem.expected_stdout, TraceSummary())
        self.assertEqual(status, "TRACE_ERROR")
        self.assertEqual(checks[-1].outcome, "unavailable")

    def test_other_experiment_still_grades_standard_output(self):
        problem = PROBLEMS["sched_round_robin"]
        status, checks = grade_submission(problem, "OK", problem.expected_stdout, TraceSummary())
        self.assertEqual(status, "PASSED")
        self.assertEqual([check.id for check in checks], ["stdout"])

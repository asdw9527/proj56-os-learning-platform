import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.grading import grade_submission
from app.problems import PROBLEMS
from app.strace_parser import TraceSummary


class ProcessGradingTests(unittest.TestCase):
    def setUp(self):
        self.problem = PROBLEMS["proc_fork_wait"]

    def grade(self, children, reaped):
        trace = TraceSummary()
        trace.process_lifecycle.update(tracked=True, child_pids=children, reaped_child_pids=reaped)
        status, checks = grade_submission(self.problem, "OK", self.problem.expected_stdout, trace)
        return status, {check.id: check.outcome for check in checks}

    def test_passes_with_matching_output_and_reaped_child(self):
        status, checks = self.grade(["20"], ["20"])
        self.assertEqual(status, "PASSED")
        self.assertEqual(set(checks.values()), {"passed"})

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
        problem = PROBLEMS["mem_safe_alloc"]
        status, checks = grade_submission(problem, "OK", problem.expected_stdout, TraceSummary())
        self.assertEqual(status, "PASSED")
        self.assertEqual([check.id for check in checks], ["stdout"])

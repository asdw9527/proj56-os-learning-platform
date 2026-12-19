import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.grading import grade_submission
from app.problems import PROBLEMS
from app.strace_parser import TraceSummary, parse_strace_log


THREADS = '''\
100 10:00:01.000100 execve("/work/app", ["/work/app"], NULL) = 0
100 10:00:01.000200 clone(child_stack=0xff, flags=CLONE_VM|CLONE_THREAD) = 101
100 10:00:01.000300 clone(child_stack=0xfe, flags=CLONE_VM|CLONE_THREAD) = 102
'''


class LabGradingTests(unittest.TestCase):
    def test_rr_cases_follow_documented_queue_priority(self):
        for case in PROBLEMS["sched_round_robin"].cases:
            with self.subTest(case=case.id):
                numbers = list(map(int, case.stdin_data.split()))
                count, quantum = numbers[:2]
                arrivals = numbers[2::2]
                remaining = numbers[3::2]
                complete = [0] * count
                ready = []
                sequence = []
                task = None
                slice_left = 0
                for tick in range(max(arrivals) + sum(remaining)):
                    ready.extend(i for i in range(count) if arrivals[i] == tick)
                    if task is not None and not slice_left:
                        ready.append(task)
                        task = None
                    if task is None and ready:
                        task = ready.pop(0)
                        slice_left = quantum
                    sequence.append(0 if task is None else task + 1)
                    if task is None:
                        continue
                    remaining[task] -= 1
                    slice_left -= 1
                    if not remaining[task]:
                        complete[task] = tick + 1
                        task = None
                    if all(complete):
                        break
                expected = "RUN=" + ",".join(map(str, sequence)) + "\nDONE=" + ",".join(map(str, complete))
                self.assertEqual(case.expected_stdout, expected)

    def test_rr_grades_selected_case_output(self):
        problem = PROBLEMS["sched_round_robin"]
        case = problem.cases[2]
        status, checks = grade_submission(problem, "OK", case.expected_stdout, TraceSummary(), case=case)
        self.assertEqual(status, "PASSED")
        self.assertEqual(checks[0].id, "stdout")
        status, _ = grade_submission(problem, "OK", problem.expected_stdout, TraceSummary(), case=case)
        self.assertEqual(status, "FAILED")

    def test_both_thread_labs_require_two_observed_worker_threads(self):
        for problem_id in ("thread_mutex_sync", "thread_lock_order"):
            problem = PROBLEMS[problem_id]
            case = problem.cases[1]
            with self.subTest(problem=problem_id):
                status, checks = grade_submission(problem, "OK", case.expected_stdout, parse_strace_log(THREADS), case)
                self.assertEqual(status, "PASSED")
                self.assertEqual(checks[1].id, "worker_threads_started")
                self.assertEqual(checks[1].evidence_ids, ("trace-2", "trace-3"))
                one_thread = parse_strace_log("\n".join(THREADS.splitlines()[:2]))
                status, _ = grade_submission(problem, "OK", case.expected_stdout, one_thread, case)
                self.assertEqual(status, "FAILED")

    def test_memory_checks_empty_and_upper_bound_inputs(self):
        problem = PROBLEMS["mem_safe_alloc"]
        for case in (problem.cases[1], problem.cases[-1]):
            with self.subTest(case=case.id):
                count = int(case.stdin_data)
                self.assertEqual(case.expected_stdout, f"SUM={sum(range(1, count + 1))}")
                status, checks = grade_submission(problem, "OK", case.expected_stdout, TraceSummary(), case,
                                                  heap_api_evidence=True)
                self.assertEqual(status, "PASSED")
                self.assertEqual([check.id for check in checks], ["stdout", "heap_api"])

    def test_memory_requires_heap_api_evidence_even_with_correct_sum(self):
        problem = PROBLEMS["mem_safe_alloc"]
        for evidence, expected, outcome in ((False, "FAILED", "failed"), (None, "TRACE_ERROR", "unavailable")):
            with self.subTest(evidence=evidence):
                status, checks = grade_submission(problem, "OK", problem.expected_stdout, TraceSummary(),
                                                  heap_api_evidence=evidence)
                self.assertEqual(status, expected)
                self.assertEqual(checks[-1].outcome, outcome)

    def test_threads_remain_gradable_with_an_omitted_trace_middle(self):
        trace = parse_strace_log(THREADS + "--- PROJ56 TRACE GAP ---\n"
                                 "102 10:00:02.000100 +++ exited with 0 +++\n")
        problem = PROBLEMS["thread_mutex_sync"]
        status, checks = grade_submission(problem, "OK", problem.expected_stdout, trace)
        self.assertEqual(status, "PASSED")
        self.assertTrue(trace.timeline_truncated)
        self.assertEqual(checks[-1].evidence_ids, ("trace-2", "trace-3"))

    def test_timed_out_lock_order_run_never_passes(self):
        problem = PROBLEMS["thread_lock_order"]
        status, _ = grade_submission(problem, "TIMEOUT", problem.expected_stdout, parse_strace_log(THREADS))
        self.assertEqual(status, "TIMEOUT")

    def test_missing_thread_in_trace_gap_is_inconclusive(self):
        log = "\n".join(THREADS.splitlines()[:2]) + "\n--- PROJ56 TRACE GAP ---\n"
        problem = PROBLEMS["thread_mutex_sync"]
        status, checks = grade_submission(problem, "OK", problem.expected_stdout, parse_strace_log(log))
        self.assertEqual(status, "TRACE_ERROR")
        self.assertEqual(checks[-1].outcome, "unavailable")


if __name__ == "__main__":
    unittest.main()

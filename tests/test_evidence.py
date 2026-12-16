import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.evidence import blocked_waits, grading_evidence, hint_evidence, timeline_with_evidence
from app.grading import GradingCheck
from app.strace_parser import parse_strace_log


class TestEvidence(unittest.TestCase):
    def test_missing_reap_points_to_the_unreaped_child(self):
        trace = parse_strace_log("""100 10:00:01.000100 fork() = 101 <0.000010>
100 10:00:01.000200 fork() = 102 <0.000010>
101 10:00:01.000300 +++ exited with 0 +++
100 10:00:01.000400 wait4(101, NULL, 0, NULL) = 101 <0.000010>
102 10:00:01.000500 +++ exited with 0 +++
100 10:00:01.000600 +++ exited with 0 +++
""")
        check = GradingCheck("children_reaped", "回收所有子进程", "failed")
        self.assertEqual(grading_evidence(trace, [check]), {"children_reaped": ["trace-2", "trace-5"]})
        self.assertEqual(hint_evidence(trace, [check])["level_1_symptom"], ["trace-2", "trace-5"])
        self.assertIn("102", [event["pid"] for event in trace.events if event["id"] == "trace-5"])

    def test_missing_reap_keeps_exit_before_vfork_finished(self):
        trace = parse_strace_log("""100 10:00:01.000100 execve("/work/app", ["/work/app"], 0x7ffe) = 0 <0.000010>
100 10:00:01.000200 vfork( <unfinished ...>
101 10:00:01.000300 +++ exited with 0 +++
100 10:00:01.000400 <... vfork resumed>) = 101 <0.000180>
100 10:00:01.000500 +++ exited with 0 +++
""")
        check = GradingCheck("children_reaped", "回收所有子进程", "failed")
        self.assertEqual(grading_evidence(trace, [check]), {"children_reaped": ["trace-4", "trace-3"]})

    def test_futex_hint_links_only_observed_waits(self):
        trace = parse_strace_log("""100 10:00:01.000100 futex(0x55a1, FUTEX_WAIT_PRIVATE, 2, NULL <unfinished ...>
101 10:00:01.000200 futex(0x55a2, FUTEX_WAKE_PRIVATE, 1 <unfinished ...>
102 10:00:01.000300 --- SIGTERM {si_signo=SIGTERM} ---
""", timed_out=True, exit_code=124)
        waits = blocked_waits(trace, {"futex"})
        self.assertEqual([event["id"] for event in waits], ["trace-1"])
        self.assertEqual(hint_evidence(trace, [])["level_1_symptom"], ["trace-1"])

    def test_timeline_keeps_cited_events_between_preview_slices(self):
        trace = parse_strace_log("\n".join(
            f'100 10:00:01.{i:06d} write(1, "x", 1) = 1 <0.000010>'
            for i in range(200)
        ))
        event_ids = [event["id"] for event in trace.timeline]
        self.assertNotIn("trace-100", event_ids)
        extended = timeline_with_evidence(trace, {"level_1_symptom": ["trace-100", "unknown"]})
        self.assertEqual(extended[60]["id"], "trace-100")
        self.assertEqual(len(extended), len(trace.timeline) + 1)


if __name__ == "__main__":
    unittest.main()

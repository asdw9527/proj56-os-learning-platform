import asyncio
from contextlib import nullcontext
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

try:
    from app import main, sandbox_runner as sandbox
except ModuleNotFoundError as exc:
    if exc.name not in {"fastapi", "sqlalchemy", "docker", "pydantic", "pydantic_settings",
                         "httpx", "psycopg2", "requests"}:
        raise
    raise unittest.SkipTest(f"Install backend requirements to run execution tests ({exc.name})") from exc
from app.ai_tutor import rule_based_feedback
from app.problems import PROBLEMS
from app.strace_parser import TRACE_GAP, parse_strace_log


class ExecutionTests(unittest.TestCase):
    def test_late_sandbox_failure_has_priority_over_a_wrong_output(self):
        runner = Mock()
        runner.run_cases.return_value = [
            sandbox.SandboxResult("OK", stdout="SUM=0", heap_api_evidence=True),
            sandbox.SandboxResult("SANDBOX_ERROR"),
        ]
        request = main.SubmitRequest(problem_id="mem_safe_alloc", source_code="src")
        record, data, model_args = main.evaluate(request, runner, lambda _: None)
        self.assertEqual(record.status, "SANDBOX_ERROR")
        self.assertEqual(data["trace_summary"]["primary_case"], "empty")
        self.assertEqual(data["trace_summary"]["case_results"][0]["status"], "FAILED")
        self.assertFalse(model_args)

    def test_trace_window_removes_partial_lines_only_on_overflow(self):
        with patch.object(sandbox, "WINDOW_BYTES", 8):
            self.assertEqual(sandbox._split_trace("a" * 16), ("a" * 16, False))
            log, truncated = sandbox._split_trace("begin\nab" + "..." + "cd\nend!\n")
            self.assertTrue(truncated)
            self.assertEqual(log, f"begin\n{TRACE_GAP}\nend!\n")

    def test_one_build_and_fresh_runs_leak_replay_only_on_success(self):
        with patch.object(sandbox.docker, "from_env"):
            runner = sandbox.SandboxRunner()
        ok = sandbox.SandboxResult("OK", compile_output="warning")
        runs = [sandbox.SandboxResult(status) for status in ("OK", "TIMEOUT", "OK")]
        boxes = [nullcontext(name) for name in ("first", "second", "third")]
        with (
            patch.object(runner, "_container", side_effect=boxes),
            patch.object(sandbox, "_compile", return_value=ok) as compile_source,
            patch.object(sandbox, "_exec_bounded", return_value=sandbox._ExecOutput(0, "binary", "", False)),
            patch.object(sandbox, "_restore_program") as restore,
            patch.object(sandbox, "_run_traced", side_effect=runs) as trace,
            patch.object(runner, "_check_leaks") as replay,
        ):
            results = runner.run_cases("src", ["a", "b", "c"], check_memory=True, timeout=3)
        self.assertEqual(results, runs)
        compile_source.assert_called_once_with("first", "src", True)
        self.assertEqual(restore.call_args_list, [call("second", "binary"), call("third", "binary")])
        self.assertEqual(trace.call_args_list, [call(box, data, 3, "warning")
                         for box, data in zip(("first", "second", "third"), "abc")])
        replay.assert_called_once_with("binary", [("a", runs[0]), ("c", runs[2])], 3)

    def test_compile_error_stops_before_any_case(self):
        with patch.object(sandbox.docker, "from_env"):
            runner = sandbox.SandboxRunner()
        error = sandbox.SandboxResult("COMPILE_ERROR")
        with (
            patch.object(runner, "_container", return_value=nullcontext("only")),
            patch.object(sandbox, "_compile", return_value=error),
            patch.object(sandbox, "_run_traced") as trace,
        ):
            self.assertEqual(runner.run_cases("bad", ["a", "b"]), [error])
        trace.assert_not_called()

    def test_read_wait_and_parent_wait_explain_eof_first(self):
        trace = parse_strace_log(
            '10 12:22:33.000100 wait4(11,  <unfinished ...>\n'
            '11 12:22:33.000300 read(3,  <unfinished ...>\n', timed_out=True
        )
        hint = rule_based_feedback(PROBLEMS["ipc_pipe_comm"], False, "TIMEOUT", trace, [])
        self.assertIn("read", hint["level_1_symptom"])
        self.assertIn("EOF", hint["level_2_concept"])

    def test_vdso_symbolizer_probe_does_not_imply_a_student_file_error(self):
        probe = '10 12:00:00.000100 openat(AT_FDCWD, "linux-vdso.so.1", O_RDONLY|O_CLOEXEC) = -1 ENOENT (No such file or directory)'
        self.assertNotIn("FILE_ACCESS_OR_PATH_ERROR", parse_strace_log(probe).diagnostic_tags)
        self.assertIn("FILE_ACCESS_OR_PATH_ERROR", parse_strace_log(probe.replace("linux-vdso.so.1", "demo.txt")).diagnostic_tags)


class SubmissionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.state = SimpleNamespace(admission=Mock(), slots=asyncio.Semaphore(1), jobs=set(), runner=Mock(),
                                     probe_until=12345.0, reprobe=None)
        self.request = SimpleNamespace(app=SimpleNamespace(state=self.state), client=SimpleNamespace(host="local"))
        self.req = main.SubmitRequest(problem_id="proc_fork_wait", source_code="src")
        self.data = {"status": "FAILED", "ai_feedback": {"source": "rule_fallback"}}
        self.saved = self.enterContext(patch.object(main, "store_submission", return_value=42))
        self.evaluation = self.enterContext(patch.object(main, "evaluate", return_value=("record", self.data, {})))

    async def test_disconnected_consumer_does_not_own_job_or_permit(self):
        response = await main.stream_submission(self.request, self.req)
        first = await anext(response.body_iterator)
        self.assertIn("queued", first)
        await response.body_iterator.aclose()
        await asyncio.gather(*self.state.jobs)
        self.saved.assert_called_once_with("record")
        self.state.admission.release.assert_called_once()

    async def test_sandbox_errors_share_one_background_reprobe(self):
        self.data["status"] = "SANDBOX_ERROR"
        waiting, release = asyncio.Event(), asyncio.Event()

        async def probe(state):
            waiting.set()
            await release.wait()

        with patch.object(main, "check_sandbox", side_effect=probe) as check:
            await main.run_job(self.state, self.req, asyncio.Queue())
            await asyncio.wait_for(waiting.wait(), 2)
            self.assertFalse(self.state.slots.locked())
            await main.run_job(self.state, self.req, asyncio.Queue())
            self.assertEqual(self.state.probe_until, 0.0)
            release.set()
            await self.state.reprobe
            check.assert_awaited_once_with(self.state)

    async def test_late_feedback_storage_failure_preserves_grade(self):
        self.evaluation.return_value = ("record", self.data, {"case_id": "default"})
        events = asyncio.Queue()
        with (
            patch.object(main, "generate_ai_feedback", return_value={"source": "llm:fake"}),
            patch.object(main, "update_submission_feedback", side_effect=RuntimeError("unavailable")),
            self.assertLogs("app.main", level="ERROR"),
        ):
            await main.run_job(self.state, self.req, events)
        received = []
        while (event := events.get_nowait()) is not None:
            received.append(event)
        self.assertEqual([x["type"] for x in received], ["progress", "progress", "result", "feedback"])
        self.assertEqual(received[-2]["data"]["submission_id"], 42)
        self.assertEqual(received[-1]["ai_feedback"]["ai_fallback_reason"], "feedback_unavailable")
        self.state.admission.release.assert_called_once()

"""Regression cases for replay isolation, compiler evidence and backend generations."""
from contextlib import nullcontext
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
try:
    import docker
    import pydantic_settings
except ModuleNotFoundError as exc:
    raise unittest.SkipTest(f"沙箱单测需要后端依赖：{exc.name}") from exc

from app import sandbox_runner as sandbox


class ReplayTests(unittest.TestCase):
    def setUp(self):
        backend = Mock(attrs={"State": {"StartedAt": "new-start"}})
        self.client = Mock()
        self.client.containers.get.return_value = backend
        with patch.object(docker, "from_env", return_value=self.client):
            self.runner = sandbox.SandboxRunner()

    def test_exit_code_and_replay_output(self):
        cases = (
            (0, "", "clean"),
            (77, "==8== Possible data race during write", "race"),
            (77, "==8== Thread #2: Exiting thread still holds 1 lock", "lock_error"),
            (77, "==8== Thread #2 unlocked a not-locked lock", "lock_error"),
            (124, "tool timeout", "unavailable"),
        )
        for code, text, outcome in cases:
            with (
                self.subTest(outcome=outcome, text=text),
                patch.object(self.runner, "_container", return_value=nullcontext(Mock())),
                patch.object(sandbox, "_restore_program"),
                patch.object(sandbox, "_write_file"),
                patch.object(sandbox, "_exec_bounded", return_value=sandbox._ExecOutput(code, "", text, False)),
            ):
                result = sandbox.SandboxResult("OK", stderr="traced stderr")
                self.runner._check_races("bin", "1", result)
                self.assertEqual(result.race_check, outcome)
                self.assertIn(text, result.stderr)
                self.assertIn("traced stderr", result.stderr)

    def test_allocation_imports_and_missing_tool(self):
        options = [
            (" U malloc@GLIBC_2.2.5\n U free@GLIBC_2.2.5", True),
            (" U __interceptor_calloc\n U __interceptor_free", True),
            (" U posix_memalign\n U free", True),
            (" U __asan_stack_malloc_1\n U __asan_stack_free_1", False),
            (" U calloc\n U free_sized_wrapper", False),
        ]
        for nm_output, expected in options:
            with self.subTest(nm_output=nm_output):
                self.assertEqual(sandbox._references_heap_api(nm_output), expected)
        with patch.object(sandbox, "_write_file"), patch.object(sandbox, "_exec_bounded", side_effect=[
            sandbox._ExecOutput(0, "", "", False), sandbox._ExecOutput(127, "", "nm missing", False),
        ]):
            compiled = sandbox._compile(Mock(), "src", True)
        self.assertIsNone(compiled.heap_api_evidence)

    def test_asan_addresses_are_resolved_only_for_program_frames(self):
        report = (
            "==9==ERROR: AddressSanitizer: heap-buffer-overflow\n"
            "    #0 0x401552  (/work/app+0x401552)\n"
            "    #1 0x7d5cd  (/lib/libc.so.6+0x29d8f)\n"
            "    #2 0x401254  (/work/app+0x401254)\n"
        )
        locations = sandbox._ExecOutput(0, "/work/main.c:18 (discriminator 3)\n??:0\n", "", False)
        with patch.object(sandbox, "_exec_bounded", return_value=locations) as lookup:
            result = sandbox._locate_asan_frames(Mock(), report)
            self.assertIn("/work/main.c:18\n", result)
            self.assertEqual(lookup.call_args.args[1][-2:], ["0x401552", "0x401254"])
            lookup.return_value = sandbox._ExecOutput(124, "", "timeout", False)
            self.assertEqual(sandbox._locate_asan_frames(Mock(), report), report)

    def test_leak_replay_uses_one_container_and_maps_tool_failure_to_pending_cases(self):
        box = Mock()
        ok = sandbox._ExecOutput(0, "", "", False)
        results = [sandbox.SandboxResult("OK") for _ in range(3)]
        steps = [
            ok,  # make protected binary executable for all three test UIDs
            ok,  # first input passes
            ok,  # no persistent processes/files/IPC
            sandbox.DockerException("replay unavailable"),
        ]
        with (
            patch.object(self.runner, "_container", return_value=nullcontext(box)) as create,
            patch.object(sandbox, "_restore_program") as restore,
            patch.object(sandbox, "_exec_bounded", side_effect=steps),
            self.assertLogs("app.sandbox_runner", level="ERROR"),
        ):
            self.runner._check_leaks("bin", list(zip(["0", "1", "2"], results)), 3)
        self.assertEqual(create.call_count, 1)
        restore.assert_called_once()
        box.restart.assert_not_called()
        self.assertEqual([r.status for r in results], ["OK", "SANDBOX_ERROR", "SANDBOX_ERROR"])

    def test_dirty_workspace_is_reset_and_checked_against_the_next_case(self):
        box = Mock()
        ok = sandbox._ExecOutput(0, "", "", False)
        leak = sandbox._ExecOutput(1, "", "LeakSanitizer: detected memory leaks", False)
        cases = [("0", sandbox.SandboxResult("OK")), ("7", sandbox.SandboxResult("OK"))]
        with (
            patch.object(self.runner, "_container", return_value=nullcontext(box)),
            patch.object(sandbox, "_restore_program") as restore,
            patch.object(sandbox, "_exec_bounded", side_effect=[
                ok, ok, sandbox._ExecOutput(1, "", "", False), ok, leak,
            ]) as execute,
        ):
            self.runner._check_leaks("bin", cases, 4)
        box.restart.assert_called_once_with(timeout=0)
        self.assertEqual(restore.call_count, 2)
        replays = [call for call in execute.call_args_list if call.kwargs.get("user")]
        self.assertEqual([call.kwargs["user"] for call in replays], ["1001:1001", "1002:1002"])
        self.assertEqual([c.args[1][-1] for c in replays], ["0", "7"])
        self.assertEqual([result.status for _, result in cases], ["OK", "RUNTIME_ERROR"])
        self.assertIn("LeakSanitizer", cases[1][1].stderr)

    def test_cleanup_keeps_current_generation_and_live_peer(self):
        def box(owner, boot_id, status):
            return Mock(status=status, labels={"proj56.owner": owner, "proj56.boot_id": boot_id})

        old = box(self.runner.owner, "previous-start", "running")
        current = box(self.runner.owner, self.runner.boot_id, "running")
        live_peer = box("other-backend", "another-start", "created")
        gone = box("missing-backend", "older", "running")
        standalone = box("host:local-dev", "another-start", "running")
        self.client.containers.list.return_value = [old, current, live_peer, gone, standalone]
        self.client.containers.get.side_effect = [Mock(status="running"), docker.errors.NotFound("missing")]
        self.runner.clean_orphans()
        old.remove.assert_called_once_with(force=True)
        gone.remove.assert_called_once_with(force=True)
        for live in (current, live_peer, standalone):
            live.remove.assert_not_called()

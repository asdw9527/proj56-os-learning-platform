import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.diagnostics import enrich_trace, sanitize_diagnostic
from app.strace_parser import TraceSummary


class DiagnosticTests(unittest.TestCase):
    def diagnose(self, *, status="RUNTIME_ERROR", stderr="", compile_output="", problem="mem_safe_alloc"):
        trace = TraceSummary(diagnostic_tags=["NON_ZERO_EXIT"])
        result = SimpleNamespace(status=status, stderr=stderr, compile_output=compile_output)
        diagnostic = enrich_trace(trace, result, problem)
        return diagnostic, trace.diagnostic_tags

    def test_sanitized_asan_and_ubsan_findings(self):
        samples = (
            ("==322==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x123\n"
             "    #0 0x456 in label /work/main.c:23:5\n/private/unique_payload",
             "asan", "ASAN_HEAP_BUFFER_OVERFLOW", 23, 5),
            ("/work/main.c:9:15: runtime error: index 4 out of bounds for type 'int [4]'\n",
             "ubsan", "UBSAN_ARRAY_BOUNDS", 9, 15),
            ("==111==ERROR: LeakSanitizer: detected memory leaks\n"
             "    #1 0xdef in alloc /work/main.c:12:8\n",
             "lsan", "LSAN_MEMORY_LEAK", 12, 8),
        )
        for stderr, tool, code, line, column in samples:
            with self.subTest(code=code):
                diagnostic, tags = self.diagnose(stderr=stderr)
                self.assertEqual(diagnostic, {
                    "category": "memory", "tool": tool, "code": code, "line": line, "column": column,
                })
                self.assertIn(code, tags)

    def test_gcc_classifies_fatal_error_without_copying_file_or_source_text(self):
        diagnostic, tags = self.diagnose(status="COMPILE_ERROR", compile_output=(
            "/work/main.c:6:9: fatal error: opaque_private_header.h: No such file or directory\n"
            "    6 | #include \"opaque_private_header.h\"\n"
        ))
        self.assertEqual(diagnostic, {
            "category": "compile", "tool": "gcc", "code": "COMPILE_MISSING_HEADER",
            "line": 6, "column": 9,
        })
        self.assertIn("COMPILE_MISSING_HEADER", tags)

    def test_missing_location_does_not_report_system_stack_frame(self):
        diagnostic, _ = self.diagnose(
            stderr="ERROR: AddressSanitizer: heap-use-after-free\n/path/private/main.c:8:12\n"
        )
        self.assertEqual(diagnostic, {"category": "memory", "tool": "asan", "code": "ASAN_USE_AFTER_FREE"})

    def test_only_instrumented_runtime_errors_supply_sanitizer_evidence(self):
        stderr = "ERROR: AddressSanitizer: heap-buffer-overflow"
        self.assertEqual(self.diagnose(stderr=stderr, status="OK")[0], {})
        self.assertEqual(self.diagnose(stderr=stderr, problem="proc_fork_wait")[0], {})
        self.assertEqual(sanitize_diagnostic({"code": "SENTINEL", "line": 9}), {})

    def test_lock_diagnostic_skips_thread_announcement_location(self):
        result = SimpleNamespace(status="OK", race_check="lock_error", stderr=(
            "==72== Thread #2 was created\n==72== by main (main.c:41)\n"
            "==72== Thread #2: Exiting thread still holds 1 lock\n"
            "==72== by worker (main.c:12)\n"
        ))
        trace = TraceSummary()
        finding = enrich_trace(trace, result, "thread_mutex_sync")
        self.assertEqual(finding, {"category": "thread", "code": "HELGRIND_LOCK_ERROR",
                                   "tool": "helgrind", "line": 12})
        self.assertIn(finding["code"], trace.diagnostic_tags)

    def test_unlock_error_location_is_not_lock_creation_site(self):
        result = SimpleNamespace(status="OK", race_check="lock_error", stderr=(
            "==72== Thread #1 unlocked a not-locked lock at 0x10C040\n"
            "==72==    by main (main.c:29)\n"
            "==72== Lock at 0x10C040 was first observed\n==72== by worker (main.c:10)\n"
        ))
        finding = enrich_trace(TraceSummary(), result, "thread_mutex_sync")
        self.assertEqual(finding["line"], 29)
        result.stderr = result.stderr.replace("main.c:29", "libc.c:29")
        self.assertNotIn("line", enrich_trace(TraceSummary(), result, "thread_mutex_sync"))


if __name__ == "__main__":
    unittest.main()

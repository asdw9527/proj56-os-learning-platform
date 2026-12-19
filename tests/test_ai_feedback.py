import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

try:
    import httpx
    import pydantic_settings
except ModuleNotFoundError as exc:
    if exc.name not in {"httpx", "pydantic", "pydantic_settings"}:
        raise
    raise unittest.SkipTest(f"Install backend requirements to run AI interface tests ({exc.name})") from exc

from app.ai_tutor import generate_ai_feedback, rule_based_feedback
from app.grading import GradingCheck
from app.problems import PROBLEMS
from app.strace_parser import parse_strace_log


class AIFeedbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.links = {level: ["e7"] for level in (
            "level_1_symptom", "level_2_concept", "level_3_direction"
        )}
        self.fallback = {
            "source": "rule_fallback",
            "level_1_symptom": "平台确定的原始现象",
            "level_2_concept": "文件描述符对应一个打开的文件。",
            "level_3_direction": "查看用例的系统调用返回值。",
            "evidence_ids": self.links,
        }
        self.valid = {
            "level_2_concept": "文件定位操作会修改描述符关联的读写位置。",
            "level_3_direction": "在 \x60lseek\x60 后查看返回值; 再核对之后的读取。",
            "evidence_ids": {level: self.links[level] for level in (
                "level_2_concept", "level_3_direction"
            )},
        }

    async def feedback(self, handler, *, key="test-key", status="FAILED", diagnostic=None, lab="fs_fd_rw"):
        client = httpx.AsyncClient
        def create_client(**kwargs):
            return client(transport=httpx.MockTransport(handler), **kwargs)

        with patch("app.ai_tutor.settings.llm_api_key", key), patch(
            "app.ai_tutor.httpx.AsyncClient", side_effect=create_client
        ):
            return await generate_ai_feedback(
                problem=PROBLEMS[lab],
                status=status,
                case_id="long_line",
                case_title="用来验证的实际失败用例",
                expected_stdout="FILE=hidden expected line",
                grading_checks=[GradingCheck("file_round_trip", "观察完整读写", "failed")],
                fallback=self.fallback,
                evidence_events=[{"id": "e7", "pid": "42", "kind": "io", "syscall": "openat",
                                  "args": "submission data redacted"}],
                diagnostic=diagnostic,
            )

    @staticmethod
    def reply(payload):
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})

    def test_lock_error_and_missing_heap_api_have_specific_rule_feedback(self):
        trace = parse_strace_log("", False, 0)
        lock = rule_based_feedback(
            PROBLEMS["thread_mutex_sync"], False, "FAILED", trace, [GradingCheck("race_check", "", "failed")],
            diagnostic={"code": "HELGRIND_LOCK_ERROR", "line": 12},
        )
        self.assertIn("锁使用", lock["level_1_symptom"])
        self.assertIn("第 12 行", lock["level_1_symptom"])
        heap = rule_based_feedback(
            PROBLEMS["mem_safe_alloc"], False, "FAILED", trace, [GradingCheck("heap_api", "", "failed")],
        )
        self.assertIn("堆分配和释放", heap["level_1_symptom"])

    async def test_valid_reply_returns_model_content_and_actual_case(self):
        def respond(request):
            body = json.loads(request.content)
            payload = json.loads(body["messages"][-1]["content"])
            self.assertEqual(payload["case"]["id"], "long_line")
            self.assertNotIn("expected_stdout", payload)
            self.assertNotIn("args", payload["observed_events"][0])
            return self.reply(self.valid)

        feedback = await self.feedback(respond)
        self.assertTrue(feedback["source"].startswith("llm:"))
        self.assertEqual(feedback["ai_status"], "accepted")
        self.assertEqual(feedback["level_1_symptom"], self.fallback["level_1_symptom"])
        self.assertEqual(feedback["evidence_ids"], self.links)

    async def test_rejects_unknown_event_and_answer_leak(self):
        for reason, payload in (
            ("invalid_evidence", {**self.valid, "evidence_ids": {"level_2_concept": ["unknown"], "level_3_direction": ["e7"]}}),
            ("invalid_text", {**self.valid, "level_3_direction": "int main(void) { return 0; }"}),
            ("invalid_text", {**self.valid, "level_3_direction": "请直接复制 \x60\x60\x60c\x60\x60\x60 中的代码。"}),
            ("answer_disclosure", {**self.valid, "level_3_direction": "你应当返回 FILE=hidden expected line"}),
            ("answer_disclosure", {**self.valid, "level_3_direction": "你应当返回 \x60FILE\x60=hidden expected line"}),
            ("invalid_response", {"choices": []}),
        ):
            with self.subTest(payload=payload):
                feedback = await self.feedback(lambda request: self.reply(payload))
                self.assertEqual(feedback["source"], "rule_fallback")
                self.assertEqual(feedback["ai_fallback_reason"], reason)

    async def test_accepts_short_inline_labels_and_flag_lists(self):
        for label in ("waitpid()", "main.c", "/work/demo.txt", "trace-2", "0", "-1", "O_RDWR | O_CREAT",
                      "main.c:18", "/work/main.c:18:9", "第 18 行", "返回 -1", "x" * 32,
                      "waitpid() 的返回值", "errno: ENOENT", "MAP_PRIVATE | MAP_ANONYMOUS"):
            with self.subTest(label=label):
                text = f"请根据 \x60{label}\x60 逐步核对这次的执行记录。"
                feedback = await self.feedback(lambda request: self.reply({**self.valid, "level_3_direction": text}))
                self.assertEqual(feedback["ai_status"], "accepted")
                self.assertEqual(feedback["level_3_direction"], text)

    async def test_mmap_hint_distinguishes_shared_pages_from_an_address_space(self):
        for statement, status in (
            ("父进程和子进程共享同一个虚拟地址空间。", "fallback"),
            ("检查父进程是否设置了 MAP_PRIVATE 标志，子进程是否设置了 MAP_SHARED 标志。", "fallback"),
            ("成功建立可读写匿名共享映射，标志为 MAP_PRIVATE。", "fallback"),
            ("父子进程不共享虚拟地址空间，但可以共享内存页。", "accepted"),
        ):
            with self.subTest(statement=statement):
                feedback = await self.feedback(
                    lambda request: self.reply({**self.valid, "level_2_concept": statement}),
                    lab="mmap_shared_memory",
                )
                self.assertEqual(feedback["ai_status"], status)

    async def test_rejects_inline_code_and_broken_delimiters(self):
        for span in ("\x60return 0;\x60", "\x60{x}\x60", "\x60f(x)\x60", "\x60a\nb\x60",
                     "\x60 \x60", "\x60counter++\x60", "\x60i=0\x60", "\x60return 0\x60",
                     "\x60" + "x" * 33 + "\x60", "\x60main.c", "\x60\x60main.c\x60\x60"):
            with self.subTest(span=span):
                text = f"请检查 {span} 是否符合这次执行的预期。"
                feedback = await self.feedback(lambda request: self.reply({**self.valid, "level_3_direction": text}))
                self.assertEqual(feedback["ai_fallback_reason"], "invalid_text")

    async def test_review_packet_covers_every_lab_and_keeps_new_diagnostic_evidence(self):
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
            from compare_feedback import CASES, evaluate

        review, _, summary = await evaluate(CASES, seed=42, use_model=False)
        cases = {item["id"]: item for item in review}
        self.assertEqual(len(cases), 15)
        self.assertEqual(summary["provider_requests"], 0)
        self.assertEqual({item["lab"] for item in review}, set(PROBLEMS))
        finding = cases["helgrind-data-race"]["diagnostic"]
        self.assertEqual((finding["code"], finding["line"]), ("HELGRIND_DATA_RACE", 18))
        mapping = cases["private-mmap"]
        self.assertIn("MAP_PRIVATE", mapping["condition"])
        self.assertEqual(mapping["observed_events"][0]["syscall"], "mmap")
        self.assertEqual(mapping["prompts"][0]["evidence_ids"]["level_2_concept"],
                         [mapping["observed_events"][0]["id"]])

    async def test_timeout_and_disabled_provider_use_deterministic_fallback(self):
        def timeout(request):
            raise httpx.ReadTimeout("fixture timeout", request=request)

        self.assertEqual((await self.feedback(timeout))["ai_fallback_reason"], "timeout")
        for key, status, reason in (
            ("", "FAILED", "missing_config"),
            ("test-key", "TRACE_ERROR", "not_requested"),
            ("test-key", "PASSED", "not_requested"),
        ):
            fallback = await self.feedback(lambda request: self.fail("must not connect"), key=key, status=status)
            self.assertEqual(fallback["ai_fallback_reason"], reason)
            self.assertEqual(fallback["level_3_direction"], self.fallback["level_3_direction"])

    async def test_provider_gets_only_allowed_diagnostic_and_three_candidate_ids(self):
        extra_links = ["e7", "e8", "e9", "e10"]
        self.fallback["evidence_ids"] = {level: extra_links for level in self.links}

        def respond(request):
            payload = json.loads(json.loads(request.content)["messages"][-1]["content"])
            self.assertEqual(payload["diagnostic"], {
                "category": "compile", "tool": "gcc", "code": "COMPILE_MISSING_HEADER", "line": 6,
            })
            self.assertEqual(payload["evidence_ids_by_level"], {
                level: ["e7", "e8", "e9"] for level in ("level_2_concept", "level_3_direction")
            })
            self.assertNotIn("unique-secret-marker", json.dumps(payload))
            return self.reply(self.valid)

        feedback = await self.feedback(respond, diagnostic={
            "code": "COMPILE_MISSING_HEADER", "line": 6, "raw": "unique-secret-marker",
        })
        self.assertEqual(feedback["ai_status"], "accepted")

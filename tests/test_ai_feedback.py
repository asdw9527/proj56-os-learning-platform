import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

try:
    import httpx
    import pydantic_settings
except ImportError:
    raise unittest.SkipTest("Install backend requirements to run AI interface tests")

from app.ai_tutor import generate_ai_feedback
from app.grading import GradingCheck
from app.problems import PROBLEMS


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

    async def feedback(self, handler, *, key="test-key", status="FAILED", diagnostic=None):
        client = httpx.AsyncClient
        def create_client(**kwargs):
            return client(transport=httpx.MockTransport(handler), **kwargs)

        with patch("app.ai_tutor.settings.llm_api_key", key), patch(
            "app.ai_tutor.httpx.AsyncClient", side_effect=create_client
        ):
            return await generate_ai_feedback(
                problem=PROBLEMS["fs_fd_rw"],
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
            ("invalid_response", {"choices": []}),
        ):
            with self.subTest(payload=payload):
                feedback = await self.feedback(lambda request: self.reply(payload))
                self.assertEqual(feedback["source"], "rule_fallback")
                self.assertEqual(feedback["ai_fallback_reason"], reason)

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

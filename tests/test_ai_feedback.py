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
            "level_3_direction": "先找到打开时获得的描述符，再核对之后的调用。",
            "evidence_ids": {level: self.links[level] for level in (
                "level_2_concept", "level_3_direction"
            )},
        }

    async def feedback(self, handler, *, key="test-key", status="FAILED"):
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
        self.assertEqual(feedback["level_1_symptom"], self.fallback["level_1_symptom"])
        self.assertEqual(feedback["evidence_ids"], self.links)

    async def test_rejects_unknown_event_and_answer_leak(self):
        for payload in (
            {**self.valid, "evidence_ids": {"level_2_concept": ["unknown"], "level_3_direction": ["e7"]}},
            {**self.valid, "level_3_direction": "int main(void) { return 0; }"},
            {**self.valid, "level_3_direction": "你应当返回 FILE=hidden expected line"},
            {"choices": []},
        ):
            with self.subTest(payload=payload):
                feedback = await self.feedback(lambda request: self.reply(payload))
                self.assertIs(feedback, self.fallback)

    async def test_timeout_and_disabled_provider_use_deterministic_fallback(self):
        def timeout(request):
            raise httpx.ReadTimeout("fixture timeout", request=request)

        self.assertIs(await self.feedback(timeout), self.fallback)
        self.assertIs(await self.feedback(lambda request: self.fail("must not connect"), key=""), self.fallback)
        self.assertIs(await self.feedback(lambda request: self.fail("must not connect"),
                                          status="TRACE_ERROR"), self.fallback)
        self.assertIs(await self.feedback(lambda request: self.fail("must not connect"),
                                          status="PASSED"), self.fallback)

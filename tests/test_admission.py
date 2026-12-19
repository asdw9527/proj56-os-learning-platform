import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

try:
    from fastapi import HTTPException
    import pydantic_settings
except ModuleNotFoundError as exc:
    if exc.name not in {"fastapi", "pydantic", "pydantic_settings"}:
        raise
    raise unittest.SkipTest(f"Install backend requirements to run admission tests ({exc.name})") from exc

from app.admission import Admission
from app.config import settings


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.gate = Admission()
        self.clock = self.enterContext(patch("app.admission.monotonic", return_value=100.0))
        self.enterContext(patch.multiple(settings, sandbox_max_concurrency=1,
                                         sandbox_queue_size=1, submissions_per_ip=2,
                                         submissions_per_student=1))

    def rejected(self, ip, student, retry):
        previous = self.gate.active
        with self.assertRaises(HTTPException) as error:
            self.gate.accept(ip, student)
        self.assertEqual(error.exception.status_code, 429)
        self.assertEqual(error.exception.headers["Retry-After"], str(retry))
        self.assertEqual(self.gate.active, previous)

    def test_named_student_is_limited_across_ips_and_released_at_window_end(self):
        self.gate.accept("a", "alice")
        self.gate.release()
        self.clock.return_value = 155.9
        self.rejected("b", "alice", 5)
        self.clock.return_value = 160
        self.gate.accept("b", "alice")
        self.assertEqual(self.gate.active, 1)

    def test_anonymous_shares_only_ip_budget(self):
        for _ in range(2):
            self.gate.accept("a", "anonymous")
            self.gate.release()
        self.rejected("a", "bob", 60)
        self.gate.accept("b", "anonymous")
        self.gate.accept("b", "bob")

    def test_full_queue_rejects_without_billing_the_attempt(self):
        self.gate.accept("a", "alice")
        self.gate.accept("a", "bob")
        self.rejected("b", "new", 2)
        self.gate.release()
        self.gate.accept("b", "new")
        self.assertEqual(self.gate.active, 2)

    def test_sliding_ip_limit_expires_only_oldest_entry(self):
        for stamp in (100, 135):
            self.clock.return_value = stamp
            self.gate.accept("a", "anonymous")
            self.gate.release()
        self.clock.return_value = 160
        self.gate.accept("a", "anonymous")
        self.rejected("a", "anonymous", 35)

"""Bound the queued + active submissions on a single ASGI worker."""

from collections import deque
from math import ceil
from time import monotonic

from fastapi import HTTPException

from .config import settings


class Admission:
    def __init__(self) -> None:
        self.active = 0
        self._requests: dict[tuple[str, str], deque[float]] = {}
        self._next_prune = 0.0

    def accept(self, ip: str, student: str) -> None:
        # No await points between checking the limits and reserving the slot.
        if self.active >= settings.sandbox_queue_size + settings.sandbox_max_concurrency:
            raise HTTPException(429, "评测队列已满，请稍后重试。", headers={"Retry-After": "2"})
        now = monotonic()
        if now >= self._next_prune:
            self._requests = {key: times for key, times in self._requests.items()
                              if times and times[-1] > now - 60}
            self._next_prune = now + 60
        limits = [(("ip", ip), settings.submissions_per_ip)]
        if student and student != "anonymous":
            limits.append((("student", student), settings.submissions_per_student))
        for key, limit in limits:
            times = self._requests.get(key)
            if times:
                while times and times[0] <= now - 60:
                    times.popleft()
                if len(times) >= limit:
                    retry = max(1, ceil(times[0] + 60 - now))
                    raise HTTPException(429, f"提交过于频繁，请在 {retry} 秒后重试。",
                                        headers={"Retry-After": str(retry)})
        for key, _ in limits:
            self._requests.setdefault(key, deque()).append(now)
        self.active += 1

    def release(self) -> None:
        self.active -= 1

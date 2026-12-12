"""Server capacity alerts: the owner hears when disk, memory or CPU reaches 80%."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app import capacity
from app.config import get_settings

T0 = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    def get(self, key: str) -> bytes | None:
        return self.data.get(key)

    def set(self, key: str, value: Any, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.data:
            return False
        self.data[key] = str(value).encode()
        return True

    def delete(self, key: str) -> None:
        self.data.pop(key, None)


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    monkeypatch.setenv("OWNER_NOTIFY_EMAILS", '["owner@example.com"]')
    get_settings.cache_clear()
    out: list[Any] = []
    monkeypatch.setattr(capacity, "send_all", lambda messages: out.extend(messages))
    yield out
    get_settings.cache_clear()


def _usage(disk: float = 50, memory: float = 40, cpu: float = 30) -> dict[str, tuple[float, str]]:
    return {
        "disk": (disk, "100 GB used of 200 GB"),
        "memory": (memory, "6.0 GB in use of 16 GB"),
        "cpu": (cpu, "4 cores"),
    }


def test_nothing_is_sent_below_the_limit(sent: list[Any]) -> None:
    r = FakeRedis()
    assert capacity.check_capacity(T0, redis=r, usage=_usage(79, 79, 79)) == []
    assert sent == []


def test_full_disk_alerts_at_once_with_every_reading(sent: list[Any]) -> None:
    r = FakeRedis()
    assert capacity.check_capacity(T0, redis=r, usage=_usage(disk=83)) == ["disk"]
    [email] = sent
    assert email.to == "owner@example.com"
    assert email.subject == "[Caegis] Server disk at 83%: time to plan an upgrade"
    assert "Disk: 83% (100 GB used of 200 GB)  <- high" in email.text
    assert "Memory: 40%" in email.text and "CPU: 30%" in email.text
    assert "AWS" in email.text


def test_memory_and_cpu_must_stay_high_before_an_alert(sent: list[Any]) -> None:
    r = FakeRedis()
    high = _usage(memory=85, cpu=95)
    assert capacity.check_capacity(T0, redis=r, usage=high) == []
    assert capacity.check_capacity(T0 + timedelta(minutes=30), redis=r, usage=high) == ["memory"]
    # CPU dips once: its hour starts again.
    capacity.check_capacity(T0 + timedelta(minutes=45), redis=r, usage=_usage(memory=85))
    later = T0 + timedelta(minutes=70)
    assert capacity.check_capacity(later, redis=r, usage=high) == []
    assert capacity.check_capacity(later + timedelta(minutes=60), redis=r, usage=high) == ["cpu"]
    assert len(sent) == 2


def test_reminder_only_after_the_quiet_period(sent: list[Any]) -> None:
    r = FakeRedis()
    full = _usage(disk=90)
    assert capacity.check_capacity(T0, redis=r, usage=full) == ["disk"]
    assert capacity.check_capacity(T0 + timedelta(hours=1), redis=r, usage=full) == []
    r.delete(capacity.PREFIX + "disk:sent")  # what the 72-hour expiry does
    assert capacity.check_capacity(T0 + timedelta(hours=73), redis=r, usage=full) == ["disk"]
    assert len(sent) == 2


def test_no_owner_address_means_no_email_and_no_snooze(
    sent: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OWNER_NOTIFY_EMAILS", "[]")
    get_settings.cache_clear()
    r = FakeRedis()
    assert capacity.check_capacity(T0, redis=r, usage=_usage(disk=95)) == []
    assert sent == [] and r.get(capacity.PREFIX + "disk:sent") is None


def test_readings_from_proc() -> None:
    meminfo = "MemTotal:       16000000 kB\nMemFree:  600000 kB\nMemAvailable:   4000000 kB\n"
    percent, detail = capacity.memory_usage(meminfo) or (0.0, "")
    assert round(percent) == 75 and "GB in use of 16 GB" in detail

    r = FakeRedis()
    first = "cpu  100 0 100 700 100 0 0 0 0 0\n"  # total 1000, idle+iowait 800
    second = "cpu  300 0 200 900 100 0 0 300 0 0\n"  # total 1800, idle+iowait 1000, steal 300
    assert capacity.cpu_usage(r, T0, first) is None  # first sample only
    percent, detail = capacity.cpu_usage(r, T0 + timedelta(minutes=15), second) or (0.0, "")
    assert round(percent) == 75  # 600 busy of 800
    assert "38 points of it is steal" in detail  # 300 of 800
    # A sample older than an hour is not averaged over.
    assert capacity.cpu_usage(r, T0 + timedelta(hours=3), second) is None


def test_disk_reading_uses_the_fuller_disk(tmp_path: Path) -> None:
    reading = capacity.disk_usage([tmp_path, Path("/nonexistent-capacity-path")])
    assert reading is not None
    percent, detail = reading
    assert 0 <= percent <= 100 and "used of" in detail

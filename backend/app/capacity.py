"""Server capacity alerts: email the owner when the server is close to full.

Runs with the periodic maintenance. A container reads the host's /proc and the disk its files live
on, so these are whole-server figures, including the other sites that share the server.

- Disk: share of the disk in use, from the root and the media folder (the fuller one).
  Alerts at once, because a full disk stops uploads and the database.
- Memory: share in use (1 - MemAvailable / MemTotal). Alerts after 30 minutes above the limit.
- CPU: share of time the processors were busy since the previous check (I/O wait counts as
  idle). Alerts after an hour above the limit, so one build or a burst of videos does not.
  "Steal" (time the hosting provider gave to other customers) counts as busy, because the server
  cannot use it either; the email says how much of the figure it is.

One email lists everything that is high; it repeats every ``capacity_remind_hours`` while the
problem lasts. Redis keeps the state, so the API and the worker share it.
"""

from __future__ import annotations

import logging
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.notify import owner_emails, send_all

log = logging.getLogger(__name__)

PREFIX = "creatorshield:capacity:"
SUSTAIN_MINUTES = {"disk": 0, "memory": 30, "cpu": 60}
LABELS = {"disk": "Disk", "memory": "Memory", "cpu": "CPU"}
# A CPU sample older than this is too stale to average over.
CPU_SAMPLE_MAX_SECONDS = 3600


def _gb(n: int) -> str:
    return f"{n / 1_000_000_000:.0f} GB"


def disk_usage(paths: list[Path]) -> tuple[float, str] | None:
    """Fullest of the given disks, as df reports it: used / (used + available)."""
    best: tuple[float, str] | None = None
    for path in paths:
        try:
            usage = shutil.disk_usage(path)
        except OSError:
            continue
        if usage.used + usage.free <= 0:
            continue
        percent = 100 * usage.used / (usage.used + usage.free)
        detail = f"{_gb(usage.used)} used of {_gb(usage.used + usage.free)}"
        if best is None or percent > best[0]:
            best = (percent, detail)
    return best


def memory_usage(meminfo: str | None = None) -> tuple[float, str] | None:
    if meminfo is None:
        try:
            meminfo = Path("/proc/meminfo").read_text()
        except OSError:
            return None
    values: dict[str, int] = {}
    for line in meminfo.splitlines():
        name, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            values[name] = int(parts[0])  # kB
    total, available = values.get("MemTotal"), values.get("MemAvailable")
    if not total or available is None:
        return None
    percent = 100 * (1 - available / total)
    used_gb = (total - available) * 1024 / 1_000_000_000
    return percent, f"{used_gb:.1f} GB in use of {total * 1024 / 1_000_000_000:.0f} GB"


def cpu_counters(stat: str | None = None) -> tuple[int, int, int] | None:
    """(total, idle, steal) jiffies from the first line of /proc/stat. I/O wait counts as idle."""
    if stat is None:
        try:
            stat = Path("/proc/stat").read_text()
        except OSError:
            return None
    first = stat.splitlines()[0].split() if stat else []
    if len(first) < 6 or first[0] != "cpu":
        return None
    fields = [int(x) for x in first[1:9] if x.isdigit()]
    idle = fields[3] + fields[4]  # idle + iowait
    steal = fields[7] if len(fields) > 7 else 0
    return sum(fields), idle, steal


def cpu_usage(redis: Any, now: datetime, stat: str | None = None) -> tuple[float, str] | None:
    """Busy share since the previous check. The first check only stores a sample."""
    counters = cpu_counters(stat)
    if counters is None:
        return None
    total, idle, steal = counters
    key = PREFIX + "cpu-sample"
    previous = redis.get(key)
    redis.set(key, f"{now.timestamp()}:{total}:{idle}:{steal}", ex=CPU_SAMPLE_MAX_SECONDS * 2)
    if previous is None:
        return None
    try:
        parts = [float(x) for x in previous.decode().split(":")]
        then, prev_total, prev_idle = parts[:3]
        prev_steal = parts[3] if len(parts) > 3 else float(steal)
    except ValueError:
        return None
    if not 0 < now.timestamp() - then <= CPU_SAMPLE_MAX_SECONDS or total <= prev_total:
        return None
    span = total - prev_total
    percent = 100 * (1 - (idle - prev_idle) / span)
    detail = f"{os.cpu_count() or '?'} cores"
    stolen = 100 * (steal - prev_steal) / span
    if stolen >= 5:
        detail += f"; {stolen:.0f} points of it is steal, CPU the hosting provider gave to others"
    getloadavg = getattr(os, "getloadavg", None)  # not on Windows
    if getloadavg is not None:
        try:
            load1, load5, load15 = getloadavg()
            detail += f", load average {load1:.1f} / {load5:.1f} / {load15:.1f}"
        except OSError:
            pass
    return max(0.0, min(100.0, percent)), detail


def read_usage(redis: Any, now: datetime, settings: Settings) -> dict[str, tuple[float, str]]:
    usage: dict[str, tuple[float, str]] = {}
    disk = disk_usage([Path("/"), settings.storage_dir])
    if disk:
        usage["disk"] = disk
    memory = memory_usage()
    if memory:
        usage["memory"] = memory
    cpu = cpu_usage(redis, now)
    if cpu:
        usage["cpu"] = cpu
    return usage


def _email_text(high: list[str], usage: dict[str, tuple[float, str]], limit: float) -> str:
    lines = [
        f"The Caegis server is at or above {limit:.0f}% for: "
        + ", ".join(LABELS[m].lower() for m in high)
        + ".",
        "",
        "Readings now:",
    ]
    for metric in ("disk", "memory", "cpu"):
        if metric in usage:
            percent, detail = usage[metric]
            mark = "  <- high" if metric in high else ""
            lines.append(f"- {LABELS[metric]}: {percent:.0f}% ({detail}){mark}")
    lines += [
        "",
        "Time to plan an upgrade: a bigger server plan, or the move to a cloud host such as AWS.",
        "The server is shared with other sites, so their use counts towards these figures.",
        "If much of the CPU figure is steal, the hosting provider's machine is overbooked:",
        "a bigger plan on the same host may not help; a dedicated or cloud server will.",
        "",
        "What happens when each runs out:",
        "- Disk: uploads, reports and the database stop working.",
        "- Memory: videos fail or the server starts killing programs.",
        "- CPU: reviews take longer and pages get slow.",
        "",
        "You will get a reminder every few days while it stays this high.",
    ]
    return "\n".join(lines)


def check_capacity(
    now: datetime | None = None,
    *,
    redis: Any = None,
    usage: dict[str, tuple[float, str]] | None = None,
    settings: Settings | None = None,
) -> list[str]:
    """Email the owner if the server is close to full. Returns the metrics alerted on."""
    settings = settings or get_settings()
    now = now or datetime.now(UTC)
    if redis is None:
        from app.jobs import get_redis

        redis = get_redis()
    if usage is None:
        usage = read_usage(redis, now, settings)
    limit = settings.capacity_alert_percent

    high: list[str] = []
    for metric, (percent, _) in usage.items():
        since_key, sent_key = PREFIX + metric + ":since", PREFIX + metric + ":sent"
        if percent < limit:
            redis.delete(since_key)
            continue
        redis.set(since_key, str(now.timestamp()), nx=True)
        since = float(redis.get(since_key) or now.timestamp())
        if (now.timestamp() - since) / 60 < SUSTAIN_MINUTES.get(metric, 0):
            continue
        if redis.get(sent_key):
            continue
        high.append(metric)
    if not high:
        return []

    worst = max(high, key=lambda m: usage[m][0])
    subject = f"Server {LABELS[worst].lower()} at {usage[worst][0]:.0f}%: time to plan an upgrade"
    messages = owner_emails(subject, _email_text(high, usage, limit), "capacity_alert", settings)
    if not messages:
        log.warning("server capacity high (%s) but OWNER_NOTIFY_EMAILS is empty", high)
        return []
    send_all(messages)
    for metric in high:
        redis.set(PREFIX + metric + ":sent", "1", ex=settings.capacity_remind_hours * 3600)
    log.warning("server capacity alert sent: %s", {m: round(usage[m][0]) for m in high})
    return high

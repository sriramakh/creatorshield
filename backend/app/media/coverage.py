"""What a review could actually read from the video.

Extraction records, for each expected step, whether it ran successfully. A step that ran
and found nothing (a silent video, a frame without text) is complete; a step that failed
is not. Incomplete coverage means "no issues found" cannot be claimed: the readiness
verdict is capped at "Review before posting", the AI prompt is told the step failed,
and brand-brief items that would have been found in the missing material stay
"unverified" instead of "missing".

Statuses:
  ok        the step ran; it may have found nothing
  none      nothing to read by design (the video has no audio track)
  partial   the step ran on some frames and failed on others
  failed    the step did not produce a usable result
  disabled  the step is switched off in configuration
"""

from __future__ import annotations

from typing import Any, Literal

Status = Literal["ok", "none", "partial", "failed", "disabled"]
STEPS = ("transcript", "frames", "ocr")
COMPLETE = {"ok", "none"}

LABELS = {"transcript": "Speech", "frames": "Frames", "ocr": "On-screen text"}


def step(status: Status, detail: str, **counts: int) -> dict[str, Any]:
    return {"status": status, "detail": detail, **counts}


def build(
    transcript: dict[str, Any], frames: dict[str, Any], ocr: dict[str, Any]
) -> dict[str, Any]:
    steps = {"transcript": transcript, "frames": frames, "ocr": ocr}
    return {
        **steps,
        "complete": all(s["status"] in COMPLETE for s in steps.values()),
    }


def of(extraction: dict[str, Any] | None) -> dict[str, Any] | None:
    """The coverage record of an extraction, or None (imports, older reviews)."""
    cov = (extraction or {}).get("coverage")
    return cov if isinstance(cov, dict) else None


def is_complete(coverage: dict[str, Any] | None) -> bool:
    """True when there is no record (nothing was expected) or every step completed."""
    if coverage is None:
        return True
    return all((coverage.get(s) or {}).get("status", "ok") in COMPLETE for s in STEPS)


def failed_steps(coverage: dict[str, Any] | None) -> list[str]:
    if coverage is None:
        return []
    return [s for s in STEPS if (coverage.get(s) or {}).get("status", "ok") not in COMPLETE]


def step_ok(coverage: dict[str, Any] | None, name: str) -> bool:
    if coverage is None:
        return True
    return (coverage.get(name) or {}).get("status", "ok") in COMPLETE


def gaps(coverage: dict[str, Any] | None) -> list[str]:
    """One sentence per incomplete step, for limitations, the checklist and the report."""
    return [str(coverage[s]["detail"]) for s in failed_steps(coverage)] if coverage else []


def summary(coverage: dict[str, Any] | None) -> str:
    """Checklist detail: what was read, or what could not be."""
    if coverage is None:
        return ""
    missing = gaps(coverage)
    if missing:
        return " ".join(missing)
    return "; ".join(str((coverage.get(s) or {}).get("detail", "")) for s in STEPS).rstrip("; ")

"""Incomplete extraction must never yield "No issues found by these checks".

Unit tests for readiness, prompt, OCR and brief handling of coverage, plus end-to-end runs on a
real (generated) clip with a fake transcriber and a fake AI provider. No paid APIs are called.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.analysis import engine
from app.analysis.brief import BriefSpec, run_brief_checks
from app.analysis.prompt import PromptPayload, build_prompt
from app.analysis.providers.base import ProviderResult
from app.analysis.readiness import build_readiness
from app.config import get_settings
from app.main import app
from app.media import coverage
from app.media import extract as extract_module
from app.media.ocr import ocr_frames_with_status, ocr_image_checked
from app.policies.kb import load_kb
from app.schemas import AIAnalysisOutput, AIEvidence, AIFinding

KB = load_kb(get_settings().policy_kb_path)


def cov(transcript: str = "ok", frames: str = "ok", ocr: str = "ok") -> dict[str, Any]:
    return coverage.build(
        coverage.step(transcript, f"transcript {transcript}"),  # type: ignore[arg-type]
        coverage.step(frames, f"frames {frames}"),  # type: ignore[arg-type]
        coverage.step(ocr, f"ocr {ocr}"),  # type: ignore[arg-type]
    )


# --- readiness -------------------------------------------------------------------


def test_complete_coverage_with_no_findings_is_ready() -> None:
    r = build_readiness([], ai_status="completed", coverage=cov())
    assert r["verdict"] == "ready"
    row = next(c for c in r["checklist"] if c["key"] == "coverage")
    assert row["status"] == "pass"


@pytest.mark.parametrize(
    ("step", "status"),
    [
        ("transcript", "failed"),
        ("frames", "failed"),
        ("frames", "partial"),
        ("ocr", "failed"),
        ("ocr", "partial"),
        ("ocr", "disabled"),
    ],
)
def test_incomplete_coverage_caps_the_verdict_at_review(step: str, status: str) -> None:
    r = build_readiness([], ai_status="completed", coverage=cov(**{step: status}))
    assert r["verdict"] == "review"
    assert r["coverage_complete"] is False
    row = next(c for c in r["checklist"] if c["key"] == "coverage")
    assert row["status"] == "warn" and row["gaps"] == [step]
    assert f"{step if step != 'transcript' else 'transcript'} {status}" in row["detail"]


def test_silence_and_no_audio_are_complete() -> None:
    assert (
        build_readiness([], ai_status="completed", coverage=cov(transcript="none"))["verdict"]
        == "ready"
    )


def test_incomplete_coverage_does_not_hide_a_fix_first() -> None:
    blocker = {
        "category": "disclosure",
        "severity": "high",
        "confidence": "high",
        "finding_type": "observed_evidence",
        "requires_human_review": False,
        "policy_rule_ids": ["IG-PAID-PARTNERSHIP"],
    }
    r = build_readiness([blocker], ai_status="completed", coverage=cov(transcript="failed"))
    assert r["verdict"] == "fix_first"


def test_reviews_without_a_coverage_record_are_unchanged() -> None:
    assert build_readiness([], ai_status="completed", coverage=None)["verdict"] == "ready"


# --- prompt ----------------------------------------------------------------------


def _prompt(extraction: dict[str, Any]) -> str:
    payload = build_prompt(
        platform="youtube_shorts",
        language="en",
        caption="",
        hashtags=[],
        media_info={"duration_seconds": 10.0},
        extraction=extraction,
        frames_dir=Path("/nonexistent"),
        kb=KB,
        markets=["IN"],
    )
    return "\n".join(getattr(p, "text", "") for p in payload.parts)


def test_prompt_says_transcription_failed_instead_of_silence() -> None:
    text = _prompt(
        {
            "transcript": {"segments": []},
            "frames": [],
            "ocr": [],
            "coverage": cov(transcript="failed"),
        }
    )
    assert "SPEECH NOT TRANSCRIBED" in text and "(no speech detected)" not in text
    assert '"extraction_coverage"' in text and '"status": "failed"' in text


def test_prompt_says_transcription_is_turned_off() -> None:
    text = _prompt(
        {
            "transcript": {"segments": [], "disabled": True},
            "frames": [],
            "ocr": [],
            "coverage": cov(transcript="disabled"),
        }
    )
    assert "SPEECH NOT TRANSCRIBED: speech recognition is turned off" in text
    assert "(no speech detected)" not in text


def test_prompt_keeps_no_speech_for_real_silence() -> None:
    text = _prompt({"transcript": {"segments": []}, "frames": [], "ocr": [], "coverage": cov()})
    assert "(no speech detected)" in text and "NOT TRANSCRIBED" not in text


def test_prompt_flags_unread_on_screen_text_and_frames() -> None:
    text = _prompt(
        {
            "transcript": {"segments": []},
            "frames": [],
            "ocr": [],
            "coverage": cov(frames="partial", ocr="failed"),
        }
    )
    assert "ON-SCREEN TEXT NOT READ" in text
    assert "NOTE: frames partial" in text


# --- OCR -------------------------------------------------------------------------


def test_ocr_failure_is_not_reported_as_no_text(tmp_path: Path) -> None:
    img = tmp_path / "f.jpg"
    img.write_bytes(b"not really an image")
    assert ocr_image_checked(img, "en", "definitely-not-tesseract") is None
    results, failed = ocr_frames_with_status(
        [("F1", 0.0, img), ("F2", 1.0, img)], "en", "definitely-not-tesseract"
    )
    assert results == [] and failed == 2


# --- brand brief -------------------------------------------------------------------


def test_brief_items_stay_unverified_when_speech_was_not_read() -> None:
    brief = BriefSpec(brand="Glow", must_say=["patch test first"], must_not_say=["cures acne"])
    extraction = {"transcript": {"segments": []}, "ocr": [], "coverage": cov(transcript="failed")}
    summary, findings = run_brief_checks(brief, "New serum!", [], extraction)
    statuses = {i["text"]: i["status"] for i in summary["items"]}
    assert statuses == {"patch test first": "unverified", "cures acne": "unverified"}
    assert summary["scope"] == "partial" and findings == []
    # The same content with complete coverage is a real "missing".
    extraction["coverage"] = cov()
    summary, findings = run_brief_checks(brief, "New serum!", [], extraction)
    assert {i["text"]: i["status"] for i in summary["items"]}["patch test first"] == "missing"


# --- end to end ------------------------------------------------------------------


@pytest.fixture(scope="module")
def plain_clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """4 s of a flat colour with a silent audio track: no text, no speech, no sound."""
    out = tmp_path_factory.mktemp("cov") / "plain.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x334455:s=540x960:d=4:r=25",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=mono",
            "-shortest",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(out),
        ],
        check=True,
    )
    return out


@pytest.fixture(scope="module")
def mute_clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """4 s of a flat colour with no audio track at all."""
    out = tmp_path_factory.mktemp("cov") / "mute.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x334455:s=540x960:d=4:r=25",
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(out),
        ],
        check=True,
    )
    return out


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


class FakeProvider:
    """Returns a fixed AI result and records the prompt it was given."""

    name, model = "fake", "fake-model"

    def __init__(self, findings: list[AIFinding] | None = None) -> None:
        self.findings = findings or []
        self.payload: PromptPayload | None = None

    def analyze(self, payload: PromptPayload) -> ProviderResult:
        self.payload = payload
        out = AIAnalysisOutput(
            summary="Nothing to report.",
            context_assessment="General content.",
            findings=self.findings,
            unassessable=[],
            embedded_instructions_detected=False,
        )
        return ProviderResult(output=out, provider=self.name, model=self.model)


class _Transcript:
    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": "fake",
            "model": None,
            "language": "en",
            "language_probability": 0.99,
            "segments": [],
        }


class SilentTranscriber:
    def transcribe(self, wav: Path, language: str) -> _Transcript:
        return _Transcript()


class BrokenTranscriber:
    def transcribe(self, wav: Path, language: str) -> _Transcript:
        raise RuntimeError("model file missing")


def _no_transcriber(settings: Any) -> Any:
    raise AssertionError("a transcriber was requested although STT_PROVIDER=none")


def _upload(
    client: TestClient, clip: Path, name: str = "plain.mp4", **extra: str
) -> dict[str, Any]:
    form = {
        "platform": "youtube_shorts",
        "language": "en",
        "caption": "Evening walk",
        "hashtags": "",
        "markets": "IN",
    }
    form.update(extra)
    with clip.open("rb") as fh:
        res = client.post("/api/analyses", files={"file": (name, fh, "video/mp4")}, data=form)
    assert res.status_code == 202, res.text
    body = client.get(f"/api/analyses/{res.json()['id']}").json()
    assert body["status"] == "completed", body.get("error_message")
    return body


@pytest.mark.slow
def test_transcription_failure_then_empty_ai_answer_is_not_ready(
    client: TestClient, plain_clip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: STT fails, the AI returns no findings, and the verdict must not be "ready"."""
    provider = FakeProvider()
    monkeypatch.setattr(extract_module, "get_transcriber", lambda settings: BrokenTranscriber())
    monkeypatch.setattr(engine, "get_provider", lambda settings: provider)
    a = _upload(client, plain_clip)

    assert a["ai_status"] == "completed"
    assert a["coverage"]["transcript"]["status"] == "failed"
    assert a["coverage"]["complete"] is False
    assert a["readiness"]["verdict"] == "review"
    row = next(c for c in a["readiness"]["checklist"] if c["key"] == "coverage")
    assert row["status"] == "warn" and "RuntimeError" in row["detail"]
    assert a["limitations"][0].startswith("This review is incomplete.")
    # The AI was told the speech was not read, not that there was none.
    prompt = "\n".join(getattr(p, "text", "") for p in provider.payload.parts)  # type: ignore[union-attr]
    assert "SPEECH NOT TRANSCRIBED" in prompt and "(no speech detected)" not in prompt
    html = client.get(f"/api/analyses/{a['id']}/report.html").text
    assert "INCOMPLETE REVIEW" in html and "Speech was not checked" in html


@pytest.mark.slow
def test_genuine_silence_with_an_empty_ai_answer_is_ready(
    client: TestClient, plain_clip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extract_module, "get_transcriber", lambda settings: SilentTranscriber())
    monkeypatch.setattr(engine, "get_provider", lambda settings: FakeProvider())
    a = _upload(client, plain_clip)
    assert a["coverage"]["complete"] is True
    assert a["coverage"]["transcript"]["detail"] == "No speech detected"
    assert a["readiness"]["verdict"] == "ready", (
        [(c["key"], c["status"], c["detail"]) for c in a["readiness"]["checklist"]],
        [(f["title"], f["finding_type"], f["severity"]) for f in a["findings"]],
    )
    html = client.get(f"/api/analyses/{a['id']}/report.html").text
    assert "INCOMPLETE REVIEW" not in html


@pytest.mark.slow
def test_uncited_ai_finding_never_reaches_findings_score_or_verdict(
    client: TestClient, plain_clip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    invented = AIFinding(
        category="harmful_content",
        finding_type="observed_evidence",
        severity="critical",
        confidence="high",
        title="Dangerous act shown",
        explanation="e",
        evidence=[AIEvidence(source="frame", ref_id="F1", detail="person on a ledge", quote=None)],
        start_seconds=1.0,
        end_seconds=2.0,
        policy_rule_ids=["YT-MADE-UP-7", "META-CS-VIOLENCE"],
        suggested_action="cut it",
        context_exception=None,
        requires_human_review=False,
    )
    monkeypatch.setattr(extract_module, "get_transcriber", lambda settings: SilentTranscriber())
    monkeypatch.setattr(engine, "get_provider", lambda settings: FakeProvider([invented]))
    brief = '{"brand": "Glow", "must_say": ["patch test first"]}'
    a = _upload(client, plain_clip, brief=brief)

    titles = [f["title"] for f in a["findings"]]
    assert "Dangerous act shown" not in titles
    assert all(f["source"] != "ai" for f in a["findings"])
    assert a["risk_level"] == "low"
    # The verdict comes from the brief's missing line, not from the discarded critical finding.
    rows = {c["key"]: c["status"] for c in a["readiness"]["checklist"]}
    assert rows["brief"] == "fail" and a["readiness"]["verdict"] == "fix_first"
    assert rows["community"] == "pass" and rows["claims"] == "pass"
    # Legitimate uncited items stay: the brand-brief check and "cannot check" notes.
    assert any(f["category"] == "brand_brief" for f in a["findings"])
    assert any(f["finding_type"] == "cannot_check" for f in a["findings"])
    # Diagnostics keep what was discarded, for debugging.
    (record,) = a["extraction"]["ai_validation"]["discarded"]
    assert record["title"] == "Dangerous act shown" and record["severity"] == "critical"
    assert set(record["removed_citations"]) == {"YT-MADE-UP-7", "META-CS-VIOLENCE"}
    assert any("without a valid policy citation" in line for line in a["limitations"])


@pytest.mark.slow
def test_disabled_transcription_then_empty_ai_answer_is_not_ready(
    client: TestClient, plain_clip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: STT_PROVIDER=none on a video with audio must not read as silence."""
    provider = FakeProvider()
    monkeypatch.setattr(get_settings(), "stt_provider", "none")
    monkeypatch.setattr(extract_module, "get_transcriber", _no_transcriber)
    monkeypatch.setattr(engine, "get_provider", lambda settings: provider)
    a = _upload(client, plain_clip)

    assert a["ai_status"] == "completed"
    assert all(f["source"] != "ai" for f in a["findings"])
    assert a["coverage"]["transcript"]["status"] == "disabled"
    assert a["coverage"]["complete"] is False
    assert a["extraction"]["transcript"].get("disabled") is True
    assert a["readiness"]["verdict"] == "review"
    row = next(c for c in a["readiness"]["checklist"] if c["key"] == "coverage")
    assert row["status"] == "warn" and "speech recognition is turned off" in row["detail"]
    assert a["limitations"][0].startswith("This review is incomplete.")
    assert any(
        "Spoken claims, disclosures and wording were not reviewed" in x for x in a["limitations"]
    )
    prompt = "\n".join(getattr(p, "text", "") for p in provider.payload.parts)  # type: ignore[union-attr]
    assert "SPEECH NOT TRANSCRIBED: speech recognition is turned off" in prompt
    assert "(no speech detected)" not in prompt
    html = client.get(f"/api/analyses/{a['id']}/report.html").text
    assert "INCOMPLETE REVIEW" in html and "speech recognition is turned off" in html


@pytest.mark.slow
def test_no_audio_track_stays_complete_when_transcription_is_off(
    client: TestClient, mute_clip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing to transcribe is complete coverage whether or not STT is configured."""
    monkeypatch.setattr(get_settings(), "stt_provider", "none")
    monkeypatch.setattr(extract_module, "get_transcriber", _no_transcriber)
    monkeypatch.setattr(engine, "get_provider", lambda settings: FakeProvider())
    a = _upload(client, mute_clip, name="mute.mp4")

    assert a["coverage"]["transcript"] == {"status": "none", "detail": "No audio track"}
    assert a["coverage"]["complete"] is True
    assert a["readiness"]["verdict"] == "ready", (
        [(c["key"], c["status"], c["detail"]) for c in a["readiness"]["checklist"]],
        [(f["title"], f["finding_type"], f["severity"]) for f in a["findings"]],
    )
    html = client.get(f"/api/analyses/{a['id']}/report.html").text
    assert "INCOMPLETE REVIEW" not in html

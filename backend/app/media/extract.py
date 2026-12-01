"""Run the full extraction stage for one video."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.config import Settings
from app.media import coverage
from app.media.audio import extract_audio, sound_intervals, subtract_intervals
from app.media.frames import sample_frames
from app.media.ocr import ocr_frames_with_status
from app.media.probe import MediaError, MediaInfo, media_timeout
from app.media.transcribe import get_transcriber

log = logging.getLogger(__name__)

StageCallback = Callable[[str, int], None]


def run_extraction(
    video: Path,
    work_dir: Path,
    info: MediaInfo,
    language: str,
    settings: Settings,
    on_stage: StageCallback | None = None,
) -> dict[str, Any]:
    """Returns a JSON-serialisable extraction dict. Frame images stay in ``work_dir``."""

    def stage(name: str, pct: int) -> None:
        if on_stage:
            on_stage(name, pct)

    result: dict[str, Any] = {"warnings": []}

    # --- audio + transcript -------------------------------------------------
    # A failure here is recorded as incomplete coverage, never as silence: an empty
    # transcript from a failed step must not read as "nothing was said".
    transcript: dict[str, Any] = {"provider": "none", "segments": []}
    non_speech: list[tuple[float, float]] = []
    if info.has_audio:
        stage("extracting_audio", 15)
        wav = work_dir / "audio.wav"
        sound: list[tuple[float, float]] | None = None
        failure: str | None = None
        try:
            extract_audio(video, wav, timeout=media_timeout(info.duration_seconds))
            sound = sound_intervals(wav, info.duration_seconds)
        except (MediaError, subprocess.TimeoutExpired, OSError) as exc:
            log.warning("audio extraction failed: %s", type(exc).__name__)
            failure = "the audio track could not be extracted"
        transcription_off = settings.stt_provider == "none"
        if failure is None and not transcription_off:
            stage("transcribing", 25)
            try:
                t = get_transcriber(settings).transcribe(wav, language)
                transcript = t.to_dict()
            except Exception as exc:  # STT failure should not sink the whole analysis
                log.exception("transcription failed")
                failure = f"speech recognition failed ({type(exc).__name__})"
        if failure is None and transcription_off:
            # Switched off in configuration: the audio exists but nobody listened to it,
            # which is not the same as silence.
            transcript = {"provider": "none", "segments": [], "disabled": True}
            transcript_cov = coverage.step(
                "disabled",
                "Speech was not checked: speech recognition is turned off. Spoken claims, "
                "disclosures and wording were not reviewed.",
            )
            result["warnings"].append(transcript_cov["detail"])
        elif failure is None:
            n = len(transcript["segments"])
            transcript_cov = coverage.step(
                "ok",
                f"Speech transcribed ({n} segment{'s' if n != 1 else ''})"
                if n
                else "No speech detected",
                segments=n,
            )
        else:
            transcript = {"provider": "none", "segments": [], "failed": True}
            transcript_cov = coverage.step(
                "failed",
                f"Speech was not checked: {failure}. Spoken claims, disclosures and wording "
                "were not reviewed.",
            )
            result["warnings"].append(transcript_cov["detail"])
        speech = [(s["start"], s["end"]) for s in transcript["segments"]]
        non_speech = subtract_intervals(sound or [], speech)
        result["audio"] = (
            {
                "sound_intervals": sound,
                "non_speech_sound_intervals": non_speech,
                "non_speech_seconds": round(sum(b - a for a, b in non_speech), 2),
            }
            if sound is not None
            else None
        )
        wav.unlink(missing_ok=True)
    else:
        result["audio"] = None
        result["warnings"].append("Video has no audio track; no transcript produced.")
        transcript_cov = coverage.step("none", "No audio track")
    result["transcript"] = transcript

    # --- frames ---------------------------------------------------------------
    stage("sampling_frames", 55)
    try:
        frames, frames_failed = sample_frames(
            video,
            work_dir / "frames",
            info.duration_seconds,
            threshold=settings.scene_threshold,
            interval=settings.uniform_frame_interval_seconds,
            max_frames=settings.frame_budget(info.duration_seconds),
            width=settings.frame_width,
        )
    except (MediaError, subprocess.TimeoutExpired, OSError) as exc:
        log.warning("frame sampling failed: %s", type(exc).__name__)
        frames, frames_failed = [], 1
    result["frames"] = [
        {"id": f.id, "timestamp": f.timestamp, "reason": f.reason, "file": f.path.name}
        for f in frames
    ]
    attempted = len(frames) + frames_failed
    if not frames:
        frames_cov = coverage.step(
            "failed",
            "Frames were not checked: no frames could be extracted, so the visuals were not "
            "reviewed.",
            attempted=attempted,
            extracted=0,
        )
    elif frames_failed:
        frames_cov = coverage.step(
            "partial",
            f"Frames were only partly checked: {frames_failed} of {attempted} sampled frames "
            "could not be extracted.",
            attempted=attempted,
            extracted=len(frames),
        )
    else:
        frames_cov = coverage.step(
            "ok",
            f"{len(frames)} frame{'s' if len(frames) != 1 else ''} sampled",
            attempted=attempted,
            extracted=len(frames),
        )
    if frames_cov["status"] != "ok":
        result["warnings"].append(frames_cov["detail"])

    # --- OCR ------------------------------------------------------------------
    if not settings.ocr_enabled:
        result["ocr"] = []
        ocr_cov = coverage.step(
            "disabled", "On-screen text was not checked: text reading is turned off."
        )
    elif not frames:
        result["ocr"] = []
        ocr_cov = coverage.step(
            "failed", "On-screen text was not checked: there were no frames to read."
        )
    else:
        stage("reading_on_screen_text", 65)
        ocr, ocr_failed = ocr_frames_with_status(
            [(f.id, f.timestamp, f.path) for f in frames], language, settings.tesseract_cmd
        )
        result["ocr"] = [
            {
                "id": o.id,
                "frame_id": o.frame_id,
                "timestamp": o.timestamp,
                "text": o.text,
                "mean_confidence": o.mean_confidence,
            }
            for o in ocr
        ]
        if ocr_failed == len(frames):
            ocr_cov = coverage.step(
                "failed",
                "On-screen text was not checked: text recognition failed on every frame.",
                attempted=len(frames),
                failed=ocr_failed,
            )
        elif ocr_failed:
            ocr_cov = coverage.step(
                "partial",
                f"On-screen text was only partly checked: text recognition failed on "
                f"{ocr_failed} of {len(frames)} frames.",
                attempted=len(frames),
                failed=ocr_failed,
            )
        else:
            ocr_cov = coverage.step(
                "ok",
                f"On-screen text read ({len(ocr)} distinct item{'s' if len(ocr) != 1 else ''})"
                if ocr
                else "No on-screen text detected",
                attempted=len(frames),
                failed=0,
            )
    if ocr_cov["status"] not in coverage.COMPLETE:
        result["warnings"].append(ocr_cov["detail"])

    result["coverage"] = coverage.build(transcript_cov, frames_cov, ocr_cov)
    return result

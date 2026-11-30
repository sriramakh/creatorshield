"""On-screen text detection with the Tesseract CLI."""

from __future__ import annotations

import csv
import io
import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.languages import TESS_LANGS


@dataclass
class OcrResult:
    id: str
    frame_id: str
    timestamp: float
    text: str
    mean_confidence: float


def ocr_image_checked(
    image: Path, language: str, tesseract_cmd: str = "tesseract"
) -> tuple[str, float] | None:
    """(text, mean confidence), or None when Tesseract did not run successfully.

    ("", 0.0) means Tesseract ran and found no confident text, which is a valid result;
    None (timeout, non-zero exit, missing binary or language pack) is a failure.
    """
    try:
        proc = _run_tesseract(image, language, tesseract_cmd)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    return _parse_tsv(proc.stdout)


def ocr_image(image: Path, language: str, tesseract_cmd: str = "tesseract") -> tuple[str, float]:
    """Return (text, mean word confidence 0-100). Low-confidence words are dropped."""
    return ocr_image_checked(image, language, tesseract_cmd) or ("", 0.0)


def _run_tesseract(
    image: Path, language: str, tesseract_cmd: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            tesseract_cmd,
            str(image),
            "stdout",
            "-l",
            TESS_LANGS.get(language, "eng"),
            "--psm",
            "11",
            "tsv",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )


def _parse_tsv(stdout: str) -> tuple[str, float]:
    words: list[str] = []
    confs: list[float] = []
    reader = csv.DictReader(io.StringIO(stdout), delimiter="\t", quoting=csv.QUOTE_NONE)
    for row in reader:
        text = (row.get("text") or "").strip()
        try:
            conf = float(row.get("conf") or -1)
        except ValueError:
            conf = -1
        # psm 11 (sparse text) on video frames produces many junk tokens;
        # keep only reasonably confident, non-trivial words.
        if text and conf >= 70 and (len(text) > 1 or text.isalnum()):
            words.append(text)
            confs.append(conf)
    mean = sum(confs) / len(confs) if confs else 0.0
    return " ".join(words), round(mean, 1)


def ocr_frames_with_status(
    frames: list[tuple[str, float, Path]], language: str, tesseract_cmd: str = "tesseract"
) -> tuple[list[OcrResult], int]:
    """OCR every frame. Returns (deduplicated results, number of frames OCR failed on)."""
    results: list[OcrResult] = []
    seen: set[str] = set()
    failed = 0
    for frame_id, ts, path in frames:
        read = ocr_image_checked(path, language, tesseract_cmd)
        if read is None:
            failed += 1
            continue
        text, conf = read
        norm = " ".join(text.lower().split())
        if len(norm) < 3 or norm in seen:
            continue
        seen.add(norm)
        results.append(OcrResult(f"O{len(results) + 1}", frame_id, ts, text, conf))
    return results, failed


def ocr_frames(
    frames: list[tuple[str, float, Path]], language: str, tesseract_cmd: str = "tesseract"
) -> list[OcrResult]:
    return ocr_frames_with_status(frames, language, tesseract_cmd)[0]

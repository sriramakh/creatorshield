"""Spoken/written languages a review can be run in.

One place for the codes, the names shown to people and the AI, and the Tesseract packs used for
on-screen text. Whisper accepts the same ISO 639-1 codes. Indic languages also load English for
OCR because captions and stickers commonly mix scripts; Spanish is Latin script, so its own pack
reads English words as well.

Rule-based keyword checks (claims, community-guideline wording) are written for English and Hindi;
for the other languages the native word for "advertisement" is recognised as a disclosure label and
everything else relies on the AI review, which reads the transcript in the original script.
Spanish also has its disclosure labels ("publicidad", "patrocinado", "colaboración pagada"), their
denials and common promotion wording ("usa mi código") in the rule-based checks.
"""

from __future__ import annotations

from typing import NamedTuple


class LanguageInfo(NamedTuple):
    name: str  # English name, used in prompts and reports
    native: str  # endonym, shown in the UI
    tesseract: str  # Tesseract language packs


LANGUAGES: dict[str, LanguageInfo] = {
    "en": LanguageInfo("English", "English", "eng"),
    "hi": LanguageInfo("Hindi", "हिन्दी", "hin+eng"),
    "ta": LanguageInfo("Tamil", "தமிழ்", "tam+eng"),
    "te": LanguageInfo("Telugu", "తెలుగు", "tel+eng"),
    "ml": LanguageInfo("Malayalam", "മലയാളം", "mal+eng"),
    "kn": LanguageInfo("Kannada", "ಕನ್ನಡ", "kan+eng"),
    "es": LanguageInfo("Spanish", "Español", "spa"),
}

LANGUAGE_NAMES = {code: info.name for code, info in LANGUAGES.items()}
TESS_LANGS = {code: info.tesseract for code, info in LANGUAGES.items()}


def public() -> list[dict[str, str]]:
    return [
        {"id": code, "label": info.name, "native": info.native} for code, info in LANGUAGES.items()
    ]

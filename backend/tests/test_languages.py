"""Review languages: English, Hindi, Tamil, Telugu, Malayalam and Kannada."""

from __future__ import annotations

from collections.abc import Iterator
from typing import get_args

import pytest
from fastapi.testclient import TestClient

from app.analysis import market_disclosure
from app.analysis.disclosure import caption_disclosure
from app.analysis.prompt import LANGUAGE_NAMES as PROMPT_NAMES
from app.api.routes import LANGUAGES as ROUTE_LANGUAGES
from app.languages import LANGUAGES, TESS_LANGS
from app.main import app
from app.media.ocr import TESS_LANGS as OCR_LANGS
from app.reports.render import LANGUAGE_NAMES as REPORT_NAMES
from app.schemas import Language, WorkspaceSettingsIn

INDIC = ["ta", "te", "ml", "kn"]


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


def test_one_language_list_everywhere() -> None:
    codes = {"en", "hi", "ta", "te", "ml", "kn"}
    assert set(get_args(Language)) == codes == set(LANGUAGES) == set(ROUTE_LANGUAGES)
    assert set(PROMPT_NAMES) == set(REPORT_NAMES) == set(OCR_LANGS) == codes
    assert PROMPT_NAMES["ml"] == "Malayalam"


@pytest.mark.parametrize(
    ("code", "pack"), [("ta", "tam+eng"), ("te", "tel+eng"), ("ml", "mal+eng"), ("kn", "kan+eng")]
)
def test_indic_ocr_loads_its_script_and_english(code: str, pack: str) -> None:
    assert TESS_LANGS[code] == pack


def test_config_lists_languages_with_native_names(client: TestClient) -> None:
    langs = client.get("/api/config").json()["languages"]
    assert [lang["id"] for lang in langs] == ["en", "hi", "ta", "te", "ml", "kn"]
    assert {lang["id"]: lang["native"] for lang in langs}["kn"] == "ಕನ್ನಡ"


@pytest.mark.parametrize("code", INDIC)
def test_workspace_default_language_accepts_indic(code: str) -> None:
    assert WorkspaceSettingsIn(default_language=code).default_language == code


def test_upload_rejects_unknown_language_with_the_list(client: TestClient) -> None:
    r = client.post(
        "/api/analyses",
        files={"file": ("a.mp4", b"x", "video/mp4")},
        data={"platform": "instagram_reels", "language": "fr"},
    )
    assert r.status_code == 422
    assert "ta" in r.json()["detail"] and "kn" in r.json()["detail"]


# "Advertisement" in each script, as an opening label or hashtag.
LABELS = {"ta": "விளம்பரம்", "te": "ప్రకటన", "ml": "പരസ്യം", "kn": "ಜಾಹೀರಾತು"}


@pytest.mark.parametrize("word", LABELS.values())
@pytest.mark.parametrize("shape", ["{w}: Glow serum", "#{w} Glow serum"])
def test_native_ad_label_counts_as_disclosure(word: str, shape: str) -> None:
    caption = shape.format(w=word)
    assert caption_disclosure(caption)
    found = market_disclosure.find_labels(caption)
    assert found and found[0].kind == "ad" and not found[0].denied
    by_market = market_disclosure.assess(caption, ["IN", "US", "UK"])["by_market"]
    assert {m: v["status"] for m, v in by_market.items()} == {
        "IN": "clear",
        "US": "clear",
        "UK": "clear",
    }


@pytest.mark.parametrize(
    "caption",
    [
        "इसमें विज्ञापन नहीं है",  # Hindi: there is no ad in this
        "இது விளம்பரம் இல்லை",  # Tamil: this is not an ad
        "ఇది ప్రకటన కాదు",  # Telugu: this is not an ad
        "ఇందులో ప్రకటన లేదు",  # Telugu: there is no ad in this
        "ഇത് പരസ്യം അല്ല",  # Malayalam: this is not an ad
        "ഇതിൽ പരസ്യം ഇല്ല",  # Malayalam: there is no ad in this
        "ಇದು ಜಾಹೀರಾತು ಅಲ್ಲ",  # Kannada: this is not an ad
        "ಇದರಲ್ಲಿ ಜಾಹೀರಾತು ಇಲ್ಲ",  # Kannada: there is no ad in this
    ],
)
def test_a_denial_after_the_word_is_not_a_disclosure(caption: str) -> None:
    assert not caption_disclosure(caption)
    found = market_disclosure.find_labels(caption)
    assert all(f.denied for f in found)


@pytest.mark.parametrize(
    "caption",
    [
        "ഇത് പരസ്യമല്ല",  # Malayalam, fused: this is not an ad
        "இது விளம்பரமில்லை",  # Tamil, fused
        "ಇದು ಜಾಹೀರಾತಲ್ಲ",  # Kannada, fused
    ],
)
def test_fused_negative_forms_are_not_labels(caption: str) -> None:
    assert market_disclosure.find_labels(caption) == []
    assert not caption_disclosure(caption)

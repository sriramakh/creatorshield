"""Review languages: English, Hindi, Tamil, Telugu, Malayalam, Kannada and Spanish."""

from __future__ import annotations

from collections.abc import Iterator
from typing import get_args

import pytest
from fastapi.testclient import TestClient

from app.analysis import market_disclosure
from app.analysis.deterministic import has_promo_signals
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
    codes = {"en", "hi", "ta", "te", "ml", "kn", "es"}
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
    assert [lang["id"] for lang in langs] == ["en", "hi", "ta", "te", "ml", "kn", "es"]
    natives = {lang["id"]: lang["native"] for lang in langs}
    assert natives["kn"] == "ಕನ್ನಡ" and natives["es"] == "Español"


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
    assert "ta" in r.json()["detail"] and "kn" in r.json()["detail"] and "es" in r.json()["detail"]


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


# --- Spanish -------------------------------------------------------------------------------


def test_spanish_ocr_pack_and_workspace_default() -> None:
    assert TESS_LANGS["es"] == "spa"
    assert WorkspaceSettingsIn(default_language="es").default_language == "es"


def _status(caption: str) -> dict[str, str]:
    by_market = market_disclosure.assess(caption, ["IN", "US", "UK"])["by_market"]
    return {m: v["status"] for m, v in by_market.items()}


@pytest.mark.parametrize(
    "caption",
    ["Publicidad: sérum Glow", "#publicidad Sérum Glow", "PUBLICIDAD 📢 Sérum Glow"],
)
def test_spanish_publicidad_is_the_ad_label(caption: str) -> None:
    assert caption_disclosure(caption)
    found = market_disclosure.find_labels(caption)
    assert found[0].kind == "ad" and not found[0].denied
    assert _status(caption) == {"IN": "clear", "US": "clear", "UK": "clear"}


@pytest.mark.parametrize(
    ("caption", "kind", "status"),
    [
        # Sponsored: ASCI and FTC list it; the ASA and CMA advise against it.
        (
            "Patrocinado por Glow. Mi rutina",
            "sponsored",
            {"IN": "clear", "US": "clear", "UK": "unclear"},
        ),
        (
            "#patrocinada rutina de mañana",
            "sponsored",
            {"IN": "clear", "US": "clear", "UK": "unclear"},
        ),
        (
            "Colaboración pagada con Glow",
            "paid_partnership",
            {"IN": "clear", "US": "clear", "UK": "unclear"},
        ),
        # Collaboration: ASCI lists it; the FTC calls "collab" vague.
        (
            "En colaboración con Glow 💛",
            "collaboration",
            {"IN": "clear", "US": "unclear", "UK": "unclear"},
        ),
        (
            "#colaboración con Glow",
            "collaboration",
            {"IN": "clear", "US": "unclear", "UK": "unclear"},
        ),
        (
            "Afiliado: enlace en mi bio",
            "affiliate",
            {"IN": "clear", "US": "unclear", "UK": "unclear"},
        ),
    ],
)
def test_spanish_labels_are_judged_per_market(
    caption: str, kind: str, status: dict[str, str]
) -> None:
    found = [f for f in market_disclosure.find_labels(caption) if not f.denied]
    assert found and found[0].kind == kind
    assert _status(caption) == status


@pytest.mark.parametrize(
    ("caption", "kind"),
    [
        ("#publi rutina de mañana", "publi"),
        ("#regalo de la marca", "gifted"),
        ("#embajadora de Glow", "ambassador"),
        ("Gracias a @glow por todo", "thanks"),
    ],
)
def test_spanish_weak_wording_is_clear_nowhere(caption: str, kind: str) -> None:
    assert [f.kind for f in market_disclosure.find_labels(caption)] == [kind]
    assert _status(caption) == {"IN": "unclear", "US": "unclear", "UK": "unclear"}


def test_regalado_por_a_brand_is_the_us_gifted_by_label() -> None:
    caption = "Regalado por Glow, opinión sincera"
    assert [f.kind for f in market_disclosure.find_labels(caption)] == ["gifted_by"]
    assert _status(caption)["US"] == "clear"


@pytest.mark.parametrize(
    "caption",
    [
        "Esto no es publicidad",
        "No es una colaboración pagada",
        "Nada de publicidad, lo compré yo",
        "No patrocinado. Lo compré yo",
        "Tal vez patrocinado",
        "¿Es publicidad?",
        "¿Esto es publicidad o no?",
        "Publicidad: no",
    ],
)
def test_spanish_denials_and_questions_are_not_disclosures(caption: str) -> None:
    assert not caption_disclosure(caption)
    assert all(f.denied for f in market_disclosure.find_labels(caption) if f.kind != "publi")


@pytest.mark.parametrize(
    "caption",
    [
        "Anuncio importante: nuevo vídeo el lunes",  # "anuncio" also means "announcement"
        "Colaboración con mi mamá en la cocina",  # family, not a brand
        "Un vídeo sobre la publicidad engañosa",  # talks about advertising, labels nothing
    ],
)
def test_spanish_prose_is_not_a_label(caption: str) -> None:
    assert not caption_disclosure(caption)


@pytest.mark.parametrize(
    "caption",
    [
        "Usa mi código GLOW20",
        "Código de descuento en la descripción",
        "20% de descuento solo hoy",
        "El link está en mi bio",
        "Enlace en mi perfil",
        "En colaboración con Glow",
    ],
)
def test_spanish_promotion_wording_is_a_promotion_signal(caption: str) -> None:
    assert has_promo_signals(caption, [], {})


def test_spanish_everyday_speech_is_not_a_promotion() -> None:
    assert not has_promo_signals("Hoy os enseño mi rutina de mañana y mi desayuno", [], {})

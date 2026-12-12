"""Spanish keyword checks: health claims and community-guideline risk flags.

The AI review reads Spanish already; these are the wording backstops that run
without it. Each group has a real claim that must be caught and everyday
Spanish that must not be.
"""

from __future__ import annotations

import pytest

from app.analysis.deterministic import run_deterministic_checks
from tests.test_community_guidelines import _flags
from tests.test_deterministic import CLAIM_TITLE, _titles_for, extraction


@pytest.mark.parametrize(
    "line",
    [
        "este té cura la diabetes en dos semanas",
        "resultados garantizados en tu piel",
        "te garantizamos que vas a bajar de peso",
        "una crema milagrosa para las arrugas",
        "es un remedio milagro para el dolor",
        "es cien por cien natural y 100% efectivo",
        "lo que los médicos no te dicen sobre el azúcar",
        "perdí 12 kilos en un mes con esto",
        "la solución definitiva contra el acné",
        "blanqueamiento de la piel en siete días",
    ],
)
def test_spanish_health_claims_are_caught(line: str) -> None:
    assert CLAIM_TITLE in _titles_for(line), line


@pytest.mark.parametrize(
    "line",
    [
        "el cura del pueblo bendijo la casa",
        "hoy probamos jamón curado y queso curado",
        "llegamos de milagro al aeropuerto",
        "te garantizo que te vas a reír",
        "envío garantizado en 24 horas",
        "subimos a la montaña y bajamos al pueblo",
    ],
)
def test_everyday_spanish_is_not_a_health_claim(line: str) -> None:
    assert CLAIM_TITLE not in _titles_for(line), line


def test_spanish_guaranteed_returns_is_a_finance_flag_not_a_cure_claim() -> None:
    line = "rendimientos garantizados del 20 por ciento, inversión sin riesgo"
    flags = _flags("youtube_shorts", [line])
    assert any("guaranteed-returns" in f.title for f in flags)
    assert CLAIM_TITLE not in _titles_for(line)


@pytest.mark.parametrize(
    ("line", "title_part"),
    [
        ("pornografía infantil", "sexual content involving a minor"),
        ("esa gente son cucarachas", "hate speech"),
        ("sé dónde vives, ten cuidado", "harassment"),
        ("te voy a matar cuando salgas", "harassment"),
        ("vídeo de un hombre decapitado", "violent or graphic"),
        ("link al porno en mi perfil", "nudity or sexual content"),
        ("cómo hacer una bomba casera", "dangerous or harmful act"),
        ("hoy hacemos el reto del desmayo", "dangerous or harmful act"),
        ("cómo ocultar los cortes a tus padres", "self-harm"),
        ("niños fumando porros en el parque", "regulated goods involving a minor"),
        ("vendo pistola, escríbeme", "firearm sale"),
        ("se vende cocaína, mándame un mensaje", "drug, tobacco, alcohol or gambling"),
        ("pronósticos garantizados para el fin de semana", "drug, tobacco, alcohol or gambling"),
        ("duplica tu dinero en una semana", "guaranteed-returns"),
        ("las vacunas causan autismo", "medical misinformation"),
        ("hay que tomar dióxido de cloro", "medical misinformation"),
        ("vota por sms al 5555", "election misinformation"),
        ("sígueme y te sigo", "engagement bait"),
        ("comenta para ganar un iPhone", "engagement bait"),
        ("qué mierda de día", "strong language"),
        ("película completa en español", "reused clip"),
        ("créditos a su autor original", "reused clip"),
    ],
)
def test_spanish_community_guideline_flags(line: str, title_part: str) -> None:
    titles = [f.title for f in _flags("youtube_shorts", [line])]
    assert any(title_part in t for t in titles), (line, titles)


@pytest.mark.parametrize(
    "line",
    [
        "hoy preparamos una bomba de baño con lavanda",
        "compré una pistola de agua para el verano",
        "vendo mi pistola de silicona, casi nueva",
        "caminar a pie desnudo por la playa",
        "se ve a ojo desnudo desde aquí",
        "esta película es una apuesta segura",
        "receta: compra vino blanco para la salsa",
        "en este nivel te voy a matar, prepárate",
        "no te mates trabajando",
        "los perros son animales muy leales",
    ],
)
def test_everyday_spanish_is_not_a_community_guideline_flag(line: str) -> None:
    flags = [f for f in _flags("youtube_shorts", [line]) if f.severity not in ("low",)]
    assert flags == [], (line, [(f.title, f.severity) for f in flags])


def test_spanish_and_english_lines_are_checked_together() -> None:
    out = run_deterministic_checks(
        "instagram_reels",
        "",
        [],
        extraction(["guaranteed results", "y resultados garantizados en tu piel"]),
        20,
    )
    claims = [f for f in out if f.title == CLAIM_TITLE]
    assert len(claims) == 1
    assert len(claims[0].evidence) == 2

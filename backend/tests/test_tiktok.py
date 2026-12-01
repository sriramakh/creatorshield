"""TikTok as a review target: its rules, its own checks and the India availability note."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import markets as market_registry
from app.analysis import tiktok
from app.analysis.community_guidelines import TIKTOK_DEFAULT_RULES, TIKTOK_PACK_RULES
from app.analysis.cross_check import TIKTOK_SPAM_RULES
from app.analysis.deterministic import TIKTOK_RULES, run_deterministic_checks
from app.config import get_settings
from app.main import app
from app.policies.kb import PolicyKB, load_kb


@pytest.fixture(scope="module")
def kb() -> PolicyKB:
    return load_kb(get_settings().policy_kb_path)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


def ext(segments: list[str] | None = None, ocr: list[str] | None = None) -> dict[str, Any]:
    return {
        "transcript": {
            "segments": [
                {"id": f"T{i + 1}", "start": i * 3.0, "end": i * 3.0 + 3, "text": t}
                for i, t in enumerate(segments or [])
            ]
        },
        "ocr": [
            {"id": f"O{i + 1}", "frame_id": "F1", "timestamp": 5.0 + i, "text": t}
            for i, t in enumerate(ocr or [])
        ],
        "audio": {"non_speech_sound_intervals": []},
    }


def run(platform: str, caption: str, duration: float = 75.0, **kw: Any) -> list[Any]:
    return run_deterministic_checks(platform, caption, [], ext(), duration, **kw)


def by_rule(findings: list[Any], rule_id: str) -> list[Any]:
    return [f for f in findings if rule_id in f.policy_rule_ids]


# ---- knowledge base ---------------------------------------------------------------


def test_tiktok_rules_are_official_dated_and_scoped_to_tiktok(kb: PolicyKB) -> None:
    rules = [r for r in kb.rules if r.platform == "tiktok"]
    assert len(rules) == 27
    for rule in rules:
        assert rule.id.startswith("TT-")
        assert rule.official_url.host in {"www.tiktok.com", "support.tiktok.com"}
        assert rule.verified_on == date(2026, 12, 1)
    tt = {r.id for r in kb.rules_for_platform("tiktok", ["US"])}
    assert "TT-BC-PROHIBITED" in tt and "YT-CG-SPAM" not in tt and "META-CS-SPAM" not in tt
    assert "TT-BC-PROHIBITED" not in {r.id for r in kb.rules_for_platform("instagram_reels")}


def test_every_tiktok_citation_exists_and_applies_to_tiktok(kb: PolicyKB) -> None:
    every = list(market_registry.MARKETS)
    cited = {
        *[i for ids in TIKTOK_RULES.values() for i in ids],
        *[i for ids in TIKTOK_PACK_RULES.values() for i in ids],
        *TIKTOK_DEFAULT_RULES,
        *TIKTOK_SPAM_RULES,
        "TT-BC-PROHIBITED",
        "TT-BC-RESTRICTED",
        "TT-CRP",
    }
    for rule_id in cited:
        assert kb.applies(rule_id, "tiktok", every), rule_id
    # Every community-guideline pack has a TikTok rule of its own.
    from app.analysis.community_guidelines import PACKS

    assert {p.key for p in PACKS} <= set(TIKTOK_PACK_RULES)


# ---- disclosure and branded content ----------------------------------------------


def test_missing_disclosure_cites_tiktok_rules_and_its_setting() -> None:
    out = run("tiktok", "Loving this serum! Use my code GLOW20 for 20% off")
    f = next(f for f in out if f.title.startswith("Promotional language"))
    assert f.policy_rule_ids[:2] == ["TT-CG-COMMERCIAL-DISCLOSURE", "TT-BC-POLICY"]
    assert "TikTok's content disclosure setting" in f.suggested_action
    assert not any(r.startswith(("YT-", "META-", "IG-")) for x in out for r in x.policy_rule_ids)


def test_branded_content_for_a_banned_industry_is_flagged_on_tiktok_only() -> None:
    caption = "Ad: my morning detox tea from SlimCo, code SLIM20 for 20% off"
    out = run("tiktok", caption)
    (banned,) = by_rule(out, "TT-BC-PROHIBITED")
    assert banned.severity == "high" and banned.requires_human_review
    assert "weight-loss products and services" in banned.title
    assert banned.evidence[0]["source"] == "caption"
    # Instagram has its own branded-content rules; TikTok's do not apply there.
    assert not by_rule(run("instagram_reels", caption), "TT-BC-PROHIBITED")


def test_a_declared_sponsorship_makes_the_content_commercial() -> None:
    sponsored = {"relationship": "paid", "sponsors": ["VapeCo"]}
    out = run("tiktok", "New flavours just dropped", sponsorship=sponsored)
    assert not by_rule(out, "TT-BC-PROHIBITED")  # nothing names a banned product
    out = run("tiktok", "My new vape is here", sponsorship=sponsored)
    assert by_rule(out, "TT-BC-PROHIBITED")


def test_non_commercial_mentions_are_not_branded_content() -> None:
    out = run("tiktok", "Two years since I quit vaping and cigarettes. Proud of me")
    assert not by_rule(out, "TT-BC-PROHIBITED") and not by_rule(out, "TT-BC-RESTRICTED")


def test_restricted_industry_asks_for_a_tiktok_approved_brand() -> None:
    out = run("tiktok", "#ad Cheers with BrewCo beer this weekend")
    (restricted,) = by_rule(out, "TT-BC-RESTRICTED")
    assert restricted.severity == "low"
    assert "TikTok One" in restricted.explanation and "alcohol" in restricted.title


def test_a_banned_phrase_is_not_also_reported_as_restricted() -> None:
    out = run("tiktok", "#ad These weight loss supplements changed my mornings")
    assert by_rule(out, "TT-BC-PROHIBITED")
    assert not by_rule(out, "TT-BC-RESTRICTED")


# ---- Creator Rewards Program -----------------------------------------------------


def test_short_or_sponsored_videos_get_an_informational_rewards_note() -> None:
    (short,) = by_rule(run("tiktok", "Morning routine", duration=20.0), "TT-CRP")
    assert short.severity == "info" and "20 seconds" in short.explanation
    assert not by_rule(run("tiktok", "Morning routine", duration=75.0), "TT-CRP")
    (sponsored,) = by_rule(run("tiktok", "#ad thanks BrewCo", duration=75.0), "TT-CRP")
    assert "promotional" in sponsored.explanation
    # A caption check has no video length to judge.
    assert not by_rule(
        run("tiktok", "Morning routine", duration=0.0, analysis_mode="caption_only"), "TT-CRP"
    )


def test_no_tiktok_only_checks_on_other_platforms() -> None:
    out = run("youtube_shorts", "#ad detox tea, code SLIM20", duration=20.0)
    assert not [f for f in out for r in f.policy_rule_ids if r.startswith("TT-")]


# ---- India availability -----------------------------------------------------------


def test_india_note_only_for_tiktok_with_india_selected() -> None:
    notes = tiktok.platform_notes("tiktok", ["IN", "US"])
    assert len(notes) == 2 and "29 June 2020" in notes[0]
    assert tiktok.platform_notes("tiktok", ["US", "UK"]) == []
    assert tiktok.platform_notes("instagram_reels", ["IN"]) == []


# ---- API ---------------------------------------------------------------------------


def test_quick_check_for_tiktok(client: TestClient) -> None:
    res = client.post(
        "/api/quick-check",
        json={
            "platform": "tiktok",
            "caption": "Ad: detox tea from SlimCo, code SLIM20",
            "markets": ["IN", "US"],
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["platform"] == "tiktok"
    assert any("TT-BC-PROHIBITED" in f["policy_rule_ids"] for f in body["findings"])
    assert body["readiness"]["verdict"] == "fix_first"
    assert "29 June 2020" in body["platform_notes"][0]
    assert "TikTok's content disclosure setting" in body["caption_fix"]["note"]


@pytest.mark.slow
def test_tiktok_upload_end_to_end(client: TestClient, sample_promo_en: Path) -> None:
    form = {
        "platform": "tiktok",
        "language": "en",
        "caption": "Sponsored by GlowUp. Use code GLOW20 for 20% off",
        "hashtags": "",
        "markets": "IN,US",
    }
    with sample_promo_en.open("rb") as fh:
        res = client.post(
            "/api/analyses",
            files={"file": (sample_promo_en.name, fh, "video/mp4")},
            data=form,
        )
    assert res.status_code == 202, res.text
    a = client.get(f"/api/analyses/{res.json()['id']}").json()
    assert a["status"] == "completed", a.get("error_message")
    assert a["platform"] == "tiktok"
    cited = {r for f in a["findings"] for r in f["policy_rule_ids"]}
    assert any(r.startswith("TT-") for r in cited)
    assert not any(r.startswith(("YT-", "META-", "IG-")) for r in cited)
    assert any("29 June 2020" in line for line in a["limitations"])
    html = client.get(f"/api/analyses/{a['id']}/report.html").text
    assert '<div class="v">TikTok</div>' in html
    assert "<code>TT-" in html and "29 June 2020" in html

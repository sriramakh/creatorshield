from __future__ import annotations

from typing import Any

import pytest

from app.analysis.risk import compute_risk
from app.analysis.validation import normalise_for_quote, validate_ai_output
from app.config import get_settings
from app.policies.kb import load_kb
from app.schemas import AIAnalysisOutput, AIEvidence, AIFinding

KB = load_kb(get_settings().policy_kb_path)
EXTRACTION: dict[str, Any] = {
    "transcript": {
        "segments": [
            {"id": "T1", "start": 2.0, "end": 5.0, "text": "hello everyone, welcome back"},
            {
                "id": "T2",
                "start": 5.0,
                "end": 9.0,
                "text": "this serum cured my acne in three days",
            },
            {"id": "T3", "start": 9.0, "end": 12.0, "text": "use code GLOW20 for twenty percent"},
        ]
    },
    "frames": [
        {"id": "F1", "timestamp": 0.0, "reason": "first", "file": "F1.jpg"},
        {"id": "F2", "timestamp": 8.0, "reason": "uniform", "file": "F2.jpg"},
    ],
    "ocr": [{"id": "O1", "frame_id": "F2", "timestamp": 8.0, "text": "50% OFF"}],
}
CAPTION = "My new holy grail! Use code GLOW20, link in bio"


def ev(source: str, ref_id: str, detail: str = "d", quote: str | None = None) -> AIEvidence:
    return AIEvidence(source=source, ref_id=ref_id, detail=detail, quote=quote)  # type: ignore[arg-type]


def finding(**kw: Any) -> AIFinding:
    base: dict[str, Any] = dict(
        category="spam_deception",
        finding_type="observed_evidence",
        severity="medium",
        confidence="high",
        title="t",
        explanation="e",
        evidence=[],
        start_seconds=None,
        end_seconds=None,
        policy_rule_ids=["YT-CG-SPAM"],
        suggested_action="a",
        context_exception=None,
        requires_human_review=False,
    )
    base.update(kw)
    return AIFinding(**base)


def run(
    *findings: AIFinding,
    platform: str = "youtube_shorts",
    injected: bool = False,
    is_mock: bool = False,
    markets: list[str] | None = None,
    extraction: dict[str, Any] | None = None,
    duration: float | None = 27.0,
    diagnostics: list[dict[str, Any]] | None = None,
):  # type: ignore[no-untyped-def]
    out = AIAnalysisOutput(
        summary="s",
        context_assessment="c",
        findings=list(findings),
        unassessable=[],
        embedded_instructions_detected=injected,
    )
    return validate_ai_output(
        out,
        kb=KB,
        platform=platform,
        extraction=EXTRACTION if extraction is None else extraction,
        duration=duration,
        is_mock=is_mock,
        markets=markets,
        caption=CAPTION,
        hashtags=["skincare", "glowup"],
        diagnostics=diagnostics,
    )


# --- citations ------------------------------------------------------------------


def test_citation_for_other_platform_is_removed_keeping_the_valid_one() -> None:
    (f,), _ = run(finding(policy_rule_ids=["META-CS-SPAM", "YT-CG-SPAM"]))
    assert f.policy_rule_ids == ["YT-CG-SPAM"]
    assert any("does not apply" in n for n in f.validation_notes)


def test_citations_are_normalised_and_deduplicated() -> None:
    (f,), _ = run(finding(policy_rule_ids=[" yt-cg-spam ", "YT-CG-SPAM"]))
    assert f.policy_rule_ids == ["YT-CG-SPAM"]


@pytest.mark.parametrize(
    ("cited", "platform", "markets"),
    [
        (["YT-MADE-UP-99"], "youtube_shorts", ["IN"]),  # invented
        (["META-CS-SPAM", "IG-PAID-PARTNERSHIP"], "youtube_shorts", ["IN"]),  # wrong platform
        (
            ["UK-ASA-INFLUENCER-GUIDE", "US-FTC-DISCLOSURES-101"],
            "instagram_reels",
            ["IN"],
        ),  # wrong market
        (
            ["YT-MADE-UP-1", "META-CS-SPAM", "UK-CMA-HIDDEN-ADS"],
            "youtube_shorts",
            ["IN"],
        ),  # all three
        ([], "youtube_shorts", ["IN"]),  # nothing cited
    ],
)
def test_finding_left_without_a_valid_citation_is_discarded_with_diagnostics(
    cited: list[str], platform: str, markets: list[str]
) -> None:
    diagnostics: list[dict[str, Any]] = []
    findings, notes = run(
        finding(
            severity="critical",
            policy_rule_ids=cited,
            evidence=[ev("transcript", "T2", quote="cured my acne")],
        ),
        platform=platform,
        markets=markets,
        diagnostics=diagnostics,
    )
    assert findings == []
    assert compute_risk(findings) == (0, "low")
    (record,) = diagnostics
    assert record["reason"] == "no_valid_citation" and record["severity"] == "critical"
    assert record["cited"] == cited
    assert len(record["removed_citations"]) == len(cited)
    assert record["evidence_refs"] == ["T2"]
    assert any("without a valid policy citation" in n for n in notes)


def test_market_rule_is_kept_when_that_market_is_selected() -> None:
    (f,), _ = run(
        finding(category="disclosure", policy_rule_ids=["UK-ASA-INFLUENCER-GUIDE"]),
        platform="instagram_reels",
        markets=["UK"],
    )
    assert f.policy_rule_ids == ["UK-ASA-INFLUENCER-GUIDE"]


def test_only_cited_findings_reach_the_risk_score() -> None:
    kept, _ = run(
        finding(severity="critical", policy_rule_ids=["YT-MADE-UP-1"]),
        finding(severity="low", confidence="high", evidence=[ev("frame", "F1")]),
    )
    assert [f.severity for f in kept] == ["low"]
    assert compute_risk(kept)[0] < 10


# --- evidence references and quotes ----------------------------------------------


def test_unknown_evidence_dropped_and_observed_downgraded() -> None:
    (f,), _ = run(finding(evidence=[ev("frame", "F99")]))
    assert f.evidence == []
    assert f.finding_type == "suspected_violation" and f.confidence == "medium"
    assert f.requires_human_review is True


def test_evidence_source_must_match_the_reference_type() -> None:
    (f,), _ = run(finding(evidence=[ev("ocr", "T1", quote="hello everyone"), ev("caption", "F1")]))
    assert f.evidence == []
    assert f.finding_type == "suspected_violation"
    assert sum("labelled" in n for n in f.validation_notes) == 2


def test_fabricated_quote_on_a_real_segment_with_an_outside_timestamp() -> None:
    """Regression: an invented quote pinned to T2 at a time outside T2 must not survive."""
    (f,), notes = run(
        finding(
            severity="high",
            confidence="high",
            evidence=[
                ev(
                    "transcript",
                    "T2",
                    detail="says it is guaranteed",
                    quote="100% guaranteed to cure acne forever",
                )
            ],
            start_seconds=20.0,
            end_seconds=24.0,
        )
    )
    (e,) = f.evidence
    assert e["ref_id"] == "T2" and e["quote"] is None and e["quote_verified"] is False
    assert "guaranteed" not in e["detail"]  # the invented wording is not shown anywhere
    assert f.finding_type == "suspected_violation"
    assert f.confidence == "low" and f.requires_human_review is True
    # The time is T2's, not the model's 20-24 s.
    assert (f.start_seconds, f.end_seconds) == (5.0, 9.0)
    assert any("not in T2" in n for n in f.validation_notes)
    assert any("Replaced the model's timestamp" in n for n in f.validation_notes)
    assert any("quote" in n for n in notes)


def test_quote_that_exists_in_another_segment_is_still_rejected() -> None:
    (f,), _ = run(finding(evidence=[ev("transcript", "T1", quote="use code GLOW20")]))
    assert f.evidence[0]["quote_verified"] is False
    assert f.finding_type == "suspected_violation"


def test_verified_quote_keeps_observed_evidence_and_uses_the_segment_time() -> None:
    (f,), _ = run(
        finding(
            evidence=[
                ev("transcript", "T2", detail="health claim", quote="Cured my acne... three days!")
            ],
            start_seconds=0.0,
            end_seconds=1.0,
        )
    )
    (e,) = f.evidence
    assert e["quote_verified"] is True and e["quote"] == "Cured my acne... three days!"
    assert e["detail"] == "health claim"
    assert f.finding_type == "observed_evidence" and f.confidence == "high"
    assert (f.start_seconds, f.end_seconds) == (5.0, 9.0)


def test_quote_may_cross_into_the_next_segment() -> None:
    (f,), _ = run(finding(evidence=[ev("transcript", "T2", quote="in three days use code GLOW20")]))
    assert f.evidence[0]["quote_verified"] is True
    assert (f.start_seconds, f.end_seconds) == (5.0, 12.0)


def test_quote_only_in_the_neighbour_does_not_count() -> None:
    (f,), _ = run(finding(evidence=[ev("transcript", "T2", quote="twenty percent")]))
    assert f.evidence[0]["quote_verified"] is False


def test_normalisation_is_conservative() -> None:
    assert normalise_for_quote("“Cured,” my   ACNE!") == "cured my acne"
    # A changed word is not forgiven.
    (f,), _ = run(finding(evidence=[ev("transcript", "T2", quote="this serum cleared my acne")]))
    assert f.evidence[0]["quote_verified"] is False
    # Nor is a partial word.
    (g,), _ = run(finding(evidence=[ev("transcript", "T2", quote="cure my acne")]))
    assert g.evidence[0]["quote_verified"] is False


def test_caption_and_ocr_quotes_are_checked() -> None:
    (f,), _ = run(
        finding(
            evidence=[
                ev("caption", "CAPTION", quote="use code glow20"),
                ev("ocr", "O1", quote="50% off"),
                ev("hashtags", "HASHTAGS", quote="#glowup"),
            ]
        )
    )
    assert [e["quote_verified"] for e in f.evidence] == [True, True, True]
    (g,), _ = run(finding(evidence=[ev("caption", "CAPTION", quote="#ad paid partnership")]))
    assert g.evidence[0]["quote_verified"] is False and g.finding_type == "suspected_violation"


def test_text_evidence_without_a_quote_is_context_not_proof() -> None:
    (f,), _ = run(finding(evidence=[ev("transcript", "T2", detail="mentions acne")]))
    assert f.evidence[0]["quote_verified"] is None
    assert f.finding_type == "suspected_violation" and f.confidence == "medium"
    assert (f.start_seconds, f.end_seconds) == (5.0, 9.0)


def test_frame_evidence_grounds_a_visual_finding() -> None:
    (f,), _ = run(finding(evidence=[ev("frame", "F2", detail="logo in corner")]))
    assert f.finding_type == "observed_evidence"
    assert (f.start_seconds, f.end_seconds) == (8.0, 8.0)


# --- timestamps -----------------------------------------------------------------


def test_model_timestamps_without_timed_evidence_are_ignored() -> None:
    (f,), _ = run(finding(start_seconds=-4, end_seconds=999, evidence=[ev("frame", "F1")]))
    assert (f.start_seconds, f.end_seconds) == (0.0, 0.0)
    (g,), _ = run(finding(start_seconds=3.0, end_seconds=4.0))
    assert g.start_seconds is None and g.end_seconds is None
    assert any("Ignored the model's timestamp" in n for n in g.validation_notes)


def test_timestamps_derived_from_evidence() -> None:
    (f,), _ = run(
        finding(
            evidence=[
                ev("transcript", "T1", quote="hello everyone"),
                ev("ocr", "O1", quote="50% OFF"),
            ]
        )
    )
    assert (f.start_seconds, f.end_seconds) == (2.0, 8.0)
    assert [e["timestamp"] for e in f.evidence] == [2.0, 8.0]


def test_timestamps_clamped_to_duration() -> None:
    (f,), _ = run(finding(evidence=[ev("transcript", "T3", quote="use code")]), duration=10.0)
    assert (f.start_seconds, f.end_seconds) == (9.0, 10.0)


# --- other behaviour --------------------------------------------------------------


def test_embedded_instruction_flag_produces_note() -> None:
    _, notes = run(injected=True)
    assert any("addressed to an AI reviewer" in n for n in notes)


def test_mock_findings_are_labelled() -> None:
    (f,), _ = run(finding(title="Something"), is_mock=True)
    assert f.title.startswith("[MOCK]")


THUMBNAIL_EXTRACTION: dict[str, Any] = {
    "transcript": {"segments": []},
    "frames": [{"id": "F1", "timestamp": 0.0, "reason": "thumbnail", "file": "F1.jpg"}],
    "ocr": [{"id": "O1", "frame_id": "F1", "timestamp": 0.0, "text": "MIRACLE CURE"}],
}


def test_thumbnail_only_review_has_no_fake_timestamps() -> None:
    f = finding(
        policy_rule_ids=["IG-RECOMMENDATIONS"],
        evidence=[ev("ocr", "O1", quote="miracle cure"), ev("frame", "F1", detail="cover")],
        start_seconds=0.0,
        end_seconds=3.0,
    )
    (v,), _ = run(f, platform="instagram_reels", extraction=THUMBNAIL_EXTRACTION, duration=None)
    assert v.start_seconds is None and v.end_seconds is None
    assert all(e["timestamp"] is None for e in v.evidence)
    assert v.evidence[0]["quote_verified"] is True


def test_thumbnail_ocr_has_no_timestamp_even_when_duration_is_known() -> None:
    f = finding(
        policy_rule_ids=["IG-RECOMMENDATIONS"], evidence=[ev("ocr", "O1", quote="MIRACLE CURE")]
    )
    (v,), _ = run(f, platform="instagram_reels", extraction=THUMBNAIL_EXTRACTION, duration=30.0)
    assert v.start_seconds is None and v.evidence[0]["timestamp"] is None


def test_end_without_start_is_dropped() -> None:
    (v,), _ = run(finding(start_seconds=None, end_seconds=4.0))
    assert v.start_seconds is None and v.end_seconds is None

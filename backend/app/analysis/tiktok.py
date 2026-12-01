"""Checks that only apply when the target platform is TikTok.

TikTok's Branded Content Policy bans some industries from branded content outright and
lets others appear only when the brand has TikTok's permission (TT-BC-PROHIBITED,
TT-BC-RESTRICTED). These checks run only on content that looks commercial (a declared
relationship, promotion wording or a disclosure), because the same words in ordinary
content are not branded content. They are wording matches: a person has to confirm
what is actually being promoted.

The Creator Rewards Program notes (TT-CRP) are informational: they explain why a video
will not earn programme rewards, not that it breaks a rule.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Protocol

from app.platforms import PLATFORMS
from app.schemas import FindingDraft

CRP_MIN_SECONDS = 60.0


class TextSpan(Protocol):
    source: str
    ref_id: str
    text: str
    start: float | None
    end: float | None


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


# (what the policy calls it, pattern). Order is the policy's order.
PROHIBITED: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("adult and sexual products", _rx(r"\b(?:sex\s+toys?|vibrators?|adult\s+toys?|onlyfans)\b")),
    (
        "cigarettes, tobacco, nicotine and vapes",
        _rx(
            r"\b(?:vapes?|vaping|e-?cig(?:arette)?s?|nicotine(?:\s+(?:pouch(?:es)?|patch(?:es)?|gum))?"
            r"|shisha|hookah|snus|cigars?|cigarettes?)\b"
        ),
    ),
    ("CBD and drug-related products", _rx(r"\b(?:cbd|delta[- ]?8|thc|kratom)\b")),
    (
        "pyramid schemes, MLM, payday loans and get-rich-quick offers",
        _rx(
            r"\b(?:payday\s+loans?|mlm|multi[- ]level\s+marketing|network\s+marketing"
            r"|get[- ]rich[- ]quick)\b"
        ),
    ),
    (
        "online pharmacies, telehealth and nutritionists",
        _rx(r"\b(?:online\s+pharmac(?:y|ies)|telehealth|telemedicine|nutritionists?)\b"),
    ),
    (
        "therapy and mental-health services",
        _rx(r"\b(?:online\s+therapy|therapy\s+app|counsell?ing\s+(?:app|service|sessions?))\b"),
    ),
    ("infant formula", _rx(r"\b(?:infant|baby)\s+formula\b")),
    ("teeth-whitening products", _rx(r"\b(?:teeth[- ]whiten\w*|whitening\s+strips?)\b")),
    ("hair-growth products", _rx(r"\b(?:hair[- ]?(?:re)?growth|minoxidil)\b")),
    (
        "cosmetic clinics, tattoo and laser hair-removal services",
        _rx(
            r"\b(?:laser\s+hair\s+removal|tattoo\s+(?:studio|parlou?r|shop)"
            r"|(?:cosmetic|aesthetic)\s+clinic)\b"
        ),
    ),
    (
        "legal, accounting and immigration services",
        _rx(
            r"\b(?:immigration\s+(?:lawyer|consultant|services?|agency)|law\s+firm"
            r"|accounting\s+services?)\b"
        ),
    ),
    (
        "weapons, knives, pepper spray and fireworks",
        _rx(
            r"\b(?:pepper\s+spray|tasers?|stun\s+guns?|bb\s+guns?|airsoft|paintball\s+guns?"
            r"|nunchucks?|fireworks?)\b"
        ),
    ),
    (
        "weight-loss products and services",
        _rx(
            r"\b(?:fat[- ]?burn(?:er|ers|ing)|appetite[- ]suppress\w*|detox\s+teas?"
            r"|slimming\s+(?:teas?|pills?|patch(?:es)?)"
            r"|weight[- ]loss\s+(?:pills?|teas?|supplements?|gumm(?:y|ies)|shakes?|programs?"
            r"|clinics?|injections?|lollipops?))\b"
        ),
    ),
)

RESTRICTED: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "alcohol",
        _rx(
            r"\b(?:beer|wine|whiske?y|vodka|gin|rum|tequila|liquor|cocktails?|alcohol(?:ic)?"
            r"|champagne|prosecco)\b"
        ),
    ),
    ("dating apps", _rx(r"\bdating\s+(?:apps?|sites?|services?)\b")),
    ("energy drinks", _rx(r"\benergy\s+drinks?\b")),
    (
        "financial services",
        _rx(
            r"\b(?:credit\s+cards?|personal\s+loans?|insurance|trading\s+app|investing\s+app"
            r"|stock\s+trading|crypto(?:currency)?\s+(?:exchange|app)|brokerage|mutual\s+funds?)\b"
        ),
    ),
    (
        "medicines",
        _rx(
            r"\b(?:painkillers?|over[- ]the[- ]counter|otc\s+medicines?"
            r"|prescription\s+(?:drugs?|medicines?))\b"
        ),
    ),
    ("vitamin supplements", _rx(r"\b(?:multi)?vitamins?\b|\bsupplements?\b")),
    ("condoms and lubricants", _rx(r"\b(?:condoms?|personal\s+lubricants?)\b")),
    (
        "cosmetic surgery",
        _rx(
            r"\b(?:cosmetic\s+surgery|plastic\s+surgery|botox|(?:lip|dermal)\s+fillers?"
            r"|rhinoplasty|liposuction|veneers)\b"
        ),
    ),
    (
        "gambling and real-money games",
        _rx(
            r"\b(?:casinos?|betting|sportsbook|poker|slot\s+machines?|online\s+slots"
            r"|lotter(?:y|ies)|jackpot|real[- ]money\s+games?"
            r"|fantasy\s+(?:sports|cricket|league))\b"
        ),
    ),
    ("underwear", _rx(r"\b(?:underwear|lingerie|bras?)\b")),
)


def _find(
    items: Sequence[TextSpan], table: Sequence[tuple[str, re.Pattern[str]]]
) -> list[tuple[str, TextSpan, str]]:
    """(industry, item, matched text), one hit per industry per item."""
    hits: list[tuple[str, TextSpan, str]] = []
    for item in items:
        for name, pattern in table:
            match = pattern.search(item.text)
            if match:
                hits.append((name, item, match.group(0)))
    return hits


def _evidence(hits: list[tuple[str, TextSpan, str]], limit: int = 6) -> list[dict[str, Any]]:
    return [
        {
            "source": item.source,
            "ref_id": item.ref_id,
            "detail": f'"{text}" ({name}) in: {item.text[:160]}',
            "timestamp": item.start,
        }
        for name, item, text in hits[:limit]
    ]


def _span(hits: list[tuple[str, TextSpan, str]]) -> tuple[float | None, float | None]:
    starts = [i.start for _, i, _ in hits if i.start is not None]
    ends = [i.end for _, i, _ in hits if i.end is not None]
    return (min(starts) if starts else None, max(ends) if ends else None)


def _names(hits: list[tuple[str, TextSpan, str]]) -> list[str]:
    return list(dict.fromkeys(name for name, _, _ in hits))


def _join(values: list[str]) -> str:
    return values[0] if len(values) == 1 else ", ".join(values[:-1]) + " and " + values[-1]


def branded_content_checks(items: Sequence[TextSpan], *, commercial: bool) -> list[FindingDraft]:
    """Industries TikTok bans or restricts in branded content."""
    if not commercial:
        return []
    texts = [i for i in items if i.source in {"caption", "transcript", "ocr", "hashtags"}]
    findings: list[FindingDraft] = []

    banned = _find(texts, PROHIBITED)
    if banned:
        start, end = _span(banned)
        names = _names(banned)
        findings.append(
            FindingDraft(
                source="deterministic",
                category="monetization",
                finding_type="suspected_violation",
                severity="high",
                confidence="medium",
                title=f"TikTok does not allow branded content for {_join(names)}",
                explanation=(
                    "This looks like commercial content, and it mentions "
                    f"{_join(names)}. TikTok's Branded Content Policy does not allow branded "
                    "content that promotes or reviews products or services in these industries, "
                    "even when it is disclosed, and may remove it or restrict it. "
                    "This is a wording match: confirm what the post actually promotes."
                ),
                suggested_action=(
                    "If the post is paid, gifted or affiliate content for this kind of product, "
                    "do not publish it on TikTok as branded content. If the mention is incidental "
                    "(for example a warning about vaping), make that clear and remove anything "
                    "that promotes the product."
                ),
                start_seconds=start,
                end_seconds=end,
                evidence=_evidence(banned),
                policy_rule_ids=["TT-BC-PROHIBITED", "TT-BC-POLICY"],
                requires_human_review=True,
            )
        )

    # "weight-loss supplements" is banned; do not also report "supplements" as restricted.
    banned_words = {(id(item), text.lower()) for _, item, text in banned}
    restricted = [
        h
        for h in _find(texts, RESTRICTED)
        if not any(k == id(h[1]) and h[2].lower() in w for k, w in banned_words)
    ]
    if restricted:
        start, end = _span(restricted)
        names = _names(restricted)
        findings.append(
            FindingDraft(
                source="deterministic",
                category="monetization",
                finding_type="suspected_violation",
                severity="low",
                confidence="medium",
                title=f"Branded content for {_join(names)} needs a TikTok-approved brand",
                explanation=(
                    f"This looks like commercial content, and it mentions {_join(names)}. "
                    "TikTok restricts branded content in these industries: you may promote them "
                    "only when invited by a brand that has TikTok's explicit permission and works "
                    "with you through TikTok One. The post is then shown only in the market where "
                    "it was posted and may be age-restricted; some markets do not allow it at all. "
                    "This is a wording match: confirm what the post actually promotes."
                ),
                suggested_action=(
                    "Confirm with the brand that it is approved by TikTok for this industry and "
                    "that the collaboration runs through TikTok One. Check that the market you "
                    "are posting in allows this category."
                ),
                start_seconds=start,
                end_seconds=end,
                evidence=_evidence(restricted),
                policy_rule_ids=["TT-BC-RESTRICTED"],
                requires_human_review=True,
            )
        )
    return findings


def rewards_notes(
    *, duration: float | None, commercial: bool, analysis_mode: str
) -> list[FindingDraft]:
    """Why a video would not earn Creator Rewards Program rewards (informational)."""
    reasons: list[str] = []
    full = analysis_mode in {"full_video", "cross_checked"}
    if full and duration is not None and duration < CRP_MIN_SECONDS:
        reasons.append(
            f"it is {duration:.0f} seconds long and the programme only rewards videos of "
            "at least one minute"
        )
    if commercial:
        reasons.append(
            "it appears to be promotional, and advertisements, paid promotions and sponsored "
            "content are not rewarded"
        )
    if not reasons:
        return []
    return [
        FindingDraft(
            source="deterministic",
            category="monetization",
            finding_type="observed_evidence",
            severity="info",
            confidence="medium",
            title="This video would not earn TikTok Creator Rewards",
            explanation=(
                "If you are in TikTok's Creator Rewards Program, this video would not earn "
                "programme rewards: " + "; ".join(reasons) + ". This does not affect whether "
                "the video can be posted."
            ),
            suggested_action=(
                "No change is needed to post it. To earn programme rewards, post original, "
                "unsponsored videos of at least one minute."
            ),
            policy_rule_ids=["TT-CRP"],
            requires_human_review=False,
        )
    ]


def platform_notes(platform: str, markets: Sequence[str]) -> list[str]:
    """Report notes for selected audience markets the platform does not reach."""
    unavailable = PLATFORMS[platform].unavailable_in
    notes = [unavailable[m] for m in markets if m in unavailable]
    if "IN" in unavailable and "IN" in markets:
        notes.append(
            "The India (ASCI / CCPA) guidance in this review applies only if the same video is "
            "also published elsewhere for an Indian audience."
        )
    return notes

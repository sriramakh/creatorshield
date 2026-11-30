"""Server-side validation of AI output.

Nothing the model returns is trusted blindly:

* Citations: policy rule IDs must exist in the KB *and* apply to the target platform and the
  review's audience markets. Anything else is removed. A finding left with no valid citation
  is discarded: it is not shown, scored or used for the readiness verdict. Discarded findings
  are kept as diagnostics (``diagnostics``) for debugging.
* Evidence references: every ref_id must name an item in this analysis, and the evidence
  source must match the kind of item (T = transcript, F = frame, O = ocr, CAPTION, HASHTAGS,
  METADATA). Mismatched or unknown references are dropped.
* Quotes: a quote is checked against the text of the item it references (transcript segment,
  OCR text, caption or hashtags) after conservative normalisation (Unicode NFKC, case folding,
  punctuation, symbols and spacing removed; no fuzzy matching). A transcript quote may run
  into an adjacent segment. A quote that is not found is removed and never shown; the
  reference stays only as unverified context.
* Observed evidence: a finding stays "observed_evidence" only if at least one evidence item is
  grounded (a verified quote, or a frame that exists). Otherwise it becomes
  "suspected_violation", its confidence is capped, and it needs human review; when a quote
  could not be found, confidence drops to low.
* Timestamps come from the referenced evidence, never from the model: model start/end values
  are ignored (and noted when they disagree), and times are clamped to the duration.
* Free text is length-limited.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from app import markets as market_registry
from app.policies.kb import PolicyKB
from app.schemas import AIAnalysisOutput, AIEvidence, FindingDraft

MAX_TITLE = 200
MAX_TEXT = 2000
MAX_QUOTE = 300
TEXT_SOURCES = {"transcript", "ocr", "caption", "hashtags"}
UNVERIFIED_DETAIL = "The quoted wording was not found in this item, so the quote was removed."


@dataclass
class EvidenceItem:
    kind: str  # transcript | frame | ocr | caption | hashtags | metadata
    start: float | None
    end: float | None
    text: str | None = None  # None: no text to check a quote against
    prev: str | None = None  # transcript neighbours, for quotes that cross a segment boundary
    next: str | None = None
    prev_span: tuple[float | None, float | None] = (None, None)
    next_span: tuple[float | None, float | None] = (None, None)


# Which evidence sources each kind of reference accepts.
ACCEPTED_SOURCES = {
    "transcript": {"transcript"},
    "frame": {"frame"},
    "ocr": {"ocr"},
    "caption": {"caption"},
    "hashtags": {"hashtags"},
    "metadata": {"metadata", "audio"},
}


def build_evidence_items(
    extraction: dict[str, Any], caption: str | None = None, hashtags: list[str] | None = None
) -> dict[str, EvidenceItem]:
    """Every referencable evidence ID, with its kind, time span and checkable text."""
    items: dict[str, EvidenceItem] = {
        "CAPTION": EvidenceItem("caption", None, None, caption),
        "HASHTAGS": EvidenceItem(
            "hashtags",
            None,
            None,
            " ".join(f"#{h}" for h in hashtags) if hashtags is not None else None,
        ),
        "METADATA": EvidenceItem("metadata", None, None),
    }
    segs = (extraction.get("transcript") or {}).get("segments", [])
    for i, s in enumerate(segs):
        prev = segs[i - 1] if i > 0 else None
        nxt = segs[i + 1] if i + 1 < len(segs) else None
        items[s["id"]] = EvidenceItem(
            "transcript",
            s["start"],
            s["end"],
            s.get("text") or "",
            prev=prev.get("text") if prev else None,
            next=nxt.get("text") if nxt else None,
            prev_span=(prev["start"], prev["end"]) if prev else (None, None),
            next_span=(nxt["start"], nxt["end"]) if nxt else (None, None),
        )
    thumbnails: set[str] = set()
    for f in extraction.get("frames") or []:
        # A thumbnail is not a moment in the video, so it carries no timestamp.
        if f.get("reason") == "thumbnail":
            thumbnails.add(f["id"])
            items[f["id"]] = EvidenceItem("frame", None, None)
        else:
            items[f["id"]] = EvidenceItem("frame", f["timestamp"], f["timestamp"])
    for o in extraction.get("ocr") or []:
        # Nor does text read from a thumbnail.
        ts = None if o.get("frame_id") in thumbnails else o.get("timestamp")
        items[o["id"]] = EvidenceItem("ocr", ts, ts, o.get("text") or "")
    return items


def build_evidence_index(
    extraction: dict[str, Any],
) -> dict[str, tuple[float | None, float | None]]:
    """Map every referencable evidence ID to its (start, end) time."""
    return {ref: (it.start, it.end) for ref, it in build_evidence_items(extraction).items()}


# --------------------------------------------------------------------------- quotes

_ELLIPSIS = re.compile(r"\.{3,}|…")


def normalise_for_quote(text: str) -> str:
    """Conservative comparison form: NFKC, case-folded, punctuation/symbols/format removed."""
    text = unicodedata.normalize("NFKC", text).casefold()
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat[0] in "PSZ" or ch.isspace():
            out.append(" ")
        elif cat[0] == "C":
            continue  # zero-width joiners, control characters
        else:
            out.append(ch)
    return " ".join("".join(out).split())


def _fragments(quote: str) -> list[str]:
    return [f for f in (normalise_for_quote(p) for p in _ELLIPSIS.split(quote)) if f]


def _find_in_order(fragments: list[str], haystack: str) -> tuple[int, int] | None:
    """Span (start, end) in ``haystack`` covering every fragment in order, on word boundaries."""
    padded = f" {haystack} "
    pos, first = 0, None
    for frag in fragments:
        i = padded.find(f" {frag} ", pos)
        if i < 0:
            return None
        first = i if first is None else first
        pos = i + len(frag) + 1
    if first is None:
        return None
    return first, pos


def verify_quote(
    quote: str, item: EvidenceItem
) -> tuple[bool, tuple[float | None, float | None]] | None:
    """(found, time span the quote covers), or None when there is nothing to check against."""
    if item.text is None:
        return None
    frags = _fragments(quote)
    if not frags:
        return None
    own = normalise_for_quote(item.text)
    if _find_in_order(frags, own):
        return True, (item.start, item.end)
    if item.kind == "transcript":
        # A quote may cross into the neighbouring segment, but it must include this one.
        for neighbour, span, before in (
            (item.prev, item.prev_span, True),
            (item.next, item.next_span, False),
        ):
            if not neighbour:
                continue
            other = normalise_for_quote(neighbour)
            joined = f"{other} {own}" if before else f"{own} {other}"
            hit = _find_in_order(frags, joined)
            if hit is None:
                continue
            boundary = len(other) + 1 if before else len(own) + 1
            # padded offsets: +1 for the leading space added in _find_in_order
            start, end = hit[0], hit[1] - 1
            if (before and end > boundary) or (not before and start < boundary):
                times = [t for t in (item.start, item.end, *span) if t is not None]
                return True, (min(times), max(times)) if times else (None, None)
    return False, (item.start, item.end)


# --------------------------------------------------------------------------- helpers


def _clamp(value: float | None, duration: float | None) -> float | None:
    if value is None or value != value:  # None or NaN
        return None
    if duration is None:
        # Unknown duration (e.g. thumbnail-only review): timestamps cannot be verified.
        return None
    return round(min(max(value, 0.0), duration), 2)


def _trim(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


_REF_NORMALISE = re.compile(r"\s+")
_CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}


def _cap(confidence: str, ceiling: str) -> str:
    return confidence if _CONFIDENCE_RANK[confidence] <= _CONFIDENCE_RANK[ceiling] else ceiling


def _check_evidence(
    ev: AIEvidence, items: dict[str, EvidenceItem], vnotes: list[str]
) -> tuple[dict[str, Any] | None, bool, bool, tuple[float | None, float | None]]:
    """(evidence dict or None if dropped, grounded, quote rejected, time span)."""
    ref = _REF_NORMALISE.sub("", ev.ref_id).upper()
    item = items.get(ref)
    if item is None:
        vnotes.append(f"Dropped evidence reference '{_trim(ev.ref_id, 20)}' (not found).")
        return None, False, False, (None, None)
    if ev.source not in ACCEPTED_SOURCES[item.kind]:
        vnotes.append(
            f"Dropped evidence {ref}: labelled '{ev.source}' but {ref} is a {item.kind} item."
        )
        return None, False, False, (None, None)

    out: dict[str, Any] = {
        "source": ev.source,
        "ref_id": ref,
        "detail": _trim(ev.detail, 400),
        "quote": None,
        "quote_verified": None,
        "timestamp": item.start,
    }
    span = (item.start, item.end)
    quote = (ev.quote or "").strip()
    grounded = item.kind == "frame"
    rejected = False
    if quote and item.kind in TEXT_SOURCES:
        checked = verify_quote(quote, item)
        if checked is None:
            vnotes.append(f"Quote for {ref} could not be checked; it was not shown.")
            out["quote_verified"] = False
        elif checked[0]:
            out["quote"] = _trim(quote, MAX_QUOTE)
            out["quote_verified"] = True
            span = checked[1]
            grounded = True
        else:
            rejected = True
            out["quote_verified"] = False
            out["detail"] = UNVERIFIED_DETAIL
            vnotes.append(f"Removed a quote attributed to {ref}: the wording is not in {ref}.")
    elif quote:
        # Frames and metadata have no text to check; keep the words as a description only.
        out["detail"] = _trim(f"{ev.detail} ({quote})" if ev.detail else quote, 400)
    return out, grounded, rejected, span


def validate_ai_output(
    output: AIAnalysisOutput,
    *,
    kb: PolicyKB,
    platform: str,
    extraction: dict[str, Any],
    duration: float | None,
    is_mock: bool = False,
    markets: list[str] | None = None,
    caption: str | None = None,
    hashtags: list[str] | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
) -> tuple[list[FindingDraft], list[str]]:
    """Return (validated findings, analysis-level notes).

    Findings without a valid citation are not returned; when ``diagnostics`` is given, a record
    of each is appended to it.
    """
    items = build_evidence_items(extraction, caption, hashtags)
    applicable_markets = market_registry.clean(markets)
    notes: list[str] = []
    findings: list[FindingDraft] = []
    discarded = 0

    for f in output.findings:
        vnotes: list[str] = []

        rule_ids: list[str] = []
        removed: list[str] = []
        for rid in f.policy_rule_ids:
            rid = rid.strip().upper()
            if kb.applies(rid, platform, applicable_markets):
                if rid not in rule_ids:
                    rule_ids.append(rid)
            elif kb.get(rid):
                removed.append(rid)
                vnotes.append(
                    f"Removed citation {rid}: it does not apply to this platform or market."
                )
            else:
                removed.append(_trim(rid, 40))
                vnotes.append(f"Removed unverified citation '{_trim(rid, 40)}' (not in KB).")

        evidence: list[dict[str, Any]] = []
        spans: list[tuple[float | None, float | None]] = []
        grounded = rejected_quote = False
        for ev in f.evidence:
            out, ok, rejected, span = _check_evidence(ev, items, vnotes)
            rejected_quote = rejected_quote or rejected
            if out is None:
                continue
            evidence.append(out)
            spans.append(span)
            grounded = grounded or ok

        if not rule_ids:
            discarded += 1
            if diagnostics is not None:
                diagnostics.append(
                    {
                        "reason": "no_valid_citation",
                        "title": _trim(f.title, MAX_TITLE),
                        "category": f.category,
                        "finding_type": f.finding_type,
                        "severity": f.severity,
                        "confidence": f.confidence,
                        "cited": list(f.policy_rule_ids),
                        "removed_citations": removed,
                        "evidence_refs": [e["ref_id"] for e in evidence],
                        "notes": vnotes,
                    }
                )
            continue

        finding_type: str = f.finding_type
        confidence: str = f.confidence
        if finding_type == "observed_evidence" and not grounded:
            finding_type = "suspected_violation"
            confidence = _cap(confidence, "medium")
            vnotes.append(
                "Downgraded to 'suspected': no evidence item could be checked against the content."
            )
        if rejected_quote:
            # A quote that is not in the content is a sign the finding may be invented.
            confidence = "low"

        # Times come from the evidence only; the model's values are ignored.
        starts = [s for s, _ in spans if s is not None]
        ends = [e for _, e in spans if e is not None]
        start_s = _clamp(min(starts), duration) if starts else None
        end_s = _clamp(max(ends), duration) if ends and start_s is not None else None
        if f.start_seconds is not None or f.end_seconds is not None:
            model = (f.start_seconds, f.end_seconds)
            agrees = start_s is not None and all(
                v is None or (start_s - 0.5 <= v <= (end_s if end_s is not None else start_s) + 0.5)
                for v in model
            )
            if not agrees:
                vnotes.append(
                    "Replaced the model's timestamp with the time of the cited evidence."
                    if start_s is not None
                    else "Ignored the model's timestamp: no cited evidence has a time."
                )

        # "Suspected" and licensing findings are judgements by definition, so a
        # person must confirm them regardless of what the model says.
        requires_review = (
            f.requires_human_review
            or confidence == "low"
            or rejected_quote
            or finding_type in ("suspected_violation", "licensing_uncertainty")
        )

        findings.append(
            FindingDraft(
                source="ai",
                category=f.category,
                finding_type=finding_type,  # type: ignore[arg-type]
                severity=f.severity,
                confidence=confidence,  # type: ignore[arg-type]
                title=_trim(
                    ("[MOCK] " if is_mock and not f.title.startswith("[MOCK]") else "") + f.title,
                    MAX_TITLE,
                ),
                explanation=_trim(f.explanation, MAX_TEXT),
                suggested_action=_trim(f.suggested_action, MAX_TEXT),
                start_seconds=start_s,
                end_seconds=end_s,
                evidence=evidence,
                policy_rule_ids=rule_ids,
                context_exception=_trim(f.context_exception, MAX_TEXT)
                if f.context_exception
                else None,
                requires_human_review=requires_review,
                validation_notes=vnotes,
            )
        )

    if output.embedded_instructions_detected:
        notes.append(
            "The uploaded content appears to contain text addressed to an AI reviewer. It was "
            "treated as data and did not change the review instructions."
        )
    removed_count = sum(1 for f in findings for n in f.validation_notes if n.startswith("Removed"))
    if removed_count:
        notes.append(
            f"{removed_count} unverified or inapplicable citation(s) or quote(s) were removed."
        )
    if discarded:
        notes.append(
            f"{discarded} AI suggestion(s) without a valid policy citation for this platform and "
            "these audience markets were not included."
        )
    return findings, notes

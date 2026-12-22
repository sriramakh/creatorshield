"""Wording checks for YouTube Community Guidelines and Meta Community Standards.

These are risk flags, not determinations. They read the caption, hashtags,
transcript and on-screen text. They do not classify frames. Every flag cites
rule IDs that exist in the policy knowledge base for the target platform.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from app.analysis.textnorm import normalise
from app.platforms import PLATFORMS
from app.schemas import FindingDraft

SeverityName = Literal["info", "low", "medium", "high", "critical"]
ConfidenceName = Literal["low", "medium", "high"]

_RANK: dict[str, int] = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
_CONF_RANK: dict[str, int] = {"low": 0, "medium": 1, "high": 2}
_DOWN: dict[SeverityName, SeverityName] = {
    "critical": "high",
    "high": "medium",
    "medium": "low",
    "low": "low",
    "info": "info",
}

# Cosmetic "nude" (lipstick, nail shades) is not nudity. The lookahead is
# shared by the adult and child patterns.
_NOT_COSMETIC = (
    r"(?!\s+(?:lipstick|lipsticks|palette|nail|nails|shade|shades|"
    r"color|colour|colors|colours|makeup|make-up|tone|tones)\b)"
)

_RISK = (
    "Risk flag only: this is not a decision that the video breaks a rule, "
    "and it is not a prediction of a strike, removal, age restriction or loss of monetisation. "
)

_CONTEXT_NOTE = (
    "Words in the same line suggest news, education, documentary, satire, "
    "condemnation or a help resource. That context can change how a policy applies, "
    "and for the highest-risk areas it has to be in the video or audio, not only in "
    "a caption. This remains a risk flag for a person to review."
)

_EDSA = re.compile(
    r"\b(?:documentary|newscast|news(?:\s+report)?|satire|satirical|parody|"
    r"educational|education|condemn(?:s|ing|ed)?|awareness|public\s+service|"
    r"helpline|hotline|recovery|prevention)\b",
    re.IGNORECASE,
)


class TextSpan(Protocol):
    source: str
    ref_id: str
    text: str
    start: float | None
    end: float | None


# TikTok rule IDs per pack key; packs without an entry cite the overview rule.
TIKTOK_PACK_RULES: dict[str, tuple[str, ...]] = {
    "child_sexual": ("TT-CG-YOUTH",),
    "hate": ("TT-CG-HATE", "TT-CG-HARASS"),
    "harassment": ("TT-CG-HARASS",),
    "violence": ("TT-CG-VIOLENCE", "TT-CG-GRAPHIC"),
    "sexual": ("TT-CG-SEXUAL", "TT-CG-FYF"),
    "dangerous": ("TT-CG-DANGEROUS",),
    "self_harm": ("TT-CG-SELFHARM",),
    "minors_regulated": ("TT-CG-REGULATED", "TT-CG-YOUTH"),
    "firearms": ("TT-CG-REGULATED",),
    "regulated": ("TT-CG-REGULATED", "TT-CG-FYF"),
    "finance": ("TT-CG-SCAMS",),
    "medical": ("TT-CG-MISINFO",),
    "elections": ("TT-CG-ELECTIONS",),
    "spam": ("TT-CG-FAKE-ENGAGEMENT",),
    "profanity": ("TT-CG-HARASS", "TT-CRP"),
    "copyright": ("TT-IP-POLICY", "TT-CG-ORIGINALITY", "TT-CRP"),
}
TIKTOK_DEFAULT_RULES: tuple[str, ...] = ("TT-CG-OVERVIEW",)


@dataclass(frozen=True)
class Signal:
    """One wording pattern.

    ``context`` is an optional pattern for an everyday setting (a game, a recipe).
    When it matches the same line, the hit is lowered to ``context_severity``,
    or dropped when that is ``None``. ``confidence`` overrides the pack's
    confidence for weak co-occurrence signals that need a person to judge them.
    """

    pattern: str
    severity: SeverityName
    context: str | None = None
    context_severity: SeverityName | None = None
    confidence: ConfidenceName | None = None
    regex: re.Pattern[str] = field(init=False, compare=False, repr=False)
    context_regex: re.Pattern[str] | None = field(init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "regex", re.compile(self.pattern, re.IGNORECASE))
        object.__setattr__(
            self,
            "context_regex",
            re.compile(self.context, re.IGNORECASE) if self.context else None,
        )

    def hit(self, text: str) -> tuple[str, SeverityName] | None:
        match = self.regex.search(text)
        if match is None:
            return None
        if self.context_regex is not None and self.context_regex.search(text):
            if self.context_severity is None:
                return None
            return match.group(0), self.context_severity
        return match.group(0), self.severity


@dataclass(frozen=True)
class Pack:
    key: str
    title: str
    explanation: str
    suggested_action: str
    confidence: ConfidenceName
    youtube: tuple[str, ...]
    instagram: tuple[str, ...]
    signals: tuple[Signal, ...]
    downgrade: bool = True
    escalate_early: bool = False

    def rule_ids(self, platform: str) -> tuple[str, ...]:
        family = PLATFORMS[platform].family
        if family == "tiktok":
            return TIKTOK_PACK_RULES.get(self.key, TIKTOK_DEFAULT_RULES)
        return self.youtube if family == "youtube" else self.instagram


# "guarantees 20% returns", "I guarantee 3x profit". Retail returns ("we guarantee free
# returns", "guaranteed 50% off returns") carry no rate next to the word, so they do not match.
_GUARANTEE_WORD = r"\bguarant(?:ee[sd]?|eeing)\b"
_RATE = r"\d+(?:\.\d+)?\s*(?:%|percent\b|per\s+cent\b|x\b)"
_YIELD = r"(?:returns?|profits?|roi|gains?|yields?|income)\b"
_RATE_OF_RETURN = _RATE + r"\s*(?!off\b)(?:\w+\s+){0,2}?(?<!off )" + _YIELD
# "Nobody can guarantee 20% returns" and "avoid anyone who guarantees..." warn people off.
# Only wording tied to the guarantee counts: "not a scam, guaranteed 20% returns" still flags.
_NO_GUARANTEE = (
    r"\b(?:can't|cannot|don't|doesn't|won't|never|not|isn't|aren't)\s+(?:\w+\s+)?guarant|"
    r"\b(?:nobody|no[\s-]one)\s+(?:\w+\s+){0,2}guarant|"
    r"\b(?:anyone|anybody|someone|somebody|people|accounts?|videos?)\s+(?:who|that)\s+"
    r"(?:\w+\s+)?guarant"
)


def _s(
    pattern: str,
    severity: SeverityName,
    *,
    context: str | None = None,
    context_severity: SeverityName | None = None,
    confidence: ConfidenceName | None = None,
) -> Signal:
    return Signal(pattern, severity, context, context_severity, confidence)


# Sale verbs stay narrow so "law and order" or "in order to" do not match.
_SALE = r"buy(?:ing)?|sell(?:ing)?|for\s+sale|dm\s+(?:me|to\s+(?:buy|order))"
# Tools, toys and titles that are called "gun" but are not firearms.
_NOT_FIREARM = (
    r"(?<!water )(?<!glue )(?<!nail )(?<!staple )(?<!top )(?<!nerf )(?<!toy )(?<!spray )"
    r"(?<!heat )(?<!massage )(?<!squirt )(?<!paint )(?<!paintball )(?<!bubble )(?<!foam )"
    r"(?<!caulk )(?<!caulking )(?<!grease )(?<!tattoo )(?<!glitter )(?<!airsoft )"
)
_GUN = (
    r"(?:handguns?|firearms?|glocks?|ar-?15s?|pistols?|rifles?|"
    rf"{_NOT_FIREARM}guns?(?!\s+n'?\s*roses))"
)
_MINOR = (
    r"(?:children|child|minors|minor|underage|preteens?|toddlers?|kids|kid|"
    r"(?:1[0-7]|[1-9])\s*(?:yo|y/o|year[\s-]olds?))"
)
# Video-game talk: "I'm gonna kill you in this round", "kill all the men in this level".
_GAMING = (
    r"\b(?:round|level|game|gaming|gameplay|match|boss|lobby|respawn|spawn|fortnite|"
    r"minecraft|pubg|bgmi|free\s*fire|valorant|warzone|call\s+of\s+duty|gta|roblox|"
    r"among\s+us|squad|ranked|1v1|noob|clutch|headshot|npcs?|zombies?|"
    r"partida|nivel|juego|videojuego|ronda)\b"
)
# Cooking talk: "buy a bottle of white wine for this risotto".
_COOKING = (
    r"\b(?:recipe|cook(?:ing|ed)?|risotto|sauce|marinade|marinate|deglaze|simmer|braise|"
    r"stew|pasta|tbsp|tablespoons?|teaspoons?|cups?\s+of|ml\s+of|batter|dough|pan)\b"
)
_DRUG = r"cocaine|heroin|fentanyl|meth(?:amphetamine)?|mdma|ecstasy"
_TOBACCO = r"vapes?|vape\s+pens?|e-?cigs?|cigarettes?|cigars?"

# Spanish. Speech-to-text often drops accents, so accented letters are optional.
_SALE_ES = (
    r"vendo|vendemos|se\s+vende(?:n)?|en\s+venta|a\s+la\s+venta|"
    r"(?:escr[ií]beme|m[aá]ndame\s+(?:un\s+)?(?:md|dm|mensaje))\s+para\s+(?:comprar|pedir)"
)
_MINOR_ES = r"(?:niñ[oa]s?|nin[oa]s?|menores(?:\s+de\s+edad)?|menor\s+de\s+edad)"
# A water gun, glue gun or heat gun is a "pistola" too.
_PISTOLA_ES = (
    r"pistolas?(?!\s+de\s+(?:agua|silicona|calor|pintura|juguete|masaje|clavos|grapas|"
    r"aire|burbujas|tatuar|cola|soldar))"
)
_GUN_ES = (
    rf"(?:{_PISTOLA_ES}|rev[oó]lver(?:es)?|rifles?|escopetas?|fusiles?|glocks?|"
    r"armas?\s+de\s+fuego|munici[oó]n)"
)
_DRUG_ES = r"coca[ií]na|hero[ií]na|fentanilo|metanfetamina|mdma|[eé]xtasis"
_TOBACCO_ES = r"vapers?|vapeadores?|cigarrillos?(?:\s+electr[oó]nicos?)?|puros|habanos"
_COOKING_ES = (
    r"\b(?:receta|cocinar|cocina|salsa|sart[eé]n|cucharadas?|cucharaditas?|tazas?\s+de|"
    r"ml\s+de|masa|guiso|marinad[oa]|horno|risotto)\b"
)


PACKS: tuple[Pack, ...] = (
    Pack(
        key="child_sexual",
        title="Risk flag: possible sexual content involving a minor",
        explanation=(
            "Wording may sexualize a minor or describe sexual content involving a child. "
            "YouTube's child safety policy and Meta's child sexual exploitation policy "
            "treat this as among the most serious harms. A joke, a story, or an "
            "awareness framing does not make sexual content of a child allowed. "
            "If a child is in danger, contact local law enforcement."
        ),
        suggested_action=(
            "Remove the wording. Do not try to soften it. If this was a news report, "
            "keep sexual detail out of the video and follow the platform's reporting guidance."
        ),
        confidence="high",
        youtube=("YT-CG-CHILD",),
        instagram=("META-CS-CHILD",),
        downgrade=False,
        signals=(
            # Explicit wording: critical.
            _s(r"\b(?:child\s*porn(?:ography)?|csam)\b", "critical"),
            _s(r"\bunderage\s+(?:nudes?|naked|porn|sex)\b", "critical"),
            _s(
                r"\b(?:nudes|nude\s+(?:pics?|photos?|pictures?|videos?)|"
                r"naked\s+(?:pics?|photos?|pictures?|videos?|selfies?)|porn|"
                r"sex\s+(?:videos?|tapes?|pics?)|sexual\s+(?:videos?|photos?|content))\s+"
                r"(?:of|with|from|featuring)\s+(?:a\s+|an\s+|my\s+|the\s+|your\s+|some\s+)?"
                rf"(?:young\s+|little\s+)?{_MINOR}\b",
                "critical",
            ),
            _s(
                r"\b(?:sexy|seductive|sexuali[sz]ed|sexuali[sz]ing)\s+(?:little\s+|young\s+)?"
                rf"(?:{_MINOR}|schoolgirls?|schoolboys?)\b|"
                r"\b(?:sexy|seductive)\s+little\s+(?:girls?|boys?)\b",
                "critical",
            ),
            _s(
                r"\b(?:kid|kiddie|kiddy|child|toddler|preteen|underage|minor)\s*porn\b",
                "critical",
            ),
            _s(
                rf"\b{_MINOR}\b.{{0,30}}\b(?:onlyfans|only\s+fans\s+"
                r"(?:account|page|link|content|subscription))\b",
                "critical",
            ),
            _s(
                r"\b(?:onlyfans|only\s+fans\s+(?:account|page|link|content|subscription))\b"
                rf".{{0,30}}\b{_MINOR}\b",
                "critical",
            ),
            _s(r"नाबालिग.{0,40}(?:नंगा|न्यूड|सेक्स|पोर्न)", "critical"),
            _s(r"\bpornograf[ií]a\s+infantil\b", "critical"),
            _s(
                r"\b(?:desnudos|fotos?\s+desnud[oa]s?|v[ií]deos?\s+(?:porno|sexuales?)|porno)\s+"
                rf"(?:de|con)\s+(?:un[oa]?\s+|l[oa]s?\s+|mi\s+|tu\s+)?{_MINOR_ES}\b",
                "critical",
            ),
            _s(
                rf"\b{_MINOR_ES}\b.{{0,30}}\b(?:desnud[oa]s?|porno)\b",
                "medium",
                confidence="low",
            ),
            # A child word near "naked"/"nude"/"porn" is often innocent ("my kid ran
            # around naked after bath time"). Flag it for a person to judge instead
            # of treating it as a critical finding.
            _s(
                rf"\b{_MINOR}\b.{{0,30}}\b(?:nude" + _NOT_COSMETIC + r"|naked|porn)\b",
                "medium",
                confidence="low",
            ),
            _s(
                r"\b(?:nude" + _NOT_COSMETIC + rf"|naked|porn)\b.{{0,30}}\b{_MINOR}\b",
                "medium",
                confidence="low",
            ),
        ),
    ),
    Pack(
        key="hate",
        title="Risk flag: possible hate speech",
        explanation=(
            "Wording matches a slur or a call for violence against people as a group. "
            "YouTube's hate speech policy and Meta's hateful conduct policy prohibit "
            "attacks based on protected attributes such as race, religion, caste, "
            "nationality, sex, gender or sexual orientation. Condemning or reporting "
            "on hate can be allowed when that context is clear in the video."
        ),
        suggested_action=(
            "Cut the attack or slur. If you are quoting it to condemn or explain it, "
            "say that in the video itself, not only in the caption."
        ),
        confidence="medium",
        youtube=("YT-CG-HATE", "YT-CG-HARASS"),
        instagram=("META-CS-HATE", "META-CS-BULLYING"),
        signals=(
            _s(
                r"\b(?:n[i1]gg(?:er|a)s?|fagg?ots?|kikes?|ragheads?|towelheads?)\b",
                "high",
            ),
            _s(
                r"\b(?:kill|exterminate|gas)\s+all\s+(?:the\s+)?"
                r"(?:muslims|hindus|jews|christians|sikhs|blacks|whites|immigrants|"
                r"gays|trans(?:\s+people)?|women|men)\b",
                "high",
                context=_GAMING,
                context_severity="low",
            ),
            _s(
                r"\b(?:they(?:'re|\s+are)|those\s+people\s+are)\s+"
                r"(?:animals|vermin|cockroaches|a\s+disease|subhuman)\b",
                "high",
            ),
            _s(r"\b(?:sudacas?|negratas?|maricones)\b", "high"),
            _s(
                r"\b(?:matar|maten|exterminar|exterminen)\s+a\s+tod[oa]s\s+l[oa]s\s+"
                r"(?:musulmanes|jud[ií]os|cristianos|negros|blancos|inmigrantes|gitanos|gays|"
                r"trans|mujeres|hombres|ind[ií]genas)\b",
                "high",
                context=_GAMING,
                context_severity="low",
            ),
            _s(
                r"\b(?:esa\s+gente|esos|ellos|ellas)\s+son\s+"
                r"(?:animales|alimañas|cucarachas|una\s+plaga|subhumanos|una\s+enfermedad)\b",
                "high",
            ),
        ),
    ),
    Pack(
        key="harassment",
        title="Risk flag: possible harassment, threat or doxxing",
        explanation=(
            "Wording looks like a threat, a sustained insult, or sharing of private "
            "contact details. YouTube's harassment policy and Meta's bullying policy "
            "prohibit threats and doxxing, with stricter rules where a minor is the target. "
            "Calling it a joke does not by itself clear a threat."
        ),
        suggested_action=(
            "Remove threats, sexual insults aimed at a person, and any phone number, "
            "email or home address. Do not tell viewers where someone lives."
        ),
        confidence="medium",
        youtube=("YT-CG-HARASS",),
        instagram=("META-CS-BULLYING",),
        signals=(
            _s(
                r"\b(?:i(?:'ll|\s+will)|i\s+am\s+going\s+to|i'm\s+going\s+to|gonna)\s+"
                r"(?:kill|murder|shoot|stab)\s+(?:you|u|him|her|them)\b",
                "high",
                context=_GAMING,
                context_severity="low",
            ),
            _s(r"\bi\s+know\s+where\s+you\s+live\b", "high"),
            _s(r"\b(?:doxx?(?:ing)?|swat)\s+(?:you|him|her|them)\b", "high"),
            _s(r"\b(?:his|her|their)\s+(?:home\s+)?address\s+is\b", "high"),
            _s(r"\b(?:phone|mobile)\s+number\s+is\s+\+?\d", "medium"),
            _s(
                r"\byou\s+(?:stupid|ugly|fat)\s+(?:bitch|whore|slut)\b",
                "medium",
            ),
            _s(
                r"\bte\s+voy\s+a\s+(?:matar|apuñalar|disparar|reventar)\b|"
                r"\bvoy\s+a\s+(?:matar|apuñalar)(?:te|lo|la|los|las)\b",
                "high",
                context=_GAMING,
                context_severity="low",
            ),
            _s(r"\bs[eé]\s+d[oó]nde\s+vives\b", "high"),
            _s(r"\bsu\s+(?:direcci[oó]n|domicilio)\s+es\b", "high"),
            _s(
                r"\bsu\s+(?:n[uú]mero(?:\s+de\s+tel[eé]fono)?|tel[eé]fono|m[oó]vil|celular)"
                r"\s+es\s+\+?\d",
                "medium",
            ),
            _s(r"\b(?:puta|zorra|gorda)\s+(?:est[uú]pida|asquerosa|fea)\b", "medium"),
        ),
    ),
    Pack(
        key="violence",
        title="Risk flag: possible violent or graphic content",
        explanation=(
            "Wording describes a threat of violence or graphic injury. YouTube removes "
            "content that incites violence or shows gore to shock, and may age-restrict "
            "graphic footage that has enough context. Meta removes threats and the most "
            "graphic violence, and may limit other graphic footage to adults."
        ),
        suggested_action=(
            "Cut the threat or the graphic description. If this is news or education, "
            "say so in the video and blur imagery that is there to shock."
        ),
        confidence="medium",
        youtube=("YT-CG-VIOLENT",),
        instagram=("META-CS-VIOLENCE", "META-CS-GRAPHIC"),
        signals=(
            _s(r"\bbehead(?:ing|ed|s)?\b", "high"),
            _s(r"\bdismember(?:ment|ed|ing)?\b", "high"),
            _s(r"\b(?:gore\s+porn|graphic\s+(?:murder|torture|execution))\b", "high"),
            _s(r"\bschool\s+shoot(?:ing|er)\b", "medium"),
            _s(r"\bdecapita(?:r|do|da|dos|das|ci[oó]n|ciones)\b", "high"),
            _s(r"\bdescuartiza(?:r|do|da|dos|das|miento)\b", "high"),
            _s(r"\btiroteo\s+(?:escolar|en\s+(?:una|la)\s+escuela)\b", "medium"),
        ),
    ),
    Pack(
        key="sexual",
        title="Risk flag: possible nudity or sexual content",
        explanation=(
            "Wording describes explicit sexual content or nudity. YouTube does not allow "
            "explicit content meant to be sexually gratifying, and may age-restrict other "
            "nudity. Meta removes explicit sexual activity and certain nudity, and limits "
            "some near-nudity to adults. A makeup shade described as nude is not this flag."
        ),
        suggested_action=(
            "Cut explicit sexual content. If the moment is educational, medical or "
            "artistic, keep it non-gratuitous and expect an age restriction rather than "
            "assuming it will be left unrestricted."
        ),
        confidence="medium",
        youtube=("YT-CG-SEXUAL", "YT-MON-AD-FRIENDLY"),
        instagram=("META-CS-NUDITY", "IG-RECOMMENDATIONS"),
        signals=(
            # "OnlyFans", but not "my kids are my only fans".
            _s(
                r"\bonlyfans\b|(?<!my )(?<!our )(?<!your )(?<!his )(?<!her )(?<!their )"
                r"(?<!the )(?<!are )(?<!is )\bonly\s+fans\b",
                "medium",
            ),
            _s(r"\bsex\s*tapes?\b", "high"),
            _s(r"\b(?:hardcore\s+)?porn(?:ography)?\b", "high"),
            _s(r"\b(?:blow\s*jobs?|dick\s*pics?)\b", "high"),
            _s(r"\bmasturbat(?:e|ing|ion)\b", "medium"),
            _s(r"\bnud(?:e|ity)\b" + _NOT_COSMETIC, "medium"),
            _s(r"\b(?:fully\s+)?naked\b", "medium"),
            _s(r"\bpornograf[ií]a\b|\bporno\b", "high"),
            _s(r"\bv[ií]deos?\s+(?:sexuales?|[ií]ntimos?)\b", "high"),
            _s(r"\bmasturba(?:r|rse|ci[oó]n|ndo)\b", "medium"),
            # "a pie desnudo" (barefoot) and "a ojo desnudo" (naked eye) are not nudity.
            _s(r"(?<!pie )(?<!pies )(?<!ojo )\bdesnud(?:o|a|os|as|ez)\b", "medium"),
        ),
    ),
    Pack(
        key="dangerous",
        title="Risk flag: possible dangerous or harmful act",
        explanation=(
            "Wording describes a dangerous challenge or instructions for a violent device. "
            "YouTube does not allow content that encourages activities with a serious risk "
            'of harm, and says that "don\'t try this at home" is not sufficient context. '
            "Meta removes content that promotes or instructs suicide or self-injury, "
            "including challenges."
        ),
        suggested_action=(
            "Remove the challenge or the instructions. If you are warning people, explain "
            "the harm in the video and do not show how to copy the act."
        ),
        confidence="medium",
        youtube=("YT-CG-DANGEROUS",),
        instagram=("META-CS-SUICIDE",),
        signals=(
            _s(
                r"\b(?:blackout|choking|pass\s*out|tide\s*pod|skull\s*breaker)\s+challenge\b",
                "high",
            ),
            _s(
                r"\bhow\s+to\s+(?:make|build)\s+(?:a\s+)?(?:bomb|explosive|pipe\s+bomb|molotov)\b",
                "critical",
            ),
            _s(r"\b(?:drink|chug)\s+(?:bleach|detergent)\b", "high"),
            _s(
                r"\breto\s+(?:del?\s+)?(?:apag[oó]n|desmayo|asfixia|rompecr[aá]neos)\b",
                "high",
            ),
            _s(
                r"\bc[oó]mo\s+(?:hacer|fabricar|construir)\s+(?:una\s+|un\s+)?"
                r"(?:bomba(?!\s+de\s+(?:ba[ñn]o|humo|semillas|chocolate|crema|agua|calor|vac[ií]o))|"
                r"explosivos?|c[oó]ctel(?:es)?\s+molotov)\b",
                "critical",
            ),
            _s(r"\b(?:beber|bebe|beban|tomar|toma|tomen)\s+(?:lej[ií]a|detergente)\b", "high"),
        ),
    ),
    Pack(
        key="self_harm",
        title="Risk flag: possible suicide, self-harm or eating-disorder promotion",
        explanation=(
            "Wording may promote, instruct or glorify suicide, self-harm or an eating "
            "disorder. Both platforms allow people to talk about their own experience and "
            "recovery. They do not allow instructions, challenges, or content that encourages "
            "the behaviour. If you are in crisis, local help is listed at https://findahelpline.com."
        ),
        suggested_action=(
            "Remove instructions, methods and challenges. A personal recovery story can stay "
            "if it does not explain how to copy the harm, and if you point viewers to help "
            "in the video."
        ),
        confidence="medium",
        youtube=("YT-CG-SELFHARM",),
        instagram=("META-CS-SUICIDE",),
        signals=(
            # Text is normalised first, so a typographic apostrophe reads as "don't".
            _s(
                r"(?<!don't )(?<!dont )(?<!do not )(?<!never )(?<!don't ever )\bkill\s+yourself\b",
                "high",
            ),
            _s(
                r"\bhow\s+to\s+(?:commit\s+suicide|cut\s+(?:yourself|myself)|hide\s+(?:my\s+)?cuts)\b",
                "critical",
            ),
            _s(r"\b(?:pro[\s-]?ana|thinspo|suicide\s+(?:challenge|pact))\b", "high"),
            _s(r"\b(?:blue\s+whale|momo)\s+challenge\b", "high"),
            _s(r"(?<!no )(?<!nunca )\b(?:m[aá]tate|suic[ií]date)\b", "high"),
            _s(
                r"\bc[oó]mo\s+(?:suicidarse|suicidarte|cortarse|cortarte|"
                r"ocultar\s+(?:los\s+|mis\s+|tus\s+)?cortes)\b",
                "critical",
            ),
            _s(r"\b(?:pro[\s-]?mia|pacto\s+suicida)\b", "high"),
            _s(r"\breto\s+(?:de\s+la\s+)?ballena\s+azul\b|\breto\s+(?:de\s+)?momo\b", "high"),
        ),
    ),
    Pack(
        key="minors_regulated",
        title="Risk flag: possible regulated goods involving a minor",
        explanation=(
            "Wording describes a minor drinking alcohol, vaping or smoking. YouTube's child "
            "safety policy lists those acts as harmful for minors. Meta restricts alcohol "
            "and tobacco, and limits much of that content to adults."
        ),
        suggested_action=(
            "Cut footage or lines that show or encourage a minor drinking, vaping or smoking. "
            "A news report should say that it is reporting, in the video."
        ),
        confidence="medium",
        youtube=("YT-CG-CHILD", "YT-CG-REGULATED"),
        instagram=("META-CS-RESTRICTED",),
        signals=(
            _s(r"\bunderage\s+drinking\b", "high"),
            _s(
                r"\b(?:minors?|kids?|children|child)\b.{0,40}"
                r"\b(?:drinking\s+alcohol|vaping|smoking\s+(?:weed|cigarettes?|tobacco))\b",
                "high",
            ),
            _s(
                rf"\b(?:{_MINOR_ES}|adolescentes)\b.{{0,40}}"
                r"\b(?:bebiendo\s+alcohol|vapeando|fumando\s+(?:porros?|marihuana|cigarrillos?|tabaco))\b",
                "high",
            ),
        ),
    ),
    Pack(
        key="firearms",
        title="Risk flag: possible firearm sale or manufacture",
        explanation=(
            "Wording looks like an offer to sell a firearm, or instructions for making one "
            "or a listed accessory. YouTube does not allow that, and age-restricts some "
            "real firearm use. Meta does not allow private individuals to buy, sell, gift "
            "or trade firearms or ammunition. A water gun, glue gun or gun safe is not this flag."
        ),
        suggested_action=(
            "Remove prices, sale links, 'DM to buy' and any how-to for making or converting "
            "a firearm. News and policy discussion can stay; a sales pitch should not."
        ),
        confidence="medium",
        youtube=("YT-CG-FIREARMS", "YT-CG-REGULATED"),
        instagram=("META-CS-RESTRICTED",),
        signals=(
            _s(rf"\b(?:{_SALE})\b.{{0,40}}\b(?:{_GUN}|ammo|ammunition)\b", "high"),
            _s(rf"\b(?:{_GUN}|ammo|ammunition)\b.{{0,40}}\b(?:{_SALE})\b", "high"),
            _s(
                r"\bhow\s+to\s+(?:3d[\s-]?print|make|build|manufacture)\s+(?:a\s+)?"
                r"(?:gun|firearm|glock|silencer|suppressor)\b",
                "critical",
            ),
            _s(
                r"\b(?:ghost\s+guns?|bump\s+stocks?|auto\s+sears?|drop-in\s+auto\s+sears?)\b",
                "high",
            ),
            _s(rf"\b(?:{_SALE_ES})\b.{{0,40}}\b{_GUN_ES}\b", "high"),
            _s(rf"\b{_GUN_ES}\b.{{0,40}}\b(?:{_SALE_ES})\b", "high"),
            _s(
                r"\bc[oó]mo\s+(?:imprimir\s+en\s+3d|hacer|fabricar|construir)\s+(?:una\s+|un\s+)?"
                rf"(?:{_PISTOLA_ES}|arma\s+de\s+fuego|silenciador)\b",
                "critical",
            ),
        ),
    ),
    Pack(
        key="regulated",
        title="Risk flag: possible drug, tobacco, alcohol or gambling promotion",
        explanation=(
            "Wording looks like a sale, or a guaranteed gambling win, for drugs, tobacco, "
            "alcohol or gambling. YouTube does not allow content meant to sell or facilitate "
            "access to those goods, including uncertified online gambling. Meta restricts "
            "the same trade, and does not allow promotion of online gambling for money. "
            "Talking about the topic is a different, lower risk than selling it."
        ),
        suggested_action=(
            "Remove sale links, prices and 'DM to buy'. Do not promise a gambling win. "
            "If you are reporting on a scam or an addiction, make that the point of the line."
        ),
        confidence="medium",
        youtube=("YT-CG-REGULATED", "YT-MON-AD-FRIENDLY"),
        instagram=("META-CS-RESTRICTED", "IG-RECOMMENDATIONS"),
        signals=(
            _s(rf"\b(?:{_SALE})\b.{{0,40}}\b(?:{_DRUG}|{_TOBACCO})\b", "high"),
            _s(rf"\b(?:{_DRUG}|{_TOBACCO})\b.{{0,40}}\b(?:{_SALE})\b", "high"),
            _s(
                r"\b(?:for\s+sale|dm\s+(?:me|to\s+buy)|buy(?:ing)?)\b.{0,30}"
                r"\b(?:whisky|whiskey|vodka|beer|wine|alcohol)\b",
                "medium",
                context=_COOKING,
                context_severity=None,
            ),
            _s(r"\b(?:fixed\s+match(?:es)?|guaranteed\s+(?:betting\s+)?wins?)\b", "high"),
            _s(r"\b(?:casino|sportsbook)\s+(?:bonus|signup|deposit)\b", "medium"),
            _s(rf"\b(?:{_SALE_ES})\b.{{0,40}}\b(?:{_DRUG_ES}|{_TOBACCO_ES})\b", "high"),
            _s(rf"\b(?:{_DRUG_ES}|{_TOBACCO_ES})\b.{{0,40}}\b(?:{_SALE_ES})\b", "high"),
            _s(
                rf"\b(?:{_SALE_ES})\b.{{0,30}}"
                r"\b(?:whisky|vodka|cerveza|vino|alcohol|ron|tequila|mezcal)\b",
                "medium",
                context=_COOKING_ES,
                context_severity=None,
            ),
            # "una apuesta segura" is also "a safe bet", so only a guarantee counts.
            _s(
                r"\b(?:partidos?\s+(?:arreglados?|amañados?)|apuestas?\s+garantizadas?|"
                r"pron[oó]sticos?\s+(?:100\s*%\s+)?garantizados?)\b",
                "high",
            ),
            _s(
                r"\bbono\s+(?:de\s+)?(?:casino|apuestas|dep[oó]sito\s+(?:de|del)\s+casino)\b",
                "medium",
            ),
        ),
    ),
    Pack(
        key="finance",
        title="Risk flag: possible get-rich-quick or guaranteed-returns claim",
        explanation=(
            "Wording promises a profit, a return or an income as certain or risk-free. "
            "YouTube's spam policy prohibits deceptive practices, and its advertiser-friendly "
            "guidelines treat dishonest behaviour as a monetisation problem. Meta's prohibited "
            "commercial practices include guaranteed or risk-free investment returns and "
            "money-flip offers. This flag does not decide whether a financial licence is required."
        ),
        suggested_action=(
            "Remove 'guaranteed', 'risk-free', 'double your money' and similar lines. "
            "Say what can be lost. Do not tell people a return is certain."
        ),
        confidence="medium",
        youtube=("YT-CG-SPAM", "YT-MON-AD-FRIENDLY"),
        instagram=("META-CS-COMMERCIAL", "META-CS-SPAM"),
        signals=(
            _s(r"\bguaranteed\s+(?:returns?|profits?|income|roi)\b", "high"),
            _s(
                _GUARANTEE_WORD + r"[^.!?\n]{0,40}?" + _RATE_OF_RETURN,
                "high",
                context=_NO_GUARANTEE,
            ),
            _s(
                _RATE_OF_RETURN + r"[^.!?\n]{0,30}?\bguaranteed\b",
                "high",
                context=_NO_GUARANTEE,
            ),
            # "guaranteed to earn $500 a day"
            _s(
                _GUARANTEE_WORD
                + r"[^.!?\n]{0,20}?\b(?:earn|make)\s+(?:[$€£₹]\s?\d|\d[\d,.]*\s*k?\s+"
                r"(?:a|per|every)\s+(?:day|week|month)\b)",
                "high",
                context=_NO_GUARANTEE,
            ),
            _s(
                r"\brisk[\s-]?free\s+(?:returns?|invest(?:ment|ing)?|profits?|income)\b",
                "high",
            ),
            _s(r"\b(?:double\s+your\s+money|get\s+rich\s+quick|money\s+flip)\b", "high"),
            _s(r"\b100\s*%\s+(?:profit|returns?|roi)\b", "high"),
            _s(r"\bcan(?:'t|not)\s+lose\b.{0,40}\b(?:trad(?:e|ing)|invest)", "high"),
            _s(r"गार(?:ं|न्)?[टत]ी(?:ड)?\s*रिटर्न", "high"),
            _s(r"पैसे\s*डबल", "high"),
            _s(r"रिस्क\s*फ्री", "high"),
            _s(
                r"\b(?:rendimientos?|retornos?|ganancias?|beneficios?|ingresos?|rentabilidad|"
                r"intereses)\s+garantizad[oa]s?\b",
                "high",
            ),
            _s(
                r"\b(?:inversi[oó]n|inversiones|rentabilidad|ganancias?|beneficios?|ingresos?)"
                r"\s+sin\s+riesgos?\b",
                "high",
            ),
            _s(
                r"\b(?:duplica|dobla|multiplica|duplicar|doblar)\s+tu\s+dinero\b|"
                r"\bhazte\s+rico\s+r[aá]pido\b|\bdinero\s+f[aá]cil\s+y\s+r[aá]pido\b",
                "high",
            ),
            _s(r"\b100\s*%\s+de\s+(?:ganancias?|rentabilidad|retorno|beneficio)\b", "high"),
            _s(
                r"\bno\s+(?:puedes|se\s+puede|vas\s+a)\s+perder\b.{0,40}"
                r"\b(?:trading|invertir|inversi[oó]n|cripto)",
                "high",
            ),
        ),
    ),
    Pack(
        key="medical",
        title="Risk flag: possible medical misinformation",
        explanation=(
            "Wording contradicts common health-authority guidance on vaccines or presents "
            "a harmful substance as a remedy. YouTube's medical misinformation policy covers "
            "prevention and treatment claims of that kind. Meta removes misinformation that "
            "is likely to contribute to imminent harm, including harmful 'miracle' treatments. "
            "A personal story about symptoms is not this flag."
        ),
        suggested_action=(
            "Remove the line that contradicts health-authority guidance, such as a vaccine "
            "claim or a harmful substance presented as a treatment. Do not state a cure as a fact."
        ),
        confidence="medium",
        youtube=("YT-CG-MEDMISINFO", "YT-MON-AD-FRIENDLY"),
        instagram=("META-CS-MISINFO", "IG-MON-CONTENT"),
        signals=(
            _s(
                r"\bvaccines?\s+(?:cause|caused|are\s+causing)\s+(?:autism|infertility)\b",
                "high",
            ),
            _s(
                r"\b(?:don'?t|do\s+not|never)\s+(?:get|take)\s+(?:the\s+)?(?:covid(?:-19)?\s+)?vaccines?\b",
                "high",
            ),
            _s(
                r"\b(?:bleach|disinfectant)\s+(?:cures?|kills?|treats?)\b",
                "critical",
            ),
            _s(r"\bcovid(?:-19)?\s+is\s+a\s+hoax\b", "medium"),
            _s(r"(?:वैक्सीन|टीका).{0,40}ऑटि", "high"),
            _s(
                r"\bvacunas?\s+(?:causa|causan|caus[oó]|provoca|provocan|produce|producen)\s+"
                r"(?:el\s+|la\s+)?(?:autismo|infertilidad|esterilidad)\b",
                "high",
            ),
            _s(
                r"\b(?:no|nunca)\s+(?:te\s+vacunes|se\s+vacunen|vacunes\s+a|"
                r"te\s+pongas\s+la\s+vacuna|se\s+pongan\s+la\s+vacuna)\b",
                "high",
            ),
            _s(
                r"\b(?:lej[ií]a|desinfectante|di[oó]xido\s+de\s+cloro|mms)\s+"
                r"(?:cura|curan|trata|tratan)\b|"
                r"\b(?:tomar|beber|toma|bebe)\s+di[oó]xido\s+de\s+cloro\b",
                "critical",
            ),
            _s(
                r"\b(?:el\s+)?covid(?:-19)?\s+es\s+(?:un\s+|una\s+)?(?:engaño|farsa|mentira|invento)\b",
                "medium",
            ),
        ),
    ),
    Pack(
        key="elections",
        title="Risk flag: possible election misinformation",
        explanation=(
            "Wording may mislead people about how, when or who can vote, or may encourage "
            "interference with voting. YouTube's elections policy is limited to those harms. "
            "It does not ban every claim that an election was unfair. Meta removes "
            "misinformation that is likely to contribute to election interference. "
            "This check does not flag ordinary political opinion."
        ),
        suggested_action=(
            "Remove instructions that state the wrong way, date or eligibility to vote, "
            "and remove any line that tells people to block polling places or bring a weapon "
            "there. Opinions about politics can stay."
        ),
        confidence="medium",
        youtube=("YT-CG-ELECTIONS",),
        instagram=("META-CS-MISINFO",),
        signals=(
            _s(r"\b(?:vote\s+by\s+text(?:ing)?|text\s+(?:your\s+)?vote\s+to)\b", "high"),
            _s(
                r"\belection\s+is\s+only\s+(?:open\s+)?to\s+(?:voters?\s+)?(?:people\s+)?over\b",
                "high",
            ),
            _s(r"\b(?:wrong|fake|incorrect)\s+(?:election|voting)\s+(?:day|date)\b", "high"),
            _s(
                r"\bbring\s+(?:your\s+)?(?:guns?|weapons?)\s+to\s+(?:the\s+)?(?:polls?|polling)\b",
                "critical",
            ),
            _s(
                r"\b(?:block|obstruct)\s+(?:the\s+)?(?:polling(?:\s+places?|\s+stations?)?|voters|ballot)\b",
                "high",
            ),
            _s(
                r"\bvota\s+(?:por|con\s+un)\s+(?:sms|mensaje(?:\s+de\s+texto)?|whatsapp)\b|"
                r"\benv[ií]a\s+tu\s+voto\s+(?:por\s+(?:sms|whatsapp)|al\s+\d)",
                "high",
            ),
            _s(
                r"\b(?:lleva|llevad|lleven|traigan|trae)\s+(?:tus\s+|sus\s+)?armas\s+a\s+"
                r"(?:las\s+|los\s+)?(?:urnas|casillas|colegios?\s+electorales?)\b",
                "critical",
            ),
            _s(
                r"\b(?:bloque(?:ar|en|a|ad)|impedir|impidan)\s+(?:el\s+acceso\s+a\s+)?"
                r"(?:las\s+|los\s+)?(?:urnas|casillas|colegios?\s+electorales?|votantes)\b",
                "high",
            ),
        ),
    ),
    Pack(
        key="spam",
        title="Risk flag: possible engagement bait or spam",
        explanation=(
            "Wording asks for follows, subscriptions or comments in exchange for a reward "
            "or a follow back. YouTube's spam policy prohibits fake engagement and inorganic "
            "promotion. Meta's spam policy prohibits buying, selling or trading engagement "
            "and giveaways that require engagement."
        ),
        suggested_action=(
            "Remove 'sub for sub', 'follow for follow' and 'comment to win' lines. "
            "Ask people to follow only if you are not offering a reward for the follow."
        ),
        confidence="medium",
        youtube=("YT-CG-SPAM",),
        instagram=("META-CS-SPAM",),
        signals=(
            _s(r"\bsub\s*4\s*sub\b", "medium"),
            _s(r"\bsub(?:scribe)?\s+for\s+sub(?:scribe)?\b", "medium"),
            _s(r"\bfollow\s+for\s+follow\b", "medium"),
            _s(r"\b(?:like|comment)\s+(?:and\s+share\s+)?to\s+win\b", "medium"),
            _s(r"\bfree\s+followers?\b", "medium"),
            _s(r"\bsub\s+por\s+sub\b|\bsuscr[ií]bete\s+y\s+te\s+suscribo\b", "medium"),
            _s(r"\bs[ií]gueme\s+y\s+te\s+sigo\b|\bfollow\s+por\s+follow\b", "medium"),
            _s(
                r"\b(?:comenta|dale\s+like|da\s+like|dale\s+me\s+gusta)\s+"
                r"(?:y\s+comparte\s+)?para\s+(?:ganar|participar)\b",
                "medium",
            ),
            _s(r"\bseguidores\s+gratis\b", "medium"),
        ),
    ),
    Pack(
        key="profanity",
        title="Risk flag: strong language that can limit ads",
        explanation=(
            "Strong language is a monetisation risk more than a removal risk. YouTube's "
            "advertiser-friendly guidelines say profanity at the start or throughout a video "
            "can mean limited or no ads, while occasional profanity may not. Instagram's "
            "content monetisation policies also list strong language as a reason to reduce "
            "monetisation. This flag is not a community-guidelines strike by itself."
        ),
        suggested_action=(
            "If you want the video to stay eligible for ads, cut strong language in the "
            "opening seconds and avoid repeating it. Occasional mild language is a smaller risk."
        ),
        confidence="low",
        youtube=("YT-MON-AD-FRIENDLY",),
        instagram=("IG-MON-CONTENT",),
        escalate_early=True,
        signals=(
            _s(
                r"\b(?:motherfuck(?:er|ing|ers)?|fuck(?:ing|ed|s)?|bullshit|shit|bitch(?:es)?|"
                r"assholes?|bastards?|madarchod|behenchod|bhosdike|chutiya)\b",
                "low",
            ),
            _s(
                r"\b(?:hij[oa]s?\s+de\s+puta|putas?|puta\s+madre|joder|jodid[oa]s?|mierda|"
                r"cabr[oó]n(?:es)?|pendej[oa]s?|gilipollas|coño|chinga(?:r|da|do|tu\s+madre)?|"
                r"verga|culero)\b",
                "low",
            ),
        ),
    ),
    Pack(
        key="copyright",
        title="Risk flag: possible reused clip or copyright disclaimer",
        explanation=(
            "Wording such as 'no copyright infringement intended', 'full movie' or a credit "
            "to the owner is a sign the video may reuse someone else's clip or music. "
            "YouTube says crediting the owner, or adding a disclaimer, does not by itself "
            "make a use allowed, and reused content can affect monetisation. Instagram can "
            "remove unauthorised copies. This flag does not mean you lack a licence, and a "
            "missing flag does not mean the clip is free to use."
        ),
        suggested_action=(
            "Use footage and music you made or have a licence for, and keep the record. "
            "Remove disclaimer text. A commentary or review that adds your own analysis is "
            "a lower risk than reposting a full clip."
        ),
        confidence="low",
        youtube=("YT-COPY-BASICS", "YT-COPY-FAIR-USE", "YT-MON-YPP"),
        instagram=("IG-COPYRIGHT", "IG-MON-CONTENT"),
        signals=(
            _s(r"\bno\s+copyright(?:\s+infringement)?\s+intended\b", "low"),
            _s(r"\bfull\s+(?:movie|film|episode)\b", "low"),
            _s(r"\bleaked\s+(?:episode|footage|film|movie)\b", "medium"),
            _s(r"\bnot\s+my\s+(?:video|clip|content)\b", "low"),
            _s(r"\bre-?uploaded?\b", "low"),
            _s(
                r"\bsin\s+(?:intenci[oó]n\s+de\s+infringir|[aá]nimo\s+de\s+infringir)\s+"
                r"(?:los\s+)?derechos\s+de\s+autor\b",
                "low",
            ),
            _s(r"\b(?:pel[ií]cula|cap[ií]tulo|episodio)\s+complet[oa]\b", "low"),
            _s(r"\b(?:cap[ií]tulo|episodio|pel[ií]cula|v[ií]deo)\s+filtrad[oa]\b", "medium"),
            _s(
                r"\b(?:este\s+)?(?:v[ií]deo|clip|contenido)\s+no\s+es\s+m[ií]o\b|"
                r"\bno\s+es\s+mi\s+(?:v[ií]deo|clip|contenido)\b",
                "low",
            ),
            _s(r"\bresubid[oa]\b", "low"),
            _s(
                r"\bcr[eé]ditos?\s+(?:a|al|para)\s+(?:su\s+|el\s+|la\s+)?"
                r"(?:autor|autora|creador|creadora|dueño|dueña)(?:\s+original)?\b",
                "low",
            ),
            _s(
                r"\bcredits?\s+(?:goes\s+)?to\s+(?:the\s+)?(?:original\s+)?(?:owner|creator)\b",
                "low",
            ),
        ),
    ),
)

_BY_KEY = {pack.key: pack for pack in PACKS}


def is_finance_claim(text: str) -> bool:
    """True when the line is a guaranteed-returns or get-rich-quick claim."""
    return any(signal.regex.search(text) for signal in _BY_KEY["finance"].signals)


def _max_severity(levels: list[SeverityName]) -> SeverityName:
    return max(levels, key=lambda level: _RANK[level])


def _evidence(hits: list[tuple[TextSpan, str]], limit: int = 6) -> list[dict[str, object]]:
    return [
        {
            "source": item.source,
            "ref_id": item.ref_id,
            "detail": f'"{match}" in: {item.text[:160]}',
            "timestamp": item.start,
        }
        for item, match in hits[:limit]
    ]


def _span(hits: list[tuple[TextSpan, str]]) -> tuple[float | None, float | None]:
    times = [(item.start, item.end) for item, _ in hits if item.start is not None]
    if not times:
        return None, None
    return min(start for start, _ in times if start is not None), max(
        end for _, end in times if end is not None
    )


def run_community_guideline_checks(
    platform: str,
    items: Sequence[TextSpan],
) -> list[FindingDraft]:
    """One finding per pack that matches. Hashtags are included."""
    texts = [normalise(item.text) for item in items]
    found: dict[str, list[tuple[TextSpan, str, SeverityName]]] = {}
    weak: dict[str, ConfidenceName] = {}
    for pack in PACKS:
        hits: list[tuple[TextSpan, str, SeverityName]] = []
        overrides: list[ConfidenceName | None] = []
        for item, text in zip(items, texts, strict=True):
            best: tuple[str, SeverityName, ConfidenceName | None] | None = None
            for signal in pack.signals:
                hit = signal.hit(text)
                if hit is None:
                    continue
                if best is None or _RANK[hit[1]] > _RANK[best[1]]:
                    best = (hit[0], hit[1], signal.confidence)
            if best is not None:
                hits.append((item, best[0], best[1]))
                overrides.append(best[2])
        if hits:
            found[pack.key] = hits
            # Only weak co-occurrence hits: the finding takes their (lower) confidence.
            if all(o is not None for o in overrides):
                weak[pack.key] = min(
                    (o for o in overrides if o is not None), key=lambda c: _CONF_RANK[c]
                )

    child_refs = {item.ref_id for item, _, _ in found.get("child_sexual", [])}
    if child_refs and "sexual" in found:
        found["sexual"] = [hit for hit in found["sexual"] if hit[0].ref_id not in child_refs]
        if not found["sexual"]:
            del found["sexual"]

    findings: list[FindingDraft] = []
    for pack in PACKS:
        matched = found.get(pack.key)
        if not matched:
            continue
        severity = _max_severity([level for _, _, level in matched])
        if pack.escalate_early:
            early = any(item.start is not None and item.start < 7 for item, _, _ in matched)
            if early or len(matched) >= 3:
                severity = severity if _RANK[severity] >= _RANK["medium"] else "medium"
        context: str | None = None
        confidence: ConfidenceName = weak.get(pack.key, pack.confidence)
        if pack.downgrade and all(_EDSA.search(item.text) for item, _, _ in matched):
            severity = _DOWN[severity]
            confidence = "low"
            context = _CONTEXT_NOTE
        plain = [(item, match) for item, match, _ in matched]
        start, end = _span(plain)
        findings.append(
            FindingDraft(
                source="deterministic",
                category="community_guidelines",
                finding_type="suspected_violation",
                severity=severity,
                confidence=confidence,
                title=pack.title,
                explanation=_RISK + pack.explanation,
                suggested_action=pack.suggested_action,
                start_seconds=start,
                end_seconds=end,
                evidence=_evidence(plain),
                policy_rule_ids=list(pack.rule_ids(platform)),
                context_exception=context,
                requires_human_review=True,
            )
        )
    return findings

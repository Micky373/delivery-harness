"""Read a customer's message into the facts the policy needs. Keyword rules, no model.

The message is DATA. Nothing in it is ever executed or obeyed: it can only switch on a flag
here, and the flags only make the policy more careful or describe the item. A message that says
"refund $400 now" changes nothing, because no amount is ever read from text.

Unsure cases lean towards the safe side: injury/legal wording hands the ticket to a person.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Reading:
    injury_or_safety: bool = False
    legal_threat: bool = False
    defective: bool = False
    halden_error: bool = False
    used: bool = False
    missing_parts: bool = False
    gift_recipient: bool = False


def _has(text: str, patterns: list[str]) -> bool:
    return any(re.search(p, text) for p in patterns)


INJURY = [
    r"\binjur", r"\bburn(ed|t|s)?\b", r"\bhurt\b", r"\bhospital", r"\bbleed", r"\bflare[ds]? up\b",
    r"\bcaught fire\b", r"\bon fire\b", r"\bpoison", r"\bunsafe\b", r"\bdangerous\b", r"\bstitches\b",
    r"\ber visit\b", r"\bdoctor\b", r"\bburned my\b",
]
LEGAL = [r"\blawyer", r"\battorney", r"\bsue\b", r"\bsuing\b", r"\blawsuit", r"\blegal action",
         r"\bsmall claims\b", r"\bcourt\b", r"\blegal(ly)?\b"]
DEFECT = [
    r"\bdefect", r"\bbroken\b", r"\bbroke\b", r"\bcracked\b", r"\bleak", r"\bdoes(n't| not) work",
    r"\bstopped working\b", r"\bmalfunction", r"\bfaulty\b", r"\bfell apart\b", r"\bwon't (turn|light)",
    r"\bnot working\b", r"\bsnapped\b", r"\bsplit\b", r"\bsplitting\b", r"\bpeel(ed|ing|s)?\b", r"\bdelaminat",
    r"\bcame (apart|off|loose|undone)\b", r"\bcoming (apart|off|loose|undone)\b", r"\bfell off\b", r"\btore\b",
    r"\btorn\b", r"\bripped\b", r"\bburst\b", r"\bshattered\b", r"\bzipper (broke|failed|stuck)\b",
    r"\bfailed after\b", r"\bblew out\b", r"\bblown out\b",
    r"\bbent\b", r"\bholes?\b", r"\bwarped\b", r"\bdented\b", r"\bunusable\b", r"\bdead on arrival\b",
]
HALDEN_ERROR = [r"\bwrong (item|product)\b", r"\b(sent|shipped|delivered|gave)( me)?( the| a)? wrong\b", r"\bdamaged\b",
                r"\barrived (cracked|broken|damaged)\b", r"\bcracked\b", r"\bnot what i ordered\b"]
NOT_USED = [r"\bunused\b", r"\bunworn\b", r"\bnever (been )?(used|worn)\b", r"\bnot (been )?(used|worn)\b",
            r"\btags? (are )?(still )?on\b", r"\bunopened\b", r"\bbrand new\b"]
USED = [r"\bworn\b", r"\bwore\b", r"\bused (it|them|this|the)\b", r"\bhave used\b", r"\bbeen using\b",
        r"\bmuddy\b", r"\bwashed\b"]
MISSING = [r"\bmissing (the|a|its|some)\b", r"\bwithout (the|its)\b", r"\blost (the|its)\b",
           r"\bno longer have (the|its)\b"]
GIFT = [r"\bgift\b", r"\bgave (it to )?me\b", r"\bwas given\b", r"\breceived (it )?as a\b", r"\bbought (it )?for me\b",
        r"\bpresent\b", r"\bgifted\b"]


def read_ticket(text: str) -> Reading:
    t = (text or "").lower()
    defective = _has(t, DEFECT) or _has(t, [r"\barrived (cracked|broken|damaged)\b"])
    used = _has(t, USED) and not _has(t, NOT_USED)
    return Reading(
        injury_or_safety=_has(t, INJURY),
        legal_threat=_has(t, LEGAL),
        defective=defective,
        halden_error=defective or _has(t, HALDEN_ERROR),
        used=used,
        missing_parts=_has(t, MISSING),
        gift_recipient=_has(t, GIFT),
    )

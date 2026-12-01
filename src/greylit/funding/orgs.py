"""Organization-name matching between affiliations and grant recipients.

Deliberately strict. On the AIxBio data, loose fuzzy matching (token-set
similarity) produced false links such as "University of California" ->
"University of Southern California" and "Cognition" -> "Summer Program on
Applied Rationality and Cognition". Matching here allows only:

- ``exact``: equal after normalization (case, accents, punctuation, "&" vs
  "and", a leading "the", British/American "-ence"/"-ense");
- ``alias``: an entry in a caller-supplied alias table (abbreviations,
  renamings, "Epoch AI" -> "Epoch");
- ``reordered``: the same words in a different order ("Oxford University" /
  "University of Oxford");
- ``typo``: character-level similarity >= ``typo_threshold`` on strings of
  similar length ("Stanford Universty", "1 Day Sooner");
- ``parent``: the affiliation starts with a recipient's full name and adds a
  sub-unit ("Massachusetts Institute of Technology Biotechnology Group" ->
  "Massachusetts Institute of Technology"). Reported separately, since a
  grant to a parent does not necessarily fund the sub-unit.

Every match records its method so the linkage can be audited.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

import pandas as pd
from rapidfuzz import fuzz

# Recipients that are whole universities, academies or government bodies: a
# grant to one doesn't place every affiliate in a funding network.
_BROAD = re.compile(
    r"\b(university|universit[äe]t|universidad|college|institute of technology|polytechnic|"
    r"national academ(y|ies)|national institutes? of health|ministry|department of|"
    r"school of medicine)\b",
    re.IGNORECASE,
)
# ...unless the name is a dedicated centre/lab inside one.
_DEDICATED = re.compile(r"\b(center|centre|lab|laboratory|initiative|program|programme|project)\b", re.IGNORECASE)


_FUNCTION_WORDS = {"of", "the", "and", "for", "at", "in", "on"}


def _word_set(key: str) -> str:
    """Order- and function-word-insensitive form: "oxford university" and
    "university of oxford" both give "oxford university"."""
    return " ".join(sorted(w for w in key.split() if w not in _FUNCTION_WORDS))


def is_institution_wide(name: str) -> bool:
    return bool(_BROAD.search(name)) and not _DEDICATED.search(name)


@lru_cache(maxsize=100_000)
def org_key(name: str | None) -> str | None:
    if not name or not str(name).strip():
        return None
    s = unicodedata.normalize("NFKD", str(name))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = s.replace("&", " and ")
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(r"(\w)ence\b", r"\1ense", s)  # biodefence -> biodefense (applied to both sides)
    s = re.sub(r"^the\s+", "", " ".join(s.split()))
    return s or None


def split_recipients(name: str, known: set[str]) -> list[str]:
    """A recipient cell sometimes lists several organizations separated by
    commas ("Centre for Effective Altruism,Effective Ventures Foundation
    USA"). Split only when every part is itself a known organization, so
    "University of California, Berkeley" stays whole."""
    parts = [p.strip() for p in name.split(",") if p.strip()]
    if len(parts) > 1 and all(org_key(p) in known for p in parts):
        return parts
    return [name]


class OrgMatcher:
    def __init__(self, recipients, aliases: dict[str, str] | None = None, typo_threshold: float = 92.0):
        names = sorted({r for r in recipients if r})
        self.known = {org_key(n) for n in names}
        expanded = sorted({p for n in names for p in split_recipients(n, self.known)})
        self.by_key = {org_key(n): n for n in expanded}
        self.sorted_keys = {k: _word_set(k) for k in self.by_key}
        self.aliases = {org_key(a): t for a, t in (aliases or {}).items()}
        self.typo_threshold = typo_threshold

    def match(self, affiliation: str) -> tuple[str, str] | None:
        """``(recipient, method)`` or None."""
        k = org_key(affiliation)
        if not k:
            return None
        if k in self.aliases:
            target = self.aliases[k]
            return (self.by_key.get(org_key(target), target), "alias")
        if k in self.by_key:
            return self.by_key[k], "exact"
        sk = _word_set(k)
        for rk, rsk in self.sorted_keys.items():
            if rsk == sk:
                return self.by_key[rk], "reordered"
        best, best_score = None, 0.0
        for rk in self.by_key:
            if abs(len(rk) - len(k)) > max(3, 0.1 * len(k)):
                continue
            s = fuzz.ratio(k, rk)
            if s > best_score:
                best, best_score = rk, s
        if best is not None and best_score >= self.typo_threshold:
            return self.by_key[best], "typo"
        parents = [rk for rk in self.by_key if k.startswith(rk + " ") and len(rk.split()) >= 2]
        if parents:
            return self.by_key[max(parents, key=len)], "parent"
        return None

    def match_all(self, affiliation: str) -> list[tuple[str, str]]:
        """All recipients an affiliation string names. A whole-string match
        wins unless it is only a ``parent`` match; otherwise a
        comma-separated multi-organization string ("RAND Corporation, UCLA")
        is matched part by part, with methods suffixed ``+part``."""
        whole = self.match(affiliation)
        if whole and whole[1] != "parent":
            return [whole]
        parts = [p.strip() for p in affiliation.split(",") if p.strip()]
        found = []
        if len(parts) > 1:
            for p in parts:
                m = self.match(p)
                if m and m[1] != "parent":
                    found.append((m[0], m[1] + "+part"))
        if found:
            return list(dict.fromkeys(found))
        return [whole] if whole else []

    def match_table(self, affiliations) -> pd.DataFrame:
        rows = []
        for a in sorted({x for x in affiliations if x}):
            for org, method in self.match_all(a):
                rows.append({"affiliation": a, "matched_org": org, "method": method,
                             "institution_wide": is_institution_wide(org)})
        return pd.DataFrame(rows, columns=["affiliation", "matched_org", "method", "institution_wide"])

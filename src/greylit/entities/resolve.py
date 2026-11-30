"""Entity resolution for author/organization name variants.

Hand-curated literature trackers typically end up with a `people` and `orgs`
roll-up sheet: one row per *resolved* entity, with a count of how often it
appears and which roles it appears in (author, acknowledged, editor /
affiliation, funder, host). This module generalizes that pattern: split raw
"Authors"/affiliation strings into individual name candidates, then cluster
near-duplicate spellings (middle initials, "et al.", punctuation variants)
into single entities using fuzzy string matching.

Fuzzy clustering is a starting point, not a finished entity-resolution
pipeline — always spot-check the output, especially for common names where a
high similarity score can merge two different people. Treat `aliases` on the
result as the audit trail: if a merge looks wrong, split it by adding an
explicit exception (see `resolve_entities(..., do_not_merge=...)`).
"""

from __future__ import annotations

import re
from collections import Counter

from rapidfuzz import fuzz

from greylit.models import Organization, Person

_DELIMS = re.compile(r"\s*(?:;|,\s+(?=[A-Z])|,\s*&\s*|\s+and\s+|\s*&\s*)\s*")
_ET_AL = re.compile(r"\bet al\.?\b", re.IGNORECASE)


def split_author_string(raw: str | None) -> list[str]:
    """Split a raw author/affiliation string into individual candidates.

    Author-list formatting varies a lot across sources (PubMed, Dimensions,
    and hand-entered trackers all do it differently), so this errs toward
    being permissive about delimiters rather than assuming one fixed format.
    """
    if not raw:
        return []
    cleaned = _ET_AL.sub("", raw).strip().strip(".")
    if not cleaned:
        return []
    parts = [p.strip() for p in _DELIMS.split(cleaned) if p.strip()]
    return parts


def resolve_entities(
    raw_names: list[str],
    *,
    threshold: float = 90.0,
    do_not_merge: set[frozenset[str]] | None = None,
) -> list[tuple[str, list[str], int]]:
    """Cluster a flat list of raw name strings into resolved entities.

    Returns a list of (canonical_name, aliases, count) tuples. The canonical
    name is the most frequently occurring raw spelling in each cluster.
    `do_not_merge` is a set of frozenset({name_a, name_b}) pairs that should
    never be merged even if they score above `threshold` — use this to
    correct a bad merge you've spotted (e.g. two different "J. Smith"s).
    """
    do_not_merge = do_not_merge or set()
    counts: dict[str, int] = {}
    for name in raw_names:
        counts[name] = counts.get(name, 0) + 1

    unresolved = sorted(counts.keys(), key=lambda n: -counts[n])
    clusters: list[list[str]] = []

    for name in unresolved:
        placed = False
        for cluster in clusters:
            representative = cluster[0]
            if frozenset({name, representative}) in do_not_merge:
                continue
            score = fuzz.token_sort_ratio(name, representative)
            if score >= threshold:
                cluster.append(name)
                placed = True
                break
        if not placed:
            clusters.append([name])

    results = []
    for cluster in clusters:
        cluster_sorted = sorted(cluster, key=lambda n: -counts[n])
        canonical = cluster_sorted[0]
        total = sum(counts[n] for n in cluster)
        results.append((canonical, cluster_sorted, total))
    return results


def build_people(
    author_strings: list[str],
    *,
    acknowledgement_strings: list[str] | None = None,
    editor_strings: list[str] | None = None,
    affiliations_by_name: dict[str, list[str]] | None = None,
    threshold: float = 90.0,
) -> list[Person]:
    """Build a resolved `people` roll-up from raw author/ack/editor strings
    across a corpus — the generalized equivalent of a tracker's `people`
    sheet (name, total, authorship/acks/editorship counts, affiliations)."""
    all_author_names = [n for raw in author_strings for n in split_author_string(raw)]
    ack_names = [n for raw in (acknowledgement_strings or []) for n in split_author_string(raw)]
    editor_names = [n for raw in (editor_strings or []) for n in split_author_string(raw)]

    combined = all_author_names + ack_names + editor_names
    clusters = resolve_entities(combined, threshold=threshold)

    # Counters (not sets) so a name that recurs across multiple publications —
    # the common case, and the whole point of counting — contributes once per
    # occurrence rather than once per distinct spelling.
    author_counts = Counter(all_author_names)
    ack_counts = Counter(ack_names)
    editor_counts = Counter(editor_names)
    affiliations_by_name = affiliations_by_name or {}

    people = []
    for canonical, aliases, total in clusters:
        authorship_count = sum(author_counts.get(a, 0) for a in aliases)
        ack_count = sum(ack_counts.get(a, 0) for a in aliases)
        editor_count = sum(editor_counts.get(a, 0) for a in aliases)
        affiliations: list[str] = []
        for alias in aliases:
            affiliations.extend(affiliations_by_name.get(alias, []))
        people.append(
            Person(
                name=canonical,
                total=total,
                authorship_count=authorship_count,
                acknowledgement_count=ack_count,
                editorship_count=editor_count,
                affiliations=sorted(set(affiliations)),
                aliases=[a for a in aliases if a != canonical],
            )
        )
    return sorted(people, key=lambda p: -p.total)


def build_organizations(org_strings: list[str], *, threshold: float = 90.0) -> list[Organization]:
    """Build a resolved `orgs` roll-up from raw affiliation/funder/host
    strings — the generalized equivalent of a tracker's `orgs` sheet."""
    names = [n for raw in org_strings for n in split_author_string(raw)]
    clusters = resolve_entities(names, threshold=threshold)
    orgs = [
        Organization(name=canonical, total=total, aliases=[a for a in aliases if a != canonical])
        for canonical, aliases, total in clusters
    ]
    return sorted(orgs, key=lambda o: -o.total)

"""Link preprints to their published versions.

A preprint and the journal article it became share a title but have
different DOIs, so the merge step keeps them as two documents (correct for
counting citations, which accrue to each separately). Trajectory and
timing analyses usually need to know they are the same work, so this
module finds the pairs without merging them.
"""

from __future__ import annotations

from collections import defaultdict

import pandas as pd

from .model import DocType, Document
from .normalize import normalize_title


def version_links(documents: list[Document], max_year_gap: int = 2) -> pd.DataFrame:
    """Pairs ``(preprint_id, published_id)`` of documents with the same
    normalized title, where one is a preprint and the other is not, and
    their years are at most ``max_year_gap`` apart (or a year is missing).
    A preprint with several non-preprint namesakes (rare: usually a
    correction or a reprint) is linked to each, flagged ``ambiguous``."""
    by_title: dict[str, list[Document]] = defaultdict(list)
    for d in documents:
        key = normalize_title(d.title)
        if key:
            by_title[key].append(d)

    rows = []
    for docs in by_title.values():
        if len(docs) < 2:
            continue
        pre = [d for d in docs if d.doc_type == DocType.PREPRINT]
        pub = [d for d in docs if d.doc_type != DocType.PREPRINT]
        for p in pre:
            matches = [
                q for q in pub
                if p.year is None or q.year is None or abs(p.year - q.year) <= max_year_gap
            ]
            for q in matches:
                rows.append({
                    "preprint_id": p.doc_id, "published_id": q.doc_id,
                    "preprint_doi": p.doi, "published_doi": q.doi,
                    "preprint_year": p.year, "published_year": q.year,
                    "ambiguous": len(matches) > 1, "title": q.title,
                })
    return pd.DataFrame(rows, columns=[
        "preprint_id", "published_id", "preprint_doi", "published_doi",
        "preprint_year", "published_year", "ambiguous", "title",
    ])

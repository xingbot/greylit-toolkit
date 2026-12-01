"""Resolve author name strings to durable person identities.

Pipeline:

1. **Authorships**: one row per (document, author position), from each
   document's merged author list and any per-author IDs its source gave
   (Scopus author IDs, Dimensions researcher IDs).
2. **OpenAlex enrichment** (optional, by DOI): each OpenAlex authorship is
   aligned to the document's author list by position, checked by surname;
   aligned rows gain an OpenAlex author ID, ORCID and institutions. When a
   document has no author list of its own, OpenAlex's list is used.
3. **Persons**: authorships sharing an ORCID are joined first; OpenAlex,
   Scopus and Dimensions IDs then attach further authorships, transitively
   (so two OpenAlex IDs for one ORCID collapse), but are never allowed to
   join two people holding different ORCIDs. On the AIxBio data those
   algorithmic IDs lumped distinct people with common names ("Xiang Wang",
   "Ying Wang") together; refused links are flagged ``ambiguous_link``.
   Authorships with no durable ID are grouped only with others of the
   *exact same normalized name*, as ``id_basis = "name"`` persons, and are
   never merged into an ID-backed person automatically. Same-name pairs
   between the two are listed as ``candidates`` for review instead: name
   strings are what a durable-ID approach exists to stop trusting.

A person holding two ORCIDs means some link chained two people together;
such persons are flagged ``id_conflict`` rather than silently trusted.

Person IDs are minted from the strongest identifier at first sight (ORCID >
OpenAlex > Scopus > Dimensions > name) and kept across rebuilds when the
previous persons table is supplied.
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

import pandas as pd

from greylit.corpus import Corpus

from .openalex import OpenAlexClient

ID_NAMESPACES = ["orcid", "openalex", "scopus", "dimensions"]  # strongest first


@dataclass
class IdentityResult:
    authorships: pd.DataFrame
    persons: pd.DataFrame
    candidates: pd.DataFrame
    summary: list[str]


# -- names -----------------------------------------------------------------------------

@lru_cache(maxsize=200_000)
def name_key(name: str | None) -> str | None:
    """Exact-match key for a name: accents folded, lowercase, punctuation
    dropped, and inverted "Last, First" turned into "first last". It does
    not equate "J. Smith" with "John Smith": that is a guess, not a match."""
    if not name or not str(name).strip():
        return None
    s = str(name).strip()
    if "," in s:
        last, first = s.split(",", 1)
        s = f"{first} {last}"
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"[^\w\s]", " ", s)
    return " ".join(s.split()) or None


@lru_cache(maxsize=200_000)
def surname(name: str | None) -> str:
    """Best-effort surname for alignment checks ("Gamma, Cy", "Cy Gamma",
    and "Gamma C." all give "gamma")."""
    if not name:
        return ""
    s = str(name).strip()
    if "," in s:
        return name_key(s.split(",")[0]) or ""
    toks = s.replace(".", " ").split()
    if not toks:
        return ""
    # "Smith JA": trailing initials. Not for ALL-CAPS names ("HEEJONG KIM"),
    # where every token is upper case.
    if len(toks) > 1 and toks[-1].isupper() and len(toks[-1]) <= 3 and not s.isupper():
        return name_key(toks[0]) or ""
    return name_key(toks[-1]) or ""


# -- authorships ---------------------------------------------------------------------

_AUTH_COLS = ["doc_id", "position", "raw_name", "name_key", "orcid", "openalex", "scopus", "dimensions",
              "institutions", "id_source"]


def build_authorships(corpus: Corpus, openalex: dict[str, dict | None] | None = None) -> pd.DataFrame:
    rows = []
    for d in corpus.documents:
        names = list(d.authors)
        ids = list(d.author_ids) if len(d.author_ids) == len(names) else [{} for _ in names]
        oa = (openalex or {}).get(d.doi) if d.doi else None
        oa_auth = (oa or {}).get("authorships") or []
        if not names and oa_auth:
            names = [a["raw_name"] or a["display_name"] or "" for a in oa_auth]
            ids = [{} for _ in names]
        aligned = _align(names, oa_auth)
        for i, nm in enumerate(names):
            rec = {"doc_id": d.doc_id, "position": i + 1, "raw_name": nm, "name_key": name_key(nm),
                   "orcid": None, "openalex": None, "scopus": None, "dimensions": None,
                   "institutions": None, "id_source": None}
            for ns in ("scopus", "dimensions", "orcid"):
                if ids[i].get(ns):
                    rec[ns] = ids[i][ns]
                    rec["id_source"] = "source"
            a = aligned.get(i)
            if a:
                rec["openalex"] = a["openalex_id"]
                rec["orcid"] = rec["orcid"] or a["orcid"]
                rec["institutions"] = "; ".join(a["institutions"]) or None
                if a["openalex_id"] or a["orcid"]:
                    rec["id_source"] = "openalex" if rec["id_source"] is None else "source+openalex"
            rows.append(rec)
    return pd.DataFrame(rows, columns=_AUTH_COLS)


@lru_cache(maxsize=200_000)
def _tokens(name: str | None) -> frozenset[str]:
    """Significant name tokens (2+ letters), any order: copes with
    "WANG ZENGCHAO, ..." vs "... Wang Zengchao" and "Last, First" vs
    "First Last"."""
    return frozenset(t for t in (name_key(name) or "").split() if len(t) > 1)


def _align(names: list[str], oa_auth: list[dict]) -> dict[int, dict]:
    """Map our author positions to OpenAlex authorships. Same-length lists
    align by position wherever the two names share a significant token;
    otherwise each of our names takes the first unused OpenAlex authorship
    whose name contains its surname."""
    if not oa_auth or not names:
        return {}
    out = {}
    if len(names) == len(oa_auth):
        for i, (n, a) in enumerate(zip(names, oa_auth)):
            if _tokens(n) & (_tokens(a["raw_name"]) | _tokens(a["display_name"])):
                out[i] = a
        if len(out) >= max(1, len(names) // 2):
            return out
        out = {}
    # Out-of-order fallback: index OpenAlex authorships by token, take the
    # first unused one containing our surname.
    by_token: dict[str, list[int]] = {}
    for j, a in enumerate(oa_auth):
        for t in _tokens(a["raw_name"]) | _tokens(a["display_name"]):
            by_token.setdefault(t, []).append(j)
    used = set()
    for i, n in enumerate(names):
        sn = surname(n)
        for j in by_token.get(sn, ()) if sn else ():
            if j not in used:
                out[i] = oa_auth[j]
                used.add(j)
                break
    return out


# -- persons ---------------------------------------------------------------------------

class _UnionFind:
    def __init__(self):
        self.parent: dict = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def resolve_persons(authorships: pd.DataFrame, existing_persons: pd.DataFrame | None = None
                    ) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Returns ``(authorships with person_id, persons, candidates)``."""
    a = authorships.copy().reset_index(drop=True)
    recs = a[["doc_id", "raw_name", "name_key", *ID_NAMESPACES]].to_dict("records")

    uf = _UnionFind()
    # Pass 1: ORCIDs (self-asserted, the strongest evidence). ORCIDs listed
    # together on one authorship ("A|B") are one person.
    for i, r in enumerate(recs):
        for v in _split_ids(r["orcid"]) if _present(r["orcid"]) else []:
            uf.union(("row", i), ("orcid", v))
    orcids_of: dict = {}  # cluster root -> set of ORCIDs in it
    for i, r in enumerate(recs):
        if _present(r["orcid"]):
            orcids_of.setdefault(uf.find(("row", i)), set()).update(_split_ids(r["orcid"]))
    # Pass 2: algorithmic author IDs (OpenAlex, Scopus, Dimensions) attach
    # authorships, but never join two clusters holding different ORCIDs:
    # those IDs sometimes lump distinct people (common names especially).
    ambiguous: set[int] = set()
    for ns in [n for n in ID_NAMESPACES if n != "orcid"]:
        by_value: dict[str, list[int]] = {}
        for i, r in enumerate(recs):
            if _present(r[ns]):
                for v in _split_ids(r[ns]):
                    by_value.setdefault(v, []).append(i)
        for rows_ in by_value.values():
            first = rows_[0]
            for j in rows_[1:]:
                ra, rb = uf.find(("row", first)), uf.find(("row", j))
                if ra == rb:
                    continue
                oa, ob = orcids_of.get(ra, set()), orcids_of.get(rb, set())
                if oa and ob and not (oa & ob):
                    ambiguous.update((first, j))
                    continue
                uf.union(("row", first), ("row", j))
                orcids_of[uf.find(("row", first))] = oa | ob
    for i, r in enumerate(recs):
        has_id = any(_present(r[ns]) for ns in ID_NAMESPACES)
        if not has_id:
            uf.union(("row", i), ("name", r["name_key"]) if r["name_key"] else ("anon", i))
    clusters: dict = {}
    for i in range(len(recs)):
        clusters.setdefault(uf.find(("row", i)), []).append(i)

    # Previously minted IDs, by any identifier they were built from.
    prior: dict[tuple[str, str], str] = {}
    if existing_persons is not None and len(existing_persons):
        for p in existing_persons.to_dict("records"):
            for ns in ID_NAMESPACES:
                for v in str(p.get(ns) or "").split("; "):
                    if v and v != "None":
                        prior.setdefault((ns, v), p["person_id"])
            if p.get("id_basis") == "name" and p.get("name_key"):
                prior.setdefault(("name", p["name_key"]), p["person_id"])

    persons = []
    person_of_row = [None] * len(recs)
    used: set[str] = set()
    for root, rows in clusters.items():
        ids = {ns: sorted({v for i in rows if _present(recs[i][ns]) for v in _split_ids(recs[i][ns])})
               for ns in ID_NAMESPACES}
        basis = next((ns for ns in ID_NAMESPACES if ids[ns]), "name")
        name_keys = Counter(recs[i]["name_key"] for i in rows if recs[i]["name_key"])
        names = Counter(recs[i]["raw_name"] for i in rows if recs[i]["raw_name"])
        keys = [(ns, v) for ns in ID_NAMESPACES for v in ids[ns]]
        if basis == "name":
            keys = [("name", name_keys.most_common(1)[0][0])] if name_keys else []
        # Reuse a prior ID unless another cluster already took it (a person
        # who has since been split keeps the old ID on one side only).
        pid = next((prior[k] for k in keys if k in prior and prior[k] not in used), None)
        if pid is None:
            seed = f"{keys[0][0]}={keys[0][1]}" if keys else f"anon={root}"
            pid = "per_" + hashlib.sha1(seed.encode()).hexdigest()[:12]
            n = 1
            while pid in used:
                n += 1
                pid = "per_" + hashlib.sha1(f"{seed}#{n}".encode()).hexdigest()[:12]
        used.add(pid)
        for i in rows:
            person_of_row[i] = pid
        persons.append({
            "person_id": pid,
            "display_name": names.most_common(1)[0][0] if names else None,
            "id_basis": basis,
            **{ns: "; ".join(ids[ns]) or None for ns in ID_NAMESPACES},
            "name_key": name_keys.most_common(1)[0][0] if name_keys else None,
            "name_variants": "; ".join(sorted(names)),
            "n_authorships": len(rows),
            "n_docs": len({recs[i]["doc_id"] for i in rows}),
            # ORCIDs that were never listed together on one authorship but
            # ended up in one person mean some link chained two people
            # together (e.g. an OpenAlex author record with the wrong ORCID).
            # ORCIDs a source lists together ("A|B", one person registered
            # twice) are not a conflict.
            "id_conflict": _orcid_groups(recs[i]["orcid"] for i in rows) > 1,
            # An algorithmic ID here also belongs to an authorship of a
            # different ORCID holder; the link was refused, so check this one.
            "ambiguous_link": any(i in ambiguous for i in rows),
        })
    a["person_id"] = person_of_row
    persons_df = pd.DataFrame(persons, columns=[
        "person_id", "display_name", "id_basis", *ID_NAMESPACES, "name_key", "name_variants",
        "n_authorships", "n_docs", "id_conflict", "ambiguous_link"])

    # Same exact name, one side ID-backed and the other name-only: review list.
    named = persons_df[persons_df.id_basis == "name"][["person_id", "name_key", "display_name", "n_docs"]]
    backed = persons_df[persons_df.id_basis != "name"][["person_id", "name_key", "display_name", "id_basis", "n_docs"]]
    cand = named.merge(backed, on="name_key", suffixes=("_name_only", "_id_backed"))
    return a, persons_df, cand.reset_index(drop=True)


def _split_ids(v) -> list[str]:
    """One cell may hold several IDs a source attributes to one person
    ("A|B"), each a link key."""
    return [x for x in str(v).split("|") if x]


def _orcid_groups(cells) -> int:
    """Number of ORCID groups, where ORCIDs listed together on an
    authorship belong to one group."""
    uf = _UnionFind()
    seen = set()
    for c in cells:
        if not _present(c):
            continue
        parts = _split_ids(c)
        seen.update(parts)
        for p in parts[1:]:
            uf.union(parts[0], p)
    return len({uf.find(x) for x in seen})


def _present(v) -> bool:
    return v is not None and not (isinstance(v, float) and math.isnan(v)) and str(v) != ""


def resolve_identities(corpus: Corpus, *, client: OpenAlexClient | None = None,
                       existing_persons: pd.DataFrame | None = None) -> IdentityResult:
    oa = None
    if client is not None:
        oa = client.works_by_doi(d.doi for d in corpus.documents if d.doi)
    auth = build_authorships(corpus, oa)
    auth, persons, cand = resolve_persons(auth, existing_persons)

    n = len(auth)
    durable = auth[ID_NAMESPACES].notna().any(axis=1)
    summary = [f"{n} authorships across {auth['doc_id'].nunique()} documents; "
               f"{int(durable.sum())} ({durable.mean():.0%}) carry a durable ID." if n else "No authorships."]
    if n:
        for ns in ID_NAMESPACES:
            summary.append(f"  {ns}: {int(auth[ns].notna().sum())} authorships")
        by_basis = persons["id_basis"].value_counts()
        summary.append(f"{len(persons)} persons: " + ", ".join(f"{k} {v}" for k, v in by_basis.items()))
        if oa is not None:
            n_doi = sum(1 for d in corpus.documents if d.doi)
            n_found = sum(1 for v in oa.values() if v)
            summary.append(f"OpenAlex: {n_found}/{n_doi} DOIs found.")
        n_conf = int(persons["id_conflict"].sum())
        if n_conf:
            summary.append(f"{n_conf} persons carry more than one ORCID (id_conflict): check before use.")
        if len(cand):
            summary.append(f"{len(cand)} same-name pairs (name-only vs ID-backed) listed for review.")
    return IdentityResult(authorships=auth, persons=persons, candidates=cand, summary=summary)

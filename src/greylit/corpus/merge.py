"""Merge source records into one document table with stable IDs and a
provenance trail.

**Matching**, strongest evidence first; the first key that hits decides:

1. exact identifiers: DOI, PMID, Dimensions ID, Scopus EID, OpenAlex ID,
   any ``external_ids`` entry (e.g. the tracker's row ID; reported as
   ``ext:<namespace>``), normalized URL;
2. normalized title + same year;
3. normalized title with year off by one, or with one side's year
   missing, but only if exactly one document qualifies (online-first vs.
   issue year is the usual cause);
4. fuzzy title (``rapidfuzz`` token-sort ratio >= ``fuzzy_threshold``)
   within year +/- 1, only between titles with identical numbers (part 1 vs
   part 2 of a series are different documents), and only if the best
   candidate is unambiguous.
   Candidates are blocked on the record's three rarest title words (an
   inverted index), so this stays fast at tens of thousands of documents:
   a title at >= 95% token similarity shares almost all its words.

A title match (2-4) is vetoed when both sides have DOIs and they differ
(other than by truncation): a preprint and its journal version, or an
article and its correction, share a title but are different documents.
Preprint/published pairs are linked instead; see
``greylit.corpus.versions``.

**Merging**: scalar fields keep the value from the highest-priority source
that has one (except ``date``: when sources agree on the year, the most
precise date wins) (``priority``, default tracker > scopus > dimensions > pubmed >
extraction log); an all-caps title never displaces a mixed-case one. Lists
(authors, affiliations, funders) are taken whole from the highest-priority
source that has a non-empty list, not unioned: two sources' name strings
("Smith J" / "John Smith") would otherwise double-count people. Flags are
OR-ed; ``external_ids``, ``sources`` and ``source_batch`` are unioned.

**Stable IDs**: a document's ``doc_id`` is minted once, from its strongest
key at first sight, and kept thereafter. Seed the builder with a previous
build's documents (``CorpusBuilder(existing=...)``) and re-ingested records
resolve to their existing IDs.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass, field

from rapidfuzz import fuzz, process

from .adapters import SourceRecord
from .model import DocType, Document, ProvenanceRecord
from .normalize import normalize_title, normalize_url

DEFAULT_PRIORITY = ["tracker", "scopus", "dimensions", "pubmed", "openalex", "extraction_log"]

_ID_FIELDS = ["doi", "pmid", "dimensions_id", "scopus_eid", "openalex_id"]
_SCALAR_FIELDS = ["year", "date", "doc_type", "raw_type", "venue", "doi", "pmid",
                  "dimensions_id", "scopus_eid", "openalex_id", "url", "abstract", "acknowledgments"]
_LIST_FIELDS = ["authors", "affiliations", "funders", "grant_ids", "references"]
_BLOCK_TOKENS = 3  # fuzzy candidates must share one of the record's 3 rarest title tokens


@dataclass
class Corpus:
    documents: list[Document] = field(default_factory=list)
    provenance: list[ProvenanceRecord] = field(default_factory=list)


@dataclass
class AddReport:
    source: str
    source_batch: str
    n_records: int = 0
    n_new: int = 0
    n_matched: int = 0
    by_method: dict[str, int] = field(default_factory=dict)


def _surname_key(name: str) -> str:
    """Rough surname for alignment checks: "Gamma, Cy" -> "gamma";
    "Cy Gamma" -> "gamma"; "Gamma C." -> "gamma"."""
    name = name.strip()
    if "," in name:
        return normalize_title(name.split(",")[0]) or ""
    parts = [p for p in (normalize_title(name) or "").split() if len(p) > 1]
    if not parts:
        return ""
    # "Surname Initials" (PubMed/Scopus abbreviated) vs "Given Surname"
    tail = name.split()[-1].replace(".", "")
    return parts[0] if (tail.isupper() and len(tail) <= 3) else parts[-1]


def _same_people(a: list[str], b: list[str]) -> bool:
    return len(a) == len(b) and all(_surname_key(x) == _surname_key(y) for x, y in zip(a, b))


def _numbers(norm_title: str) -> frozenset[str]:
    """Tokens containing digits. Titles that differ in these ("... global
    stage 1" / "... stage 2", "Report 2023" / "Report 2024") are different
    documents however similar the rest is."""
    return frozenset(t for t in norm_title.split() if any(c.isdigit() for c in t))


def _dois_conflict(a: str | None, b: str | None) -> bool:
    """Two DOIs name different documents, unless one is a truncation of the
    other (seen in hand-edited exports: "10.1126/science.adq197" for
    "10.1126/science.adq1977")."""
    if not a or not b or a == b:
        return False
    return not (a.startswith(b) or b.startswith(a))


def _prefer_title(new: str, current: str, new_source_ranks_higher: bool) -> bool:
    """Display-title rule: mixed case beats ALL CAPS regardless of source;
    otherwise the higher-priority source wins."""
    if _is_caps(new) != _is_caps(current):
        return _is_caps(current)
    return new_source_ranks_higher


def _is_caps(title: str) -> bool:
    letters = [c for c in title if c.isalpha()]
    return bool(letters) and sum(c.isupper() for c in letters) / len(letters) > 0.9


class CorpusBuilder:
    def __init__(
        self,
        existing: Corpus | None = None,
        priority: list[str] | None = None,
        fuzzy_threshold: float | None = 95.0,
    ):
        self.priority = list(priority or DEFAULT_PRIORITY)
        self.fuzzy_threshold = fuzzy_threshold
        self.docs: dict[str, Document] = {}
        self.provenance: list[ProvenanceRecord] = []
        # (field -> source that supplied the current value), per document
        self._field_src: dict[str, dict[str, str]] = defaultdict(dict)
        self._key_index: dict[str, str] = {}
        self._title_index: dict[str, set[str]] = defaultdict(set)
        # Blocking index for fuzzy matching: (year, token) -> doc_ids, plus each
        # indexed doc's normalized title. A record is only compared against
        # docs sharing one of its rarest tokens, so fuzzy matching stays
        # near-linear instead of comparing every new record with every title.
        self._token_index: dict[tuple[int | None, str], set[str]] = defaultdict(set)
        self._token_df: dict[str, int] = defaultdict(int)
        self._norm_title: dict[str, str] = {}
        if existing:
            for d in existing.documents:
                d = d.model_copy(deep=True)
                self.docs[d.doc_id] = d
                src = d.sources[0] if d.sources else "existing"
                for f in _SCALAR_FIELDS + _LIST_FIELDS + ["title"]:
                    self._field_src[d.doc_id][f] = src
                self._index(d)
            self.provenance = [p.model_copy() for p in existing.provenance]
        self._seeded_batches = {p.source_batch for p in self.provenance}

    # -- public ---------------------------------------------------------------

    def add(self, records: list[SourceRecord], source: str, source_batch: str) -> AddReport:
        report = AddReport(source=source, source_batch=source_batch)
        # Re-ingesting a batch a previous build already holds (a rebuild with
        # keep_ids_from) replaces that batch's provenance instead of
        # appending a second copy of it.
        if source_batch in self._seeded_batches:
            self.provenance = [p for p in self.provenance
                               if not (p.source == source and p.source_batch == source_batch)]
            self._seeded_batches.discard(source_batch)
        for rec in records:
            report.n_records += 1
            doc = rec.document
            doc_id, method, score = self._match(doc)
            if doc_id is None:
                doc_id = self._mint_id(doc)
                new = doc.model_copy(deep=True)
                new.doc_id = doc_id
                new.sources = [source]
                new.source_batch = [source_batch]
                self.docs[doc_id] = new
                for f in _SCALAR_FIELDS + _LIST_FIELDS + ["title"]:
                    self._field_src[doc_id][f] = source
                method = "new"
                report.n_new += 1
            else:
                self._merge_into(self.docs[doc_id], doc, source, source_batch)
                report.n_matched += 1
            self._index(self.docs[doc_id])
            report.by_method[method] = report.by_method.get(method, 0) + 1
            self.provenance.append(ProvenanceRecord(
                doc_id=doc_id, source=source, source_batch=source_batch,
                source_record_id=rec.record_id, match_method=method,
                match_score=score, title=doc.title,
            ))
        return report

    def result(self) -> Corpus:
        return Corpus(documents=list(self.docs.values()), provenance=list(self.provenance))

    # -- matching ---------------------------------------------------------------

    @staticmethod
    def _keys(doc: Document) -> list[tuple[str, str]]:
        keys = [(f, getattr(doc, f)) for f in _ID_FIELDS if getattr(doc, f)]
        keys += [(f"ext:{ns}", v) for ns, v in sorted(doc.external_ids.items()) if v]
        url = normalize_url(doc.url)
        if url:
            keys.append(("url", url))
        return [(name, f"{name}={str(v).lower()}") for name, v in keys]

    def _match(self, doc: Document) -> tuple[str | None, str | None, float | None]:
        for name, key in self._keys(doc):
            hit = self._key_index.get(key)
            if hit:
                return hit, name, None

        norm = normalize_title(doc.title)
        if not norm:
            return None, None, None

        def compatible(cid: str) -> bool:
            return not _dois_conflict(doc.doi, self.docs[cid].doi)

        candidates = [c for c in self._title_index.get(norm, ()) if compatible(c)]
        same_year = [c for c in candidates if self.docs[c].year == doc.year]
        if len(same_year) == 1:
            return same_year[0], "title_year", None
        near = [c for c in candidates
                if doc.year is None or self.docs[c].year is None or abs(self.docs[c].year - doc.year) <= 1]
        if len(near) == 1:
            return near[0], "title_near_year", None
        if len(near) > 1:
            return None, None, None  # ambiguous: don't guess

        if self.fuzzy_threshold is not None:
            years = [doc.year - 1, doc.year, doc.year + 1] if doc.year is not None else [None]
            rare = sorted(set(norm.split()), key=lambda t: (self._token_df.get(t, 0), t))[:_BLOCK_TOKENS]
            cand: set[str] = set()
            for y in years:
                for t in rare:
                    cand |= self._token_index.get((y, t), set())
            nums = _numbers(norm)
            pool = {c: self._norm_title[c] for c in cand
                    if compatible(c) and _numbers(self._norm_title[c]) == nums}
            if pool:
                hits = process.extract(norm, pool, scorer=fuzz.token_sort_ratio,
                                       score_cutoff=self.fuzzy_threshold, limit=2)
                if len(hits) == 1 or (len(hits) == 2 and hits[0][1] - hits[1][1] >= 3):
                    return hits[0][2], "fuzzy_title", float(hits[0][1])
        return None, None, None

    def _index(self, doc: Document) -> None:
        for _, key in self._keys(doc):
            self._key_index.setdefault(key, doc.doc_id)
        norm = normalize_title(doc.title)
        if norm:
            self._title_index[norm].add(doc.doc_id)
            if self._norm_title.get(doc.doc_id) != norm:
                self._norm_title[doc.doc_id] = norm
                for t in set(norm.split()):
                    if doc.doc_id not in self._token_index[(doc.year, t)]:
                        self._token_index[(doc.year, t)].add(doc.doc_id)
                        self._token_df[t] += 1

    def _mint_id(self, doc: Document) -> str:
        keys = self._keys(doc)
        basis = keys[0][1] if keys else f"title={normalize_title(doc.title)}|{doc.year}"
        h = hashlib.sha1(basis.encode("utf-8")).hexdigest()
        doc_id = "doc_" + h[:12]
        n = 1
        while doc_id in self.docs:  # vanishingly rare; keep IDs unique regardless
            n += 1
            doc_id = f"doc_{h[:12]}_{n}"
        return doc_id

    # -- merging ----------------------------------------------------------------

    def _rank(self, source: str) -> int:
        return self.priority.index(source) if source in self.priority else len(self.priority)

    def _merge_into(self, target: Document, rec: Document, source: str, batch: str) -> None:
        src = self._field_src[target.doc_id]

        def better(f: str) -> bool:
            return self._rank(source) < self._rank(src.get(f, ""))

        if rec.title and _prefer_title(rec.title, target.title, better("title")):
            old_norm = normalize_title(target.title)
            target.title = rec.title
            src["title"] = source
            # The old title stays in the title index (pointing here), so a
            # later record carrying the old spelling still finds this doc.
            if old_norm:
                self._title_index[old_norm].add(target.doc_id)

        for f in _SCALAR_FIELDS:
            val = getattr(rec, f)
            if val is None or (f == "doc_type" and val == DocType.UNKNOWN):
                continue
            cur = getattr(target, f)
            if f == "date" and cur is not None and cur[:4] == val[:4]:
                # Same year: the more precise date wins, whatever its source.
                if len(val) > len(cur):
                    target.date = val
                    src[f] = source
                continue
            if cur is None or (f == "doc_type" and cur == DocType.UNKNOWN) or better(f):
                setattr(target, f, val)
                src[f] = source

        for f in _LIST_FIELDS:
            val = getattr(rec, f)
            if val and (not getattr(target, f) or better(f)):
                setattr(target, f, list(val))
                src[f] = source
                if f == "authors":
                    target.author_ids = [dict(x) for x in rec.author_ids]
            elif f == "authors" and val and rec.author_ids and not target.author_ids \
                    and _same_people(target.authors, val):
                # Keep the higher-priority names but adopt this source's IDs
                # when its author list is the same people in the same order.
                target.author_ids = [dict(x) for x in rec.author_ids]

        for k, v in rec.flags.items():
            target.flags[k] = bool(target.flags.get(k, False) or v)
        for k, v in rec.external_ids.items():
            target.external_ids.setdefault(k, v)
        if source not in target.sources:
            target.sources.append(source)
        if batch not in target.source_batch:
            target.source_batch.append(batch)

"""Minimal OpenAlex client for author identities, with an on-disk cache.

Looks works up by DOI in batches of 50 (OpenAlex's OR-filter limit;
works whose author list the list endpoint truncates at 100 are refetched
individually, in full) and
keeps only what identity resolution needs: each authorship's position, raw
name, OpenAlex author ID, ORCID, and institutions. Every response
(including "not found") is cached per DOI, so rebuilding a corpus never
refetches what it already has; delete the cache directory to refresh.

No contact details are sent with requests. OpenAlex's "polite pool" asks
for an email in the query string; pass ``mailto=`` explicitly if you want
that, it is never filled in automatically.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Iterable
from pathlib import Path

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

API = "https://api.openalex.org/works"
BATCH = 50
# Bump when what is cached changes meaning (v2: full author lists for works
# the list endpoint truncates). Older cache entries are refetched.
CACHE_VERSION = 2
_SELECT = "id,doi,publication_year,authorships,is_authors_truncated"

# A fetch function takes a path under /works ("" for the list endpoint,
# "/doi:10.x/y" for one work) and query params, and returns parsed JSON;
# injectable so tests (and other transports) needn't hit the network.
Fetch = Callable[[str, dict], dict]


class _Retryable(Exception):
    pass


def _http_fetch(mailto: str | None = None, timeout: float = 30.0) -> Fetch:
    client = httpx.Client(timeout=timeout, headers={"User-Agent": "greylit-toolkit"})

    @retry(retry=retry_if_exception_type(_Retryable), stop=stop_after_attempt(5),
           wait=wait_exponential(multiplier=1, max=30), reraise=True)
    def fetch(path: str, params: dict) -> dict:
        if mailto:
            params = {**params, "mailto": mailto}
        try:
            r = client.get(API + path, params=params)
        except httpx.TransportError as exc:
            raise _Retryable(str(exc)) from exc
        if r.status_code in (429, 500, 502, 503, 504):
            raise _Retryable(f"HTTP {r.status_code}")
        r.raise_for_status()
        return r.json()

    return fetch


def _slim(work: dict) -> dict:
    """Keep only the identity-relevant parts of a work record."""
    out = []
    for i, a in enumerate(work.get("authorships") or []):
        author = a.get("author") or {}
        out.append({
            "position": i,
            "raw_name": a.get("raw_author_name") or author.get("display_name"),
            "display_name": author.get("display_name"),
            "openalex_id": _short(author.get("id")),
            "orcid": _short(author.get("orcid")),
            "institutions": [x.get("display_name") for x in (a.get("institutions") or []) if x.get("display_name")],
        })
    return {"openalex_work_id": _short(work.get("id")), "year": work.get("publication_year"),
            "authorships": out}


def _short(url: str | None) -> str | None:
    return url.rsplit("/", 1)[-1] if url else None


class OpenAlexClient:
    def __init__(self, cache_dir: str | Path | None = None, fetch: Fetch | None = None,
                 mailto: str | None = None, min_interval: float = 0.12):
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.fetch = fetch or _http_fetch(mailto)
        self.min_interval = min_interval  # stay under OpenAlex's 10 requests/s
        self._last = 0.0
        self.n_requests = 0

    def _cache_path(self, doi: str) -> Path | None:
        if not self.cache_dir:
            return None
        return self.cache_dir / (hashlib.sha1(doi.encode()).hexdigest() + ".json")

    def _get(self, path: str, params: dict) -> dict:
        wait = self.min_interval - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        data = self.fetch(path, params)
        self._last = time.monotonic()
        self.n_requests += 1
        return data

    def works_by_doi(self, dois: Iterable[str]) -> dict[str, dict | None]:
        """{doi: slim work, or None if OpenAlex has no record}. DOIs are
        expected normalized (lowercase, no resolver prefix)."""
        dois = sorted({d for d in dois if d})
        out: dict[str, dict | None] = {}
        todo = []
        for d in dois:
            cp = self._cache_path(d)
            cached = json.loads(cp.read_text(encoding="utf-8")) if cp and cp.exists() else None
            if cached and cached.get("v") == CACHE_VERSION:
                out[d] = cached["work"]
            else:
                todo.append(d)
        for i in range(0, len(todo), BATCH):
            chunk = todo[i:i + BATCH]
            data = self._get("", {"filter": "doi:" + "|".join(chunk), "per-page": BATCH, "select": _SELECT})
            found = {}
            for w in data.get("results") or []:
                doi = (w.get("doi") or "").lower().replace("https://doi.org/", "")
                if not doi:
                    continue
                if w.get("is_authors_truncated"):
                    # The list endpoint caps authorships at 100; the
                    # single-work endpoint returns them all.
                    w = self._get(f"/doi:{doi}", {"select": _SELECT})
                found[doi] = _slim(w)
            for d in chunk:
                out[d] = found.get(d)
                cp = self._cache_path(d)
                if cp:
                    cp.write_text(json.dumps({"v": CACHE_VERSION, "doi": d, "work": out[d]}), encoding="utf-8")
        return out

"""Dimensions Analytics API client.

Follows the documented two-step flow (docs.dimensions.ai/dsl/api.html):

1. POST ``<base>/api/auth`` with ``{"key": <API key>}`` returns a token,
   valid for about two hours;
2. POST a DSL query as the plain-text body to ``<base>/api/dsl/v2`` with
   ``Authorization: JWT <token>``.

The API allows 30 requests per minute per IP address. This client spaces
requests to stay under that, re-authenticates before the token's two hours
are up and on any 401, and retries 429 / 5xx responses with backoff.

**The API key** is read from, in order: the ``key`` argument, the
``DIMENSIONS_KEY`` environment variable, or a dimcli-style
``~/.dimensions/dsl.ini`` (``[instance.live]`` with ``key`` and ``url``).
Never put it in a config file in a repository.

**Paging.** ``query_all`` pages with ``limit``/``skip``. Dimensions drops
records with very many authors from paged results and names them in a
warning; those IDs are fetched one at a time and added back, so consortium
papers are not silently lost.

**Caching.** With ``cache_dir`` set, every page is stored under a hash of its
query, so an interrupted pull resumes without re-spending the rate limit.
"""

from __future__ import annotations

import configparser
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx

DEFAULT_BASE = "https://app.dimensions.ai"
TOKEN_TTL = 100 * 60  # documented ~2 h; refresh well before
MIN_INTERVAL = 60 / 30 + 0.1  # 30 requests/minute/IP, with margin
_PUB_ID = re.compile(r"pub\.\d+")

# Transport: (method, url, headers, body: str | dict) -> (status, json-or-None)
Transport = Callable[[str, str, dict, object], tuple[int, dict | None]]


MIN_PAGE = 50
NETWORK_ERROR = 599  # pseudo-status for transport failures (no HTTP response)
NETWORK_RETRIES = 12  # with backoff capped at 60 s: rides out ~10 minutes offline


class DimensionsError(RuntimeError):
    def __init__(self, msg: str = "", status: int | None = None):
        super().__init__(msg)
        self.status = status


def find_key(key: str | None = None) -> tuple[str, str]:
    """``(key, base_url)`` from the argument, ``DIMENSIONS_KEY`` (and
    optional ``DIMENSIONS_URL``), or ``~/.dimensions/dsl.ini``."""
    if key:
        return key, os.environ.get("DIMENSIONS_URL", DEFAULT_BASE)
    if os.environ.get("DIMENSIONS_KEY"):
        return os.environ["DIMENSIONS_KEY"], os.environ.get("DIMENSIONS_URL", DEFAULT_BASE)
    ini = Path.home() / ".dimensions" / "dsl.ini"
    if ini.exists():
        cp = configparser.ConfigParser()
        cp.read(ini)
        for section in ("instance.live", *cp.sections()):
            if cp.has_section(section) and cp.has_option(section, "key"):
                return cp.get(section, "key"), cp.get(section, "url", fallback=DEFAULT_BASE)
    raise DimensionsError(
        "No Dimensions API key found. Set DIMENSIONS_KEY, or create ~/.dimensions/dsl.ini with\n"
        "  [instance.live]\n  url=https://app.dimensions.ai\n  key=YOUR_KEY"
    )


def _http_transport(timeout: float = 120.0) -> Transport:
    client = httpx.Client(timeout=timeout, headers={"User-Agent": "greylit-toolkit"})

    def send(method, url, headers, body):
        try:
            if isinstance(body, dict):
                r = client.request(method, url, headers=headers, json=body)
            else:
                r = client.request(method, url, headers=headers, content=str(body).encode("utf-8"))
        except httpx.TransportError as exc:  # dropped connection, DNS failure, read timeout
            return NETWORK_ERROR, {"network_error": f"{type(exc).__name__}: {exc}"}
        try:
            data = r.json()
        except ValueError:
            data = None
        return r.status_code, data

    return send


class DimensionsClient:
    def __init__(self, key: str | None = None, base_url: str | None = None, *,
                 transport: Transport | None = None, cache_dir: str | Path | None = None,
                 min_interval: float = MIN_INTERVAL, max_retries: int = 5, sleep=time.sleep,
                 clock=time.monotonic):
        self._key, found_base = find_key(key)
        self.base = (base_url or found_base).rstrip("/")
        self.transport = transport or _http_transport()
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.min_interval = min_interval
        self.max_retries = max_retries
        self._sleep, self._clock = sleep, clock
        self._token: str | None = None
        self._token_at = 0.0
        self._last = -1e9
        self.n_requests = 0

    def __repr__(self) -> str:  # never show the key
        return f"DimensionsClient(base={self.base!r}, requests={self.n_requests})"

    # -- low level -------------------------------------------------------------------

    def _pace(self) -> None:
        wait = self.min_interval - (self._clock() - self._last)
        if wait > 0:
            self._sleep(wait)
        self._last = self._clock()
        self.n_requests += 1

    def _login(self) -> None:
        for failures in range(NETWORK_RETRIES + 1):
            self._pace()
            status, data = self.transport("POST", f"{self.base}/api/auth", {"Content-Type": "application/json"},
                                          {"key": self._key})
            if status != NETWORK_ERROR:
                break
            if failures < NETWORK_RETRIES:
                self._sleep(min(2.0 * 2 ** failures, 60))
        if status != 200 or not data or "token" not in data:
            raise DimensionsError(f"Dimensions authentication failed (HTTP {status}).", status=status)
        self._token, self._token_at = data["token"], self._clock()

    def query(self, dsl: str, *, timeout_retries: int | None = None) -> dict:
        """Run one DSL query (cached if ``cache_dir`` is set).
        ``timeout_retries`` caps retries of HTTP 408 (server-side timeout)
        for queries the caller can split or replace instead."""
        cp = self._cache_path(dsl)
        if cp and cp.exists():
            return json.loads(cp.read_text(encoding="utf-8"))
        delay = 2.0
        network_failures = 0
        attempt = -1
        while attempt < self.max_retries:
            attempt += 1
            if self._token is None or self._clock() - self._token_at > TOKEN_TTL:
                self._login()
            self._pace()
            status, data = self.transport("POST", f"{self.base}/api/dsl/v2",
                                          {"Authorization": f"JWT {self._token}"}, dsl)
            if status == 200 and data is not None:
                if data.get("errors"):
                    raise DimensionsError(f"DSL error: {json.dumps(data['errors'])[:500]}\nQuery: {dsl}")
                if cp:
                    cp.write_text(json.dumps(data), encoding="utf-8")
                return data
            if status == 401:
                self._token = None  # expired early: log in again
                continue
            if status == NETWORK_ERROR:
                network_failures += 1
                if network_failures <= NETWORK_RETRIES:
                    self._sleep(min(2.0 * 2 ** (network_failures - 1), 60))
                    attempt -= 1  # network outages have their own budget
                    continue
                raise DimensionsError(f"Network unavailable after {NETWORK_RETRIES} retries "
                                      f"({data.get('network_error')}). Re-run to resume from the cache.\n"
                                      f"Query: {dsl}", status=status)
            if status == 408 and timeout_retries is not None and attempt >= timeout_retries:
                pass
            elif status in (408, 429, 500, 502, 503, 504) and attempt < self.max_retries:
                self._sleep(delay)
                delay = min(delay * 2, 60)
                continue
            detail = json.dumps(data)[:300] if data else ""
            raise DimensionsError(f"Dimensions query failed (HTTP {status}) {detail}\nQuery: {dsl}", status=status)
        raise DimensionsError(f"Dimensions query failed after {self.max_retries} retries.\nQuery: {dsl}")

    def _cache_path(self, dsl: str) -> Path | None:
        if not self.cache_dir:
            return None
        return self.cache_dir / (hashlib.sha1(f"{self.base}|{dsl}".encode()).hexdigest() + ".json")

    # -- paging ------------------------------------------------------------------------

    def query_all(self, search: str, source: str = "publications", fields: str = "basics",
                  page_size: int = 1000, max_records: int | None = None) -> Iterator[dict]:
        """Every record of ``search <source> ... return <source>[<fields>]``,
        paged. ``search`` is the part between ``search <source>`` and
        ``return`` (e.g. ``'where doi in ["10.1/x"]'``). Records dropped for
        hyper-authorship are fetched individually and yielded too."""
        skip, seen = 0, 0
        dropped: list[str] = []
        total = None
        while True:
            dsl = f"search {source} {search} return {source}[{fields}] limit {page_size} skip {skip}"
            try:
                data = self.query(dsl, timeout_retries=1 if page_size > MIN_PAGE else None)
            except DimensionsError as exc:
                # Pages of consortium papers (thousands of authors each) can
                # time out server-side: retry the same offset with smaller pages.
                if getattr(exc, "status", None) != 408 or page_size <= MIN_PAGE:
                    raise
                page_size = max(MIN_PAGE, page_size // 4)
                continue
            records = data.get(source) or []
            total = (data.get("_stats") or {}).get("total_count", total)
            dropped += _dropped_ids(data)
            for r in records:
                yield r
                seen += 1
                if max_records and seen >= max_records:
                    return
            skip += page_size
            if not records or (total is not None and skip >= total):
                break
        for pid in dict.fromkeys(dropped):
            one = self.query(f'search {source} where id = "{pid}" return {source}[{fields}]')
            for r in one.get(source) or []:
                yield r


def _dropped_ids(data: dict) -> list[str]:
    """Publication IDs named in any warning in the payload."""
    ids = []
    for k, v in data.items():
        if "warning" in k.lower():
            ids += _PUB_ID.findall(json.dumps(v))
    return ids

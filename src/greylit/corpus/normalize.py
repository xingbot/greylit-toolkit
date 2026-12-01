"""Normalization rules shared by every adapter: identifiers, titles, dates,
name lists, and document types.

These are deliberately conservative. Each function either produces a value
it is confident about or returns ``None``; none of them guesses.
"""

from __future__ import annotations

import math
import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit

from .model import DocType

_DOI_CORE = re.compile(r"(10\.\d{4,9}/[^\s\"<>]+)", re.IGNORECASE)
_ARXIV_URL = re.compile(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})(?:v\d+)?", re.IGNORECASE)
_TRAILING_PUNCT = ".,;:)]}'\""


def is_missing(value) -> bool:
    """True for None, NaN, and blank / placeholder strings."""
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    s = str(value).strip()
    return s == "" or s.lower() in {"nan", "none", "null", "n/a", "na", "-", "x.x", "#name?"}


def clean_str(value) -> str | None:
    if is_missing(value):
        return None
    return " ".join(str(value).split())


def normalize_doi(value) -> str | None:
    """Extract and normalize a DOI from a bare DOI, a ``doi:`` string, a
    resolver URL (doi.org, dx.doi.org), a publisher URL that embeds one, or
    an arXiv URL (mapped to arXiv's DataCite DOI ``10.48550/arxiv.NNNN.NNNNN``).
    Returns lowercase with no prefix, or ``None`` if there is no DOI."""
    s = clean_str(value)
    if s is None:
        return None
    arxiv = _ARXIV_URL.search(s)
    if arxiv:
        return f"10.48550/arxiv.{arxiv.group(1)}"
    m = _DOI_CORE.search(s)
    if not m:
        return None
    doi = m.group(1).rstrip(_TRAILING_PUNCT)
    # Publisher URLs sometimes append a path after the DOI suffix
    # (".../10.1000/xyz/full", ".../pdf"); strip the common ones.
    doi = re.sub(r"/(full|abstract|pdf|epdf|html)$", "", doi, flags=re.IGNORECASE)
    return doi.lower()


def normalize_url(value) -> str | None:
    """Lowercase scheme and host, drop ``www.``, fragments, trailing slashes
    and common tracking parameters, so two copies of the same link compare
    equal. Returns ``None`` for anything that isn't an http(s) URL."""
    s = clean_str(value)
    if s is None or not re.match(r"^https?://", s, re.IGNORECASE):
        return None
    parts = urlsplit(s)
    host = parts.netloc.lower()
    host = host.removeprefix("www.")
    query = "&".join(
        q for q in parts.query.split("&")
        if q and not re.match(r"^(utm_[a-z]+|fbclid|gclid|ref)=", q, re.IGNORECASE)
    )
    path = parts.path.rstrip("/") or ""
    return urlunsplit(("https", host, path, query, ""))


def normalize_title(value) -> str | None:
    """Comparison key for titles: Unicode-folded, lowercase, punctuation and
    extra whitespace removed, and any trailing " | Site Name" dropped (see
    ``strip_site_suffix``). Two exports of the same title (one in title
    case with curly quotes, one in upper case with straight quotes) map to
    the same key. Not for display."""
    s = clean_str(value)
    if s is None:
        return None
    s = strip_site_suffix(s)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.lower()
    s = re.sub(r"[^\w\s]", " ", s)
    s = " ".join(s.split())
    return s or None


def strip_site_suffix(title: str) -> str:
    """Drop a trailing " | Site Name" segment, the form browsers and web
    clippers put in page titles ("How AI Can Help ... | Institute for
    Progress"), when what is left still looks like a title (3+ words). Only
    " | " is treated this way: " - " and ": " appear inside real titles too
    often to strip safely."""
    if " | " not in title:
        return title
    head = title.rsplit(" | ", 1)[0].strip()
    return head if len(head.split()) >= 3 else title


def parse_year(value) -> int | None:
    """Year from an int, a float like ``2023.0`` (spreadsheet exports), or
    any string containing a plausible four-digit year."""
    if is_missing(value):
        return None
    if isinstance(value, (int, float)):
        y = int(value)
        return y if 1800 <= y <= 2100 else None
    m = re.search(r"\b(1[89]\d{2}|20\d{2}|2100)\b", str(value))
    return int(m.group(1)) if m else None


def parse_date(value) -> str | None:
    """ISO date as precise as the input allows: ``YYYY-MM-DD``,
    ``YYYY-MM``, or ``YYYY``."""
    if is_missing(value):
        return None
    s = str(value).strip()
    m = re.match(r"^(\d{4})-(\d{1,2})(?:-(\d{1,2}))?", s)
    if m:
        y, mo, d = m.group(1), int(m.group(2)), m.group(3)
        if not 1 <= mo <= 12:
            return y
        return f"{y}-{mo:02d}" + (f"-{int(d):02d}" if d else "")
    y = parse_year(value)
    return str(y) if y else None


def split_list(value, sep: str = ";") -> list[str]:
    """Split a delimited field into stripped, non-empty, de-duplicated items
    (first occurrence wins, order kept)."""
    s = clean_str(value)
    if s is None:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for part in s.split(sep):
        p = " ".join(part.split()).strip(" ,")
        if p and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return out


# Name-list splitting for "Surname Initials, Surname Initials" and
# "First Last, First Last" strings: split on ";" always, and on "," when it
# is followed by a space and a capital (the same rule as
# greylit.entities.split_author_string). Inverted "Last, First; ..." lists
# must use sep=";".
_NAME_DELIMS = re.compile(r"\s*(?:;|,\s+(?=[A-Z])|\s+and\s+|\s*&\s*)\s*")
_ET_AL = re.compile(r"\bet\s+al\.?", re.IGNORECASE)


def split_names(value, sep: str | None = None) -> list[str]:
    s = clean_str(value)
    if s is None:
        return []
    s = _ET_AL.sub("", s).strip(" ,.")
    parts = s.split(sep) if sep else _NAME_DELIMS.split(s)
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        p = " ".join(part.split()).strip(" ,")
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


# -- document type ---------------------------------------------------------------

# DOI prefixes / venues that are preprint servers.
_PREPRINT_DOI_PREFIXES = (
    "10.1101/",  # bioRxiv, medRxiv
    "10.48550/",  # arXiv
    "10.2139/ssrn",  # SSRN
    "10.21203/rs.",  # Research Square
    "10.20944/preprints",  # Preprints.org
    "10.31219/osf.io",  # OSF Preprints
    "10.31234/osf.io",  # PsyArXiv
    "10.36227/techrxiv",  # TechRxiv
    "10.26434/chemrxiv",  # ChemRxiv
)
_PREPRINT_VENUE = re.compile(
    r"\b(arxiv|biorxiv|medrxiv|ssrn|research square|preprints\.org|osf preprints|techrxiv|chemrxiv)\b",
    re.IGNORECASE,
)

# Source type labels -> DocType. Matched case-insensitively against each
# source's own label (Scopus "Document Type", Dimensions "Publication Type",
# a tracker's "Masthead Section", ...). First match wins.
_TYPE_RULES: list[tuple[re.Pattern, DocType]] = [
    (re.compile(r"preprint", re.IGNORECASE), DocType.PREPRINT),
    (re.compile(r"conference|proceeding", re.IGNORECASE), DocType.CONFERENCE),
    (re.compile(r"book|chapter|monograph", re.IGNORECASE), DocType.BOOK),
    (re.compile(r"white paper|report|policy|working paper|brief|op[- ]?ed|opinion piece|"
                r"news|blog|press|commentary piece|testimony|guidance|strategy|grey", re.IGNORECASE),
     DocType.GREY_LIT),
    (re.compile(r"^(article|journal article|review|letter|editorial|note|short survey|"
                r"erratum|data paper|commentary|perspective)$", re.IGNORECASE), DocType.JOURNAL),
]


def classify_doc_type(
    raw_type=None, *, doi=None, venue=None, peer_reviewed=None, default: DocType = DocType.UNKNOWN
) -> DocType:
    """Decide a ``DocType`` from whatever a source offers.

    Evidence is used strongest first: a preprint-server DOI or venue settles
    it as a preprint (sources often label preprints "Article"); then the
    source's own type label; then a peer-reviewed yes/no flag (yes ->
    journal, no -> grey literature, for trackers whose type labels are
    ambiguous, like "Article" for a magazine piece).
    """
    doi = normalize_doi(doi)
    if doi and doi.startswith(_PREPRINT_DOI_PREFIXES):
        return DocType.PREPRINT
    venue_s = clean_str(venue)
    if venue_s and _PREPRINT_VENUE.search(venue_s):
        return DocType.PREPRINT

    pr = parse_bool(peer_reviewed)
    label = clean_str(raw_type)
    if label:
        for pattern, dtype in _TYPE_RULES:
            if pattern.search(label):
                # A generic "Article" label on something marked not
                # peer-reviewed is a magazine / web article, not a journal one.
                if dtype is DocType.JOURNAL and pr is False:
                    return DocType.GREY_LIT
                return dtype
    if pr is True:
        return DocType.JOURNAL
    if pr is False:
        return DocType.GREY_LIT
    return default


def parse_bool(value) -> bool | None:
    """Yes/no-ish values from spreadsheets and Notion exports."""
    if is_missing(value):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    s = str(value).strip().lower()
    if s in {"yes", "y", "true", "t", "1", "x", "checked", "✓", "✔"}:
        return True
    if s in {"no", "n", "false", "f", "0", "unchecked"}:
        return False
    return None

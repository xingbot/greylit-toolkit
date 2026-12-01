"""Grants tables and funder-name normalization.

The grants table format is Open Philanthropy's public export (also the
``grants`` sheet of the AIxBio workbook): ``Grant, Organization Name,
Focus Area, Amount, Date`` plus a ``Source`` naming the funder. Coefficient
Giving's export (Open Philanthropy renamed itself Coefficient Giving on
2025-11-18) has the same shape, so later exports load the same way.

Funders are normalized to a stable key (``funder_key``) so the same funder
under different labels (OPP / Open Philanthropy / Open Philanthropy Project
/ Coefficient Giving) is one funder across the whole study period. The
label as published is kept in ``funder_label``.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pandas as pd

from greylit.corpus.normalize import clean_str, parse_date

# funder_key -> (display name, aliases matched case-insensitively as whole strings
# or as a prefix followed by punctuation/space, e.g. "Open Philanthropy Project")
FUNDERS: dict[str, tuple[str, list[str]]] = {
    "coefficient_giving": ("Coefficient Giving (formerly Open Philanthropy)", [
        "coefficient giving", "open philanthropy", "open philanthropy project", "opp",
        "good ventures / open philanthropy", "open philanthropy foundation"]),
    "sff": ("Survival and Flourishing Fund", ["sff", "survival and flourishing fund", "survival & flourishing fund",
                                              "jaan tallinn"]),
    "sentinelbio": ("SentinelBio", ["sentinelbio", "sentinel bio"]),
    "longview": ("Longview Philanthropy", ["longview philanthropy", "longview"]),
    "ea_funds": ("EA Funds", ["ea funds", "long-term future fund", "long term future fund", "ltff",
                              "effective altruism funds"]),
    "good_ventures": ("Good Ventures", ["good ventures"]),
    "cea": ("Centre for Effective Altruism", ["centre for effective altruism", "center for effective altruism"]),
    "fli": ("Future of Life Institute", ["future of life institute", "fli"]),
}


def funder_key(label, extra_aliases: dict[str, str] | None = None) -> str | None:
    """Stable key for a funder label, or None if it isn't a known funder.
    ``extra_aliases`` maps additional labels (lowercase) to keys."""
    s = clean_str(label)
    if s is None:
        return None
    low = s.lower().strip(" .")
    if extra_aliases and low in extra_aliases:
        return extra_aliases[low]
    for key, (_, aliases) in FUNDERS.items():
        for a in aliases:
            if low == a or re.match(rf"^{re.escape(a)}\b", low):
                return key
    return None


def funders_in_text(text: str | None) -> list[str]:
    """Funder keys named in free text (acknowledgments, funding statements).
    Uses only aliases of 8+ characters: short labels ("OPP", "SFF", "FLI")
    are too ambiguous in prose."""
    if not text:
        return []
    found = []
    for key, (_, aliases) in FUNDERS.items():
        for a in aliases:
            if len(a) >= 8 and re.search(rf"\b{re.escape(a)}\b", text, re.IGNORECASE):
                found.append(key)
                break
    return found


def funder_name(key: str | None) -> str | None:
    return FUNDERS[key][0] if key in FUNDERS else key


GRANT_COLS = ["grant_id", "grant", "recipient", "focus_area", "amount", "date", "year",
              "funder_key", "funder_label", "dataset"]


def load_grants(path: str | Path, sheet: str | int | None = None, *, source: str | None = None,
                dataset: str | None = None, columns: dict[str, str] | None = None) -> pd.DataFrame:
    """Load a grants export into the canonical grants table.

    ``source`` names the funder when the file has no ``Source`` column
    (e.g. ``"Coefficient Giving"`` for a fresh export). ``columns`` overrides
    the expected column names (``grant``, ``recipient``, ``focus_area``,
    ``amount``, ``date``, ``source``)."""
    p = Path(path)
    if p.suffix.lower() in {".xlsx", ".xlsm", ".xls"}:
        df = pd.read_excel(p, sheet_name=sheet if sheet is not None else 0)
    else:
        df = pd.read_csv(p)
    cols = {"grant": "Grant", "recipient": "Organization Name", "focus_area": "Focus Area",
            "amount": "Amount", "date": "Date", "source": "Source", **(columns or {})}
    missing = [cols[k] for k in ("grant", "recipient", "date") if cols[k] not in df.columns]
    if missing:
        raise KeyError(f"{p.name}: grants table is missing column(s) {missing}; got {list(df.columns)}")

    out = pd.DataFrame({
        "grant": df[cols["grant"]].map(clean_str),
        "recipient": df[cols["recipient"]].map(clean_str),
        "focus_area": df[cols["focus_area"]].map(clean_str) if cols["focus_area"] in df else None,
        "amount": pd.to_numeric(df[cols["amount"]].astype(str).str.replace(r"[$,\s]", "", regex=True),
                                errors="coerce") if cols["amount"] in df else None,
        "date": df[cols["date"]].map(lambda v: parse_date(str(v)[:10]) if pd.notna(v) else None),
        "funder_label": df[cols["source"]].map(clean_str) if cols["source"] in df else source,
    })
    if source is not None:
        out["funder_label"] = out["funder_label"].fillna(source)
    out["funder_key"] = out["funder_label"].map(funder_key)
    unknown = sorted(set(out.loc[out.funder_key.isna() & out.funder_label.notna(), "funder_label"]))
    if unknown:
        raise ValueError(f"{p.name}: unknown funder label(s) {unknown}; add them to greylit.funding.FUNDERS "
                         "or pass extra aliases.")
    out["year"] = out["date"].map(lambda d: int(d[:4]) if isinstance(d, str) and d else None)
    out["dataset"] = dataset or p.name
    out["grant_id"] = [
        "grt_" + hashlib.sha1(f"{fk}|{g}|{r}|{d}|{a}".encode()).hexdigest()[:12]
        for fk, g, r, d, a in zip(out.funder_key, out.grant, out.recipient, out.date, out.amount)
    ]
    # A grant needs a recipient; a title is optional (the SFF and SentinelBio
    # rows of the AIxBio workbook have none).
    out = out[out.recipient.notna()]
    return out[GRANT_COLS].reset_index(drop=True)


def combine_grants(*tables: pd.DataFrame) -> pd.DataFrame:
    """Stack grants tables, dropping exact duplicates (same funder, grant
    title, recipient, date and amount), e.g. an older workbook sheet and a
    fresh export that overlap. The first table's copy is kept."""
    df = pd.concat(tables, ignore_index=True)
    return df.drop_duplicates("grant_id").reset_index(drop=True)

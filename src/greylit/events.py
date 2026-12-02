"""Event / trigger registry: candidate shock dates as data, linked to the
funded-network roster.

Events live in a YAML file (see ``docs/examples/events.aixbio.yaml``), not
in code, so the list can grow and be versioned and pre-registered. Each
event has:

- ``id``, ``name``; ``date`` (ISO, as precise as known, or null) and an
  optional ``date_end`` for multi-day events;
- ``tier``: ``primary`` | ``secondary`` | ``placebo`` | ``reversal`` |
  ``candidate``; ``group`` for events analysed together as one compound
  window (e.g. the late-2023 cluster);
- ``verified``: false when the date or details still need confirming;
- ``host``, ``funders`` (free text), ``people`` (authors / speakers /
  attendees), and ``documents`` (DOIs, or ``tracker:<ID>`` for
  documents without one; their authors are added to ``people`` from the
  corpus);
- ``same_as`` / ``possibly_same_as``: links between duplicate entries,
  never applied silently.

``link_events`` adds, per event, how many of its people are on the
funded-network roster (``author_in_funded_network``) and how many were
funded before the event date; ``event_windows`` turns events and groups
into the pre/post windows the statistical models use.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import yaml

from greylit.corpus.normalize import normalize_doi, parse_date
from greylit.identity.resolve import name_key

TIERS = {"primary", "secondary", "placebo", "reversal", "candidate"}
EVENT_COLS = ["id", "name", "date", "date_end", "tier", "group", "role", "verified", "needs_date",
              "host", "funders", "people", "documents", "same_as", "possibly_same_as", "notes", "sources"]


def load_events(path: str | Path) -> pd.DataFrame:
    """Load and validate an events YAML file (a list under ``events:``)."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    items = data.get("events") if isinstance(data, dict) else data
    if not items:
        raise ValueError(f"{path}: no events found (expected a list under `events:`).")
    rows, ids = [], set()
    for i, e in enumerate(items):
        eid = e.get("id")
        if not eid:
            raise ValueError(f"{path}: event #{i + 1} has no id.")
        if eid in ids:
            raise ValueError(f"{path}: duplicate event id {eid!r}.")
        ids.add(eid)
        tier = e.get("tier", "candidate")
        if tier not in TIERS:
            raise ValueError(f"{path}: event {eid!r} has tier {tier!r}; choose from {sorted(TIERS)}.")
        date = parse_date(str(e["date"])) if e.get("date") else None
        date_end = parse_date(str(e["date_end"])) if e.get("date_end") else None
        if e.get("date") and date is None:
            raise ValueError(f"{path}: event {eid!r} has an unparseable date {e['date']!r}.")
        rows.append({
            "id": eid, "name": e.get("name", eid), "date": date, "date_end": date_end, "tier": tier,
            "group": e.get("group"), "role": e.get("role"), "verified": bool(e.get("verified", True)),
            "needs_date": date is None, "host": e.get("host"), "funders": e.get("funders"),
            "people": list(e.get("people") or []),
            "documents": [_doc_ref(x) for x in (e.get("documents") or [])],
            "same_as": e.get("same_as"), "possibly_same_as": e.get("possibly_same_as"),
            "notes": e.get("notes"), "sources": list(e.get("sources") or []),
        })
    df = pd.DataFrame(rows, columns=EVENT_COLS)
    for col in ("same_as", "possibly_same_as"):
        bad = set(df[col].dropna()) - ids
        if bad:
            raise ValueError(f"{path}: {col} refers to unknown event id(s) {sorted(bad)}.")
    return df


def _doc_ref(ref) -> str:
    """A document reference: a DOI (any form), or ``namespace:id`` for an
    external ID such as ``tracker:83`` (for documents without a DOI)."""
    s = str(ref).strip()
    doi = normalize_doi(s)
    if doi:
        return f"doi:{doi}"
    if ":" in s:
        return s
    raise ValueError(f"document reference {ref!r} is neither a DOI nor namespace:id")


def events_from_sheet(df: pd.DataFrame) -> list[dict]:
    """Convert a spreadsheet ``events`` sheet (Event, Date, Host, Funders,
    Attendees) into YAML-ready event dicts, as a starting point for the
    registry. IDs are derived from the names; undated rows stay undated."""
    out = []
    for r in df.to_dict("records"):
        name = str(r.get("Event") or "").strip()
        if not name:
            continue
        eid = "".join(c if c.isalnum() else "_" for c in name.lower()).strip("_")[:48]
        date = parse_date(str(r["Date"])[:10]) if pd.notna(r.get("Date")) else None
        out.append({
            "id": eid, "name": name, "date": date, "tier": "candidate",
            "host": r.get("Host") if pd.notna(r.get("Host")) else None,
            "funders": r.get("Funders") if pd.notna(r.get("Funders")) else None,
            "people": [p.strip() for p in str(r.get("Attendees") or "").split(";")
                       if p.strip() and p.strip().lower() != "nan"],
        })
    return out


def link_events(events: pd.DataFrame, roster: pd.DataFrame | None = None, corpus=None) -> pd.DataFrame:
    """Per event: its people (listed + authors of its documents), how many
    are on the roster, and how many were funded before the event.

    ``author_in_funded_network`` is True/False when the event has people,
    and None ("unknown") when it has none listed: an empty attendee list is
    missing data, not evidence of absence. Roster names are matched by
    exact ``name_key`` (and P2 name variants when the roster carries
    them)."""
    doc_authors: dict[str, list[str]] = {}
    if corpus is not None:
        for d in corpus.documents:
            if d.doi:
                doc_authors[f"doi:{d.doi}"] = list(d.authors)
            for ns, v in d.external_ids.items():
                doc_authors[f"{ns}:{v}"] = list(d.authors)

    lookup: dict[str, dict] = {}
    if roster is not None:
        for r in roster[roster["in_roster"].astype(bool)].to_dict("records"):
            k = name_key(r.get("person_name"))
            if k:
                lookup.setdefault(k, r)

    out = events.copy()
    rows = []
    for e in out.to_dict("records"):
        date = _s(e["date"])
        people = list(e["people"])
        missing_docs = []
        for doi in e["documents"]:
            if doi in doc_authors:
                people += doc_authors[doi]
            else:
                missing_docs.append(doi)
        people = list(dict.fromkeys(p for p in people if p))
        hits = [lookup[k] for p in people if (k := name_key(p)) in lookup]
        before = [h for h in hits if date and isinstance(h.get("funded_since"), str)
                  and h["funded_since"] <= date]
        rows.append({
            "all_people": people,
            "n_people": len(people),
            "n_in_roster": len(hits),
            "n_funded_before_event": len(before) if date else None,
            "roster_people": [h["person_name"] for h in hits],
            "author_in_funded_network": (len(hits) > 0) if people else None,
            "documents_not_in_corpus": missing_docs,
        })
    return pd.concat([out.reset_index(drop=True), pd.DataFrame(rows)], axis=1)


def event_windows(events: pd.DataFrame, *, buffer_months: int = 0, use_groups: bool = True) -> pd.DataFrame:
    """One row per analysable event date: ``start`` (event date, or a
    group's first date) and ``end`` (the event's ``date_end``, or a group's
    last date), plus ``effective_start`` shifted by ``buffer_months`` for
    publication lag (the memo recommends 6-8 months). Undated, unverified
    and ``same_as`` duplicates are excluded and listed in ``excluded``."""
    ev = events.copy()
    excluded = ev[ev.needs_date | ~ev.verified | ev.same_as.notna()]
    ev = ev.drop(excluded.index)
    rows = []
    if use_groups:
        for gname, g in ev[ev.group.notna()].groupby("group"):
            ends = [x for x in list(g.date) + list(g.date_end) if _s(x)]
            rows.append({"window": gname, "tier": g.tier.mode().iloc[0], "start": min(g.date), "end": max(ends),
                         "members": list(g.id)})
        ev = ev[ev.group.isna()]
    for e in ev.to_dict("records"):
        rows.append({"window": e["id"], "tier": e["tier"], "start": e["date"], "end": _s(e["date_end"]) or e["date"],
                     "members": [e["id"]]})
    w = pd.DataFrame(rows, columns=["window", "tier", "start", "end", "members"])
    w["effective_start"] = w.start.map(lambda d: _add_months(d, buffer_months))
    w = w.sort_values("start").reset_index(drop=True)
    w.attrs["excluded"] = list(excluded.id)
    return w


def _s(v) -> str | None:
    """A date cell as a string, or None (pandas turns missing values into NaN)."""
    return v if isinstance(v, str) and v else None


def _add_months(iso: str, months: int) -> str:
    ts = pd.Timestamp(iso if len(iso) > 4 else f"{iso}-01-01")
    return (ts + pd.DateOffset(months=months)).strftime("%Y-%m-%d")

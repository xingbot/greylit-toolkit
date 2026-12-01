"""Person <-> funder <-> date <-> amount linkage, and the funded-network roster.

Inputs:

- a grants table (``greylit.funding.load_grants``);
- an affiliations table: one row per (person, affiliation), from the
  ``people`` sheet (undated) and/or P2 authorships (dated by the paper's
  year, via ``affiliations_from_authorships``);
- optionally the corpus, for document-level funder acknowledgments.

Outputs:

- ``org_matches``: affiliation -> grant recipient, with the match method;
- ``links``: one row per (person, affiliation, grant) the match implies;
- ``roster``: one row per person with ``funded_since`` (earliest linked
  grant), ``funded_since_observed`` (the later of that grant and the first
  dated paper showing the affiliation, when dated affiliations exist), the
  funders and recipients involved, and ``in_roster``;
- ``doc_funding``: per document, the normalized funders it acknowledges.

**What the roster does and does not claim.** A link means "this person has
been affiliated with an organization that received this grant", not "this
person was paid by this grant". By default the roster leaves out links that
only run through institution-wide recipients (a grant to a whole university
does not put every affiliate in a funding network) and parent-organization
matches; both stay in ``links`` for review. Build the roster from these
inputs *before* looking at trajectory outcomes, and keep it fixed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from greylit.corpus import Corpus
from greylit.identity.resolve import name_key

from .grants import funder_key, funders_in_text
from .orgs import OrgMatcher, org_key, split_recipients

AFF_COLS = ["person_key", "person_name", "affiliation", "year", "source"]


@dataclass
class FundingResult:
    org_matches: pd.DataFrame
    links: pd.DataFrame
    roster: pd.DataFrame
    doc_funding: pd.DataFrame | None
    params: dict = field(default_factory=dict)
    summary: list[str] = field(default_factory=list)


def affiliations_from_people_sheet(people: pd.DataFrame, persons: pd.DataFrame | None = None,
                                   name_col: str = "person", aff_col: str = "affiliations",
                                   sep: str = ";") -> pd.DataFrame:
    """Rows from a ``people`` sheet (name + ";"-joined affiliations, undated).
    If P2 ``persons`` are given, a name that matches exactly one person's
    ``name_key`` (or one of their name variants) takes that ``person_id`` as
    its key; otherwise the key is ``name:<name_key>``."""
    lookup: dict[str, set[str]] = {}
    if persons is not None:
        for p in persons.to_dict("records"):
            for v in [p.get("name_key")] + str(p.get("name_variants") or "").split("; "):
                k = name_key(v)
                if k:
                    lookup.setdefault(k, set()).add(p["person_id"])
    rows = []
    for r in people.to_dict("records"):
        nm = r.get(name_col)
        if not isinstance(nm, str) or not nm.strip():
            continue
        k = name_key(nm)
        ids = lookup.get(k, set())
        pkey = next(iter(ids)) if len(ids) == 1 else f"name:{k}"
        for a in str(r.get(aff_col) or "").split(sep):
            a = a.strip()
            if a and a.lower() != "nan":
                rows.append({"person_key": pkey, "person_name": nm.strip(), "affiliation": a,
                             "year": None, "source": "people_sheet"})
    return pd.DataFrame(rows, columns=AFF_COLS)


def affiliations_from_authorships(authorships: pd.DataFrame, corpus: Corpus) -> pd.DataFrame:
    """Dated rows from P2 authorships' OpenAlex institutions: each
    (person, institution) with the year of the paper that shows it."""
    years = {d.doc_id: d.year for d in corpus.documents}
    rows = []
    for r in authorships.to_dict("records"):
        inst = r.get("institutions")
        if not isinstance(inst, str) or not inst:
            continue
        for a in inst.split("; "):
            rows.append({"person_key": r["person_id"], "person_name": r["raw_name"], "affiliation": a,
                         "year": years.get(r["doc_id"]), "source": "openalex_authorship"})
    return pd.DataFrame(rows, columns=AFF_COLS)


def build_funding_network(grants: pd.DataFrame, affiliations: pd.DataFrame, *,
                          corpus: Corpus | None = None, aliases: dict[str, str] | None = None,
                          focus_areas: list[str] | None = None, funders: list[str] | None = None,
                          include_institution_wide: bool = False, include_parent: bool = False,
                          as_of: str | None = None, institution_wide: list[str] | None = None) -> FundingResult:
    """Link people to funders through their affiliations.

    ``focus_areas`` / ``funders`` restrict which grants count (e.g. only
    biosecurity and AI-risk focus areas). ``as_of`` (ISO date) drops grants
    dated after it, for a roster frozen at a pre-event cutoff (the memo's
    "frozen at end-of-2022" network). ``institution_wide`` names further
    recipients to treat as institution-wide (a judgment call for large
    multi-programme organizations such as big think tanks)."""
    g = grants.copy()
    if focus_areas:
        g = g[g.focus_area.isin(focus_areas)]
    if funders:
        g = g[g.funder_key.isin(funders)]
    if as_of:
        g = g[g.date.notna() & (g.date <= as_of)]

    matcher = OrgMatcher(g.recipient.unique(), aliases=aliases)
    org_matches = matcher.match_table(affiliations.affiliation.unique())
    if institution_wide:
        broad = {org_key(x) for x in institution_wide}
        org_matches["institution_wide"] = org_matches.institution_wide | org_matches.matched_org.map(
            lambda o: org_key(o) in broad)

    # Grants per recipient, with multi-organization recipient cells expanded.
    g_exp = g.assign(recipient_one=g.recipient.map(lambda r: split_recipients(r, matcher.known))).explode(
        "recipient_one")
    g_exp["rk"] = g_exp.recipient_one.map(org_key)
    org_matches["rk"] = org_matches.matched_org.map(org_key)

    links = (affiliations.merge(org_matches, on="affiliation")
             .merge(g_exp.drop(columns=["recipient", "year"]), on="rk")
             .drop(columns=["rk"]))
    links = links.rename(columns={"method": "match_method", "year": "affiliation_year",
                                  "recipient_one": "recipient"})
    links["eligible"] = ((include_institution_wide | ~links.institution_wide)
                         & (include_parent | (links.match_method != "parent")))
    links["matched_org"] = links["matched_org"].where(links["matched_org"] != links["recipient"])
    link_cols = ["person_key", "person_name", "affiliation", "affiliation_year", "source", "recipient",
                 "matched_org",
                 "match_method", "institution_wide", "eligible", "grant_id", "funder_key", "grant",
                 "focus_area", "amount", "date"]
    links = links[link_cols].drop_duplicates(["person_key", "affiliation", "grant_id", "source", "affiliation_year"])
    links = links.sort_values(["person_key", "date"]).reset_index(drop=True)

    roster = _roster(links, affiliations)
    org_matches = org_matches.drop(columns=["rk"])

    doc_funding = _doc_funding(corpus) if corpus is not None else None

    params = {"focus_areas": focus_areas, "funders": funders, "as_of": as_of,
              "institution_wide": institution_wide,
              "include_institution_wide": include_institution_wide, "include_parent": include_parent}
    n_people = affiliations.person_key.nunique()
    n_undated = int(g.date.isna().sum())
    methods = ", ".join(f"{k} {v}" for k, v in org_matches.method.value_counts().items())
    summary = [
        (f"{len(g)} grants considered ({n_undated} undated: they link people to funders but cannot "
         f"set funded_since); {org_matches.affiliation.nunique()} affiliation strings matched a "
         f"recipient ({methods})."),
        (f"{int(roster.in_roster.sum())} of {n_people} people in the funded-network roster; "
         f"{int((~roster.in_roster).sum())} more linked only via institution-wide or parent-org matches."),
    ]
    if doc_funding is not None:
        n = int(doc_funding.funder_keys.map(bool).sum())
        summary.append(f"{n} of {len(doc_funding)} documents acknowledge a known funder.")
    return FundingResult(org_matches=org_matches, links=links, roster=roster, doc_funding=doc_funding,
                         params=params, summary=summary)


def _roster(links: pd.DataFrame, affiliations: pd.DataFrame) -> pd.DataFrame:
    rows = []
    first_seen = (affiliations.dropna(subset=["year"]).groupby(["person_key", "affiliation"])["year"].min()
                  .to_dict())
    for pkey, grp in links.groupby("person_key"):
        el = grp[grp.eligible]
        use = el if len(el) else grp
        dated = use.dropna(subset=["date"])
        funded_since = dated.date.min() if len(dated) else None
        observed = None
        if len(dated):
            cands = []
            for r in dated.to_dict("records"):
                seen = first_seen.get((pkey, r["affiliation"]))
                if seen is not None:
                    cands.append(max(r["date"], f"{int(seen)}"))
            observed = min(cands) if cands else None
        rows.append({
            "person_key": pkey,
            "person_name": grp.person_name.mode().iloc[0],
            "in_roster": bool(len(el)),
            "funded_since": funded_since,
            "funded_since_observed": observed,
            "funders": "; ".join(sorted(set(use.funder_key.dropna()))),
            "recipients": "; ".join(sorted({org_key(r): r for r in use.recipient}.values())),
            "n_grants": use.grant_id.nunique(),
            "linked_grant_total": float(use.drop_duplicates("grant_id").amount.sum()),
            "basis": "; ".join(sorted(set(use.match_method))),
        })
    return pd.DataFrame(rows, columns=[
        "person_key", "person_name", "in_roster", "funded_since", "funded_since_observed", "funders",
        "recipients", "n_grants", "linked_grant_total", "basis"])


def _doc_funding(corpus: Corpus) -> pd.DataFrame:
    """Per document: funders from structured fields (``funders``) and from
    acknowledgment / funding-statement text, kept apart so each link's
    evidence is visible. Philanthropic funders are often missing from
    structured funder fields (none of the EA-network funders appeared in
    Dimensions' funder lists for the AIxBio corpus) but named in the text."""
    rows = []
    for d in corpus.documents:
        structured = sorted({k for f in d.funders if (k := funder_key(f))})
        text = sorted(set(funders_in_text(d.acknowledgments)))
        rows.append({"doc_id": d.doc_id, "year": d.year, "doc_type": d.doc_type.value,
                     "funders_raw": "; ".join(d.funders),
                     "funder_keys_structured": "; ".join(structured),
                     "funder_keys_text": "; ".join(text),
                     "funder_keys": "; ".join(sorted(set(structured) | set(text)))})
    return pd.DataFrame(rows, columns=["doc_id", "year", "doc_type", "funders_raw", "funder_keys_structured",
                                       "funder_keys_text", "funder_keys"])


def write_funding(result: FundingResult, grants: pd.DataFrame, out_dir, *, inputs: list | None = None) -> dict:
    """Write grants, org matches, links, roster and (if built) doc funding as
    CSVs, plus ``funding_params.json``: the parameters, the input files'
    SHA-256 hashes, and a UTC timestamp, so a roster can be pre-registered
    (built, hashed and fixed before any trajectory outcome is examined)."""
    import datetime
    import hashlib
    import json
    from pathlib import Path

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    written = {}
    for name, df in [("grants", grants), ("org_matches", result.org_matches), ("funding_links", result.links),
                     ("funded_roster", result.roster), ("doc_funding", result.doc_funding)]:
        if df is not None:
            written[name] = out / f"{name}.csv"
            df.to_csv(written[name], index=False)
    meta = {
        "built_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "params": result.params,
        "inputs": [{"path": str(p), "sha256": hashlib.sha256(Path(p).read_bytes()).hexdigest()}
                   for p in (inputs or []) if Path(p).exists()],
        "roster_sha256": hashlib.sha256(written["funded_roster"].read_bytes()).hexdigest(),
        "summary": result.summary,
    }
    written["params"] = out / "funding_params.json"
    written["params"].write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return written

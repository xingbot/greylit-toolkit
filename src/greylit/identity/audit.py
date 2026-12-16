"""Audit Dimensions researcher IDs for splits and conflations, and propose
rows for the identity-corrections file (``greylit panel build --identity``).

Dimensions disambiguates authors by algorithm. Two errors matter for an
author-year panel:

* **split**: one person spread over several IDs (their output is
  undercounted and may look like an "entrant");
* **conflated**: several people under one ID (output, fields and AI share
  are a blend of strangers).

``audit`` reads publication histories for the study's researchers and
proposes ``merge`` rows (splits) and ``exclude`` rows (conflations), each
with the signals behind it:

* the same ORCID on two IDs (strong split evidence);
* the same surname and a compatible first name (initials, prefixes,
  common nicknames), plus a shared coauthor (any year, teams of up to
  ``max_team``) or the same main institution, no conflicting ORCIDs, and
  the two IDs never on the same paper (split);
* more than one ORCID on one ID (strong conflation evidence);
* first names that cannot be the same person ("jing" vs "wei"), after
  allowing initials, prefixes, nicknames and flipped name order;
* a fragmented coauthor network: with 10+ pre-period papers, under 60% of
  them connected through shared coauthors (conflation);
* optionally, OpenAlex's pre-period work count for the ID's ORCID: more
  than twice as many papers in Dimensions as OpenAlex credits that ORCID,
  or none at all, suggests other people's papers are attached.

Nothing is applied automatically. The proposals file has the identity
file's columns plus review columns; ``accept`` appends only the rows a
reviewer marked ``accept`` (with initials) to the identity file.
"""

from __future__ import annotations

import collections
import hashlib
import json
import re
import time
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

import pandas as pd

PROPOSAL_COLUMNS = ["researcher_id", "action", "target", "reason", "arm", "name", "strength", "signals",
                    "evidence", "decision", "reviewer", "notes"]
DECISIONS = ("accept", "reject")


def _norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z ]", " ", s).strip()


def _first_tokens(first: str) -> list[str]:
    return [t for t in _norm(first).split() if t]


# --- 1. collecting per-researcher evidence --------------------------------------

def collect(records: Iterable[Mapping], ids: set[str], *, pre: tuple[int, int] = (2016, 2021),
            max_team: int = 50) -> dict[str, dict]:
    """Per researcher in ``ids``: name, ORCID, country and institution
    counts over all their records, and their pre-period papers with at most
    ``max_team`` authors (paper ID, coauthor IDs)."""
    info: dict[str, dict] = {}
    for r in records:
        y, pid = r.get("year"), r.get("id")
        auths = r.get("authors") or []
        present = [a.get("researcher_id") for a in auths if a.get("researcher_id")]
        for a in auths:
            rid = a.get("researcher_id")
            if rid not in ids:
                continue
            d = info.setdefault(rid, {"names": collections.Counter(), "orcids": collections.Counter(),
                                      "countries": collections.Counter(), "orgs": collections.Counter(),
                                      "pubs": [], "paper_ids": set(), "coauthors": set()})
            d["names"][(_norm(a.get("first_name")), _norm(a.get("last_name")))] += 1
            for o in a.get("orcid") or []:
                d["orcids"][o] += 1
            for af in a.get("affiliations") or []:
                if af.get("country"):
                    d["countries"][af["country"]] += 1
                if af.get("id") or af.get("name"):
                    d["orgs"][af.get("id") or af.get("name")] += 1
            if pid:
                d["paper_ids"].add(pid)
            if len(auths) <= max_team:
                d["coauthors"].update(i for i in present if i != rid)
            if y and pre[0] <= y <= pre[1] and len(auths) <= max_team:
                d["pubs"].append((pid, frozenset(i for i in present if i != rid)))
    return info


def _components(pubs: list[tuple]) -> tuple[int, float | None]:
    """Papers joined when they share a coauthor: (number of groups, share
    of papers in the largest)."""
    if not pubs:
        return 0, None
    parent = list(range(len(pubs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    by = collections.defaultdict(list)
    for i, (_, co) in enumerate(pubs):
        for c in co:
            by[c].append(i)
    for idx in by.values():
        for j in idx[1:]:
            parent[find(j)] = find(idx[0])
    comp = collections.Counter(find(i) for i in range(len(pubs)))
    return len(comp), round(max(comp.values()) / len(pubs), 2)


# Common English short forms, each mapped to its full form. Extend as the
# audit meets new ones; anything else must match by initial or prefix.
NICKNAMES = {
    "abe": "abraham", "al": "albert", "alex": "alexander", "andy": "andrew", "ben": "benjamin",
    "bill": "william", "bob": "robert", "bobby": "robert", "chris": "christopher", "dan": "daniel",
    "danny": "daniel", "dave": "david", "doug": "douglas", "ed": "edward", "eddie": "edward",
    "gabe": "gabriel", "hank": "henry", "harry": "henry", "peggy": "margaret", "meg": "margaret", "greg": "gregory", "jim": "james", "jimmy": "james", "joe": "joseph",
    "jon": "jonathan", "ken": "kenneth", "kate": "katherine", "katie": "katherine", "kathy": "katherine",
    "liz": "elizabeth", "beth": "elizabeth", "matt": "matthew", "mike": "michael", "nick": "nicholas",
    "pat": "patrick", "pete": "peter", "rich": "richard", "rick": "richard", "dick": "richard",
    "rob": "robert", "ron": "ronald", "sam": "samuel", "steve": "stephen", "sue": "susan", "ted": "edward",
    "tim": "timothy", "tom": "thomas", "tony": "anthony", "will": "william", "zach": "zachary",
}


def _canon(name: str) -> str:
    return NICKNAMES.get(name, name)


def _compatible(a: str, b: str) -> bool:
    """Two first names could be one person: equal after nickname
    expansion ("tom" / "thomas"), or one is an initial or a prefix of the
    other ("j" / "jing")."""
    a, b = _canon(a), _canon(b)
    if a == b or a.startswith(b) or b.startswith(a):
        return True
    if min(len(a), len(b)) <= 2:  # initials ("cl", "ka"): first letters must agree
        return a[0] == b[0]
    if min(len(a), len(b)) >= 4 and (a in b or b in a):  # "sanmi" / "oluwasanmi"
        return True
    return a[:3] == b[:3]  # shared stem ("jassi" / "jaspreet")


def diagnostics(info: Mapping[str, dict]) -> pd.DataFrame:
    rows = []
    for rid, d in info.items():
        (fn, ln), _ = d["names"].most_common(1)[0]
        firsts = sorted({t[0] for f, _ in d["names"] if (t := _first_tokens(f))})
        # Name order can flip between records ("le cong" / "cong le"): a
        # first name that is another variant's surname is not a clash.
        lasts = {t for _, ln_ in d["names"] for t in ln_.split()}
        ok = {(a, b) for a in firsts for b in firsts if _compatible(a, b) or {a, b} & lasts}
        groups: list[set[str]] = []  # variants linked by any chain of compatible names
        for f in firsts:
            joined = [g for g in groups if any((f, x) in ok for x in g)]
            merged = {f}.union(*joined) if joined else {f}
            groups = [g for g in groups if g not in joined] + [merged]
        clash = [(min(g1), min(g2)) for i, g1 in enumerate(groups) for g2 in groups[i + 1:]]
        n_comp, big = _components(d["pubs"])
        rows.append({
            "researcher_id": rid, "name": f"{fn} {ln}".strip(), "last": ln,
            "first": (_first_tokens(fn) or [""])[0],
            "n_orcids": len(d["orcids"]), "orcids": ";".join(o for o, _ in d["orcids"].most_common()),
            "first_name_variants": ";".join(firsts), "name_clash": ";".join(f"{a}/{b}" for a, b in clash),
            "n_countries": len(d["countries"]), "countries": ";".join(c for c, _ in d["countries"].most_common(4)),
            "main_org": d["orgs"].most_common(1)[0][0] if d["orgs"] else "",
            "pre_pubs_small": len(d["pubs"]), "n_components": n_comp, "largest_component_share": big,
        })
    return pd.DataFrame(rows)


# --- 2. OpenAlex check by ORCID ----------------------------------------------------

def _openalex_fetch(mailto: str | None = None) -> Callable[[str], dict | None]:
    import httpx
    client = httpx.Client(timeout=30, headers={"User-Agent": "greylit-toolkit"})

    def fetch(orcid: str) -> dict | None:
        params = {"mailto": mailto} if mailto else {}
        for attempt in range(5):
            try:
                r = client.get(f"https://api.openalex.org/authors/orcid:{orcid}", params=params)
            except httpx.TransportError:
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 404:
                return None
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2 ** attempt)
                continue
            r.raise_for_status()
            return r.json()
        return None
    return fetch


def openalex_counts(orcids: Iterable[str], *, pre: tuple[int, int] = (2016, 2021),
                    cache_dir: str | Path | None = None, fetch: Callable[[str], dict | None] | None = None,
                    min_interval: float = 0.12) -> dict[str, dict]:
    """{orcid: {oa_name, oa_pre, oa_total}} from OpenAlex author records
    (cached per ORCID; ``None`` values when OpenAlex has no record).
    Sends no contact details unless ``fetch`` is built with a mailto."""
    cache = Path(cache_dir) if cache_dir else None
    if cache:
        cache.mkdir(parents=True, exist_ok=True)
    fetch = fetch or _openalex_fetch()
    out, last = {}, 0.0
    for o in sorted(set(orcids)):
        cp = cache / (hashlib.sha1(o.encode()).hexdigest() + ".json") if cache else None
        if cp and cp.exists():
            j = json.loads(cp.read_text(encoding="utf-8"))
        else:
            wait = min_interval - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
            j = fetch(o)
            last = time.monotonic()
            if cp:
                cp.write_text(json.dumps(j), encoding="utf-8")
        if not j:
            out[o] = {"oa_name": None, "oa_pre": None, "oa_total": None}
            continue
        by_year = {x["year"]: x["works_count"] for x in j.get("counts_by_year") or []}
        out[o] = {"oa_name": j.get("display_name"), "oa_total": j.get("works_count"),
                  "oa_pre": sum(by_year.get(y, 0) for y in range(pre[0], pre[1] + 1))}
    return out


# --- 3. proposals -------------------------------------------------------------------

def _pair_evidence(a: dict, b: dict, ia: dict, ib: dict) -> tuple[list[str], int]:
    shared_co = ia["coauthors"] & ib["coauthors"]
    together = len(ia["paper_ids"] & ib["paper_ids"])
    ev = []
    if shared_co:
        ev.append(f"{len(shared_co)} shared coauthor(s)")
    if a["main_org"] and a["main_org"] == b["main_org"]:
        ev.append(f"same main institution ({a['main_org']})")
    return ev, together


def propose(info: Mapping[str, dict], diag: pd.DataFrame, *, arms: Mapping[str, str] | None = None,
            n_pubs: Mapping[str, int] | None = None, oa: Mapping[str, dict] | None = None,
            skip: set[str] | None = None, include_weak: bool = False) -> pd.DataFrame:
    """Proposed identity rows with their signals. ``n_pubs`` (researcher ->
    pre-period works) picks the merge target and feeds the OpenAlex ratio;
    defaults to the audit's own pre-period paper count. IDs in ``skip``
    (already in the identity file) are left out. Single soft conflation
    signals are proposed only with ``include_weak``."""
    skip = skip or set()
    arms = arms or {}
    d = diag.set_index("researcher_id")
    n_pubs = n_pubs or d.pre_pubs_small.to_dict()
    rows = []

    def add(rid, action, target, reason, strength, signals, evidence):
        if rid in skip:
            return
        rows.append({"researcher_id": rid, "action": action, "target": target, "reason": reason,
                     "arm": arms.get(rid, ""), "name": d.loc[rid, "name"], "strength": strength,
                     "signals": signals, "evidence": evidence})

    def orcids_of(rid):
        return set(filter(None, str(d.loc[rid, "orcids"]).split(";")))

    # Splits. Candidate pairs: a shared ORCID (strong), or the same surname
    # and first initial with compatible first names plus a shared coauthor
    # or main institution, never on the same paper, and no conflicting
    # ORCIDs (moderate). Pairs are joined into clusters; every ID in a
    # cluster folds into the one with the most pre-period works.
    pairs: dict[tuple[str, str], tuple[str, str, str]] = {}
    by_orcid = collections.defaultdict(set)
    for rid in d.index:
        for o in orcids_of(rid):
            by_orcid[o].add(rid)
    for o, rids in by_orcid.items():
        rids = sorted(rids)
        for i, x in enumerate(rids):
            for y in rids[i + 1:]:
                pairs[(x, y)] = ("strong", "shared_orcid", f"same ORCID {o}")
    d2 = d[d["last"].astype(bool) & d["first"].astype(bool)].assign(_i=lambda t: t["first"].str[0])
    for (last, _), g in d2.groupby(["last", "_i"]):
        rids = sorted(g.index)
        for i, x in enumerate(rids):
            for y in rids[i + 1:]:
                if (x, y) in pairs or not _compatible(d.loc[x, "first"], d.loc[y, "first"]):
                    continue
                ev, together = _pair_evidence(d.loc[x], d.loc[y], info[x], info[y])
                if not ev or together:  # nothing ties them, or they co-author (two people)
                    continue
                ox, oy = orcids_of(x), orcids_of(y)
                if ox and oy and not ox & oy:
                    continue  # different ORCIDs: two people
                sig = "same_name+" + "+".join(s for s, k in (("coauthors", "coauthor"),
                                                             ("institution", "institution"))
                                              if any(k in e for e in ev))
                pairs[(x, y)] = ("moderate", sig, f"{d.loc[x, 'name']} / {d.loc[y, 'name']}: {'; '.join(ev)}")
    parent: dict[str, str] = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for x, y in pairs:
        parent[find(x)] = find(y)
    clusters = collections.defaultdict(set)
    for x in list(parent):
        clusters[find(x)].add(x)
    for members in clusters.values():
        main = min(members, key=lambda r: (-int(n_pubs.get(r, 0) or 0), r))
        for m in sorted(members - {main}):
            mine = [v for (x, y), v in pairs.items() if m in (x, y)]
            strength = "strong" if any(v[0] == "strong" for v in mine) else "moderate"
            add(m, "merge", main, f"split ID: same person as {main} ({len(members)} IDs in cluster)",
                strength, "+".join(sorted({v[1] for v in mine})), "; ".join(sorted({v[2] for v in mine})))

    # Conflations. A strong signal (several ORCIDs; OpenAlex disagrees) or
    # two soft ones (name clash and fragmented coauthors) make a proposal;
    # a single soft signal is only noted in diagnostics (include_weak to
    # propose those too).
    for rid, r in d.iterrows():
        signals, ev = [], []
        if r.n_orcids > 1:
            signals.append("several_orcids")
            ev.append(f"ORCIDs {r.orcids}")
        if r.name_clash:
            signals.append("name_clash")
            ev.append(f"first names {r.first_name_variants}")
        if r.pre_pubs_small >= 10 and r.largest_component_share is not None and r.largest_component_share < 0.6:
            signals.append("fragmented_coauthors")
            ev.append(f"largest coauthor group holds {r.largest_component_share:.0%} of "
                      f"{r.pre_pubs_small} papers ({r.n_components} groups)")
        if oa and r.orcids:
            o = str(r.orcids).split(";")[0]
            c = oa.get(o) or {}
            dim = int(n_pubs.get(rid, 0) or 0)
            if c.get("oa_pre") is not None:
                ratio = dim / c["oa_pre"] if c["oa_pre"] else None
                if (ratio and ratio > 2) or (c["oa_pre"] == 0 and dim >= 3):
                    signals.append("openalex_count")
                    ev.append(f"Dimensions {dim} pre-period works vs OpenAlex {c['oa_pre']} for ORCID {o}"
                              f" ({c.get('oa_name')})")
                oa_first = (_first_tokens(c.get("oa_name") or "") or [""])[0]
                if oa_first and r["first"] and not _compatible(oa_first, r["first"]):
                    signals.append("openalex_name")
                    ev.append(f"ORCID {o} belongs to {c.get('oa_name')} in OpenAlex")
        if not signals:
            continue
        strong = {"several_orcids", "openalex_count", "openalex_name"} & set(signals)
        strength = "strong" if strong else "moderate" if len(signals) >= 2 else "weak"
        if strength == "weak" and not include_weak:
            continue
        add(rid, "exclude", "", "possible conflated profile: " + ", ".join(signals),
            strength, "+".join(signals), "; ".join(ev))
    out = pd.DataFrame(rows, columns=PROPOSAL_COLUMNS[:-3])
    for c in PROPOSAL_COLUMNS[-3:]:
        out[c] = ""
    if len(out):
        arm_order = {"treated": 0, "coauthor": 1, "control": 2}
        out = out.assign(_s=out.strength.map({"strong": 0, "moderate": 1, "weak": 2}), _a=out.arm.map(arm_order).fillna(3))
        out = out.sort_values(["_a", "_s", "action", "researcher_id"]).drop(columns=["_s", "_a"])
    return out.reset_index(drop=True)


# --- 4. accepting reviewed rows ---------------------------------------------------

def accept(proposals: pd.DataFrame, identity: pd.DataFrame | None) -> tuple[pd.DataFrame, dict]:
    """Identity rows after adding proposals marked ``accept``. Accepted rows
    need a reviewer; ``action`` / ``target`` as edited by the reviewer are
    used. Returns (new identity table, report)."""
    p = proposals.fillna("").astype(str)
    p["decision"] = p.decision.str.strip().str.lower()
    bad = sorted(set(p.decision) - set(DECISIONS) - {""})
    if bad:
        raise ValueError(f"decision must be one of {DECISIONS} or blank; found {bad}")
    acc = p[p.decision == "accept"]
    no_rev = acc[acc.reviewer.str.strip() == ""]
    if len(no_rev):
        raise ValueError(f"accepted rows need a reviewer: {sorted(no_rev.researcher_id)}")
    cur = identity.fillna("").astype(str) if identity is not None else pd.DataFrame(
        columns=["researcher_id", "action", "target", "reason"])
    key = set(zip(cur.researcher_id, cur.action, cur.target))
    new = acc[[(r, a, t) not in key for r, a, t in zip(acc.researcher_id, acc.action, acc.target)]]
    new = new.assign(reason=new.reason + " [audit; reviewed by " + new.reviewer.str.strip() + "]"
                     + new.notes.where(new.notes.str.strip() == "", " " + new.notes))
    cols = list(dict.fromkeys(["researcher_id", "action", "target", "reason", *cur.columns]))
    out = pd.concat([cur, new[["researcher_id", "action", "target", "reason"]]], ignore_index=True)
    report = {"accepted": len(acc), "added": len(new), "already_present": int(len(acc) - len(new)),
              "rejected": int((p.decision == "reject").sum()), "pending": int((p.decision == "").sum())}
    return out.reindex(columns=cols).fillna(""), report

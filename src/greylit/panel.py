"""Author-year panel from Dimensions publication histories.

Turns the raw JSONL written by ``greylit dimensions pull`` (treated and
control histories) into four analysis tables, keyed by Dimensions
researcher ID:

``pubs``
    One row per publication: year, best-available date, doc type, preprint
    flag, venue, citations, author count, FoR codes, AI flags, funders.
``authorships``
    ``pub_id, researcher_id, position`` for every author with a researcher ID.
``panel``
    Balanced researcher x year (zeros filled) for the study researchers:
    publication counts (all / excluding preprints / AI), citations,
    coauthor freshness and persistence, funder-linked papers.
``fields``
    Long researcher x year x FoR-division counts, the input to topic-mix
    matching and the topic-drift metric.

**AI classification.** ``is_ai_for``: a FoR code in ``AI_FOR`` (4602
Artificial Intelligence, 4611 Machine Learning). ``is_ai_title``: an
AI phrase in the title, or an upper-case "AI" in a title without
avian-influenza cues (in infectious-disease venues "AI" often means avian
influenza). ``is_ai`` (the main measure, behind ``n_ai`` and ``ai_share``)
is the title flag: a hand check of control papers found the field-code-only
flag mostly classical AI (logic, Bayesian networks, planning) or noise,
since Dimensions assigns FoR codes with a classifier. ``is_ai_any`` (either
flag) and ``is_ai_for`` are robustness measures. ``is_ml_method`` flags
applied machine-learning methods (random forests, SVMs, gradient
boosting, ...) separately; it is not part of the AI measure.

**Coauthor freshness / persistence** (Boekhout et al. 2025): for each
researcher-year, coauthors on that year's papers (papers with at most
``max_team`` authors) are *new* if never seen with this researcher in any
earlier year of the data, and *repeat* if they share at least
``persist_min`` papers with the researcher in the preceding
``persist_window`` years. The data start in 2016, so freshness is
left-censored: early years overstate "new". Use years from 2018 on, or
condition on it.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

import pandas as pd

from greylit.funding.grants import funder_key, funders_in_text

AI_FOR = frozenset({"4602", "4611"})
_AI_TITLE = re.compile(
    r"\b(artificial intelligence|machine[- ]learning|deep[- ]learning|neural networks?|"
    r"large language models?|language models?|llms?|gpt-?\d*|chatgpt|foundation models?|generative ai|"
    r"transformers? model|reinforcement learning|computer vision|natural language processing)\b",
    re.IGNORECASE)
# v2 additions (checked by hand on treated titles: ~58/60 precise). Left out
# on purpose: "online/active learning" (remote and classroom teaching in the
# medical-ethics venues), bare "diffusion model" (diffusion of innovations),
# "red teaming" (a biosecurity exercise long before AI), "predictive models"
# (statistical epidemiology).
_AI_TITLE_V2 = re.compile(
    r"\b((?:federated|representation|contrastive|continual|self-supervised|semi-supervised|unsupervised|"
    r"few-shot|zero-shot|multi-instance|multiple[- ]instance|metric|manifold|ensemble|"
    r"transfer|multi-task|imitation|bayesian deep|deep active) learning|"
    r"deep (?:\w+ ){0,2}(?:networks?|models?|clustering|prompt|generative|reinforcement)|"
    r"graph neural networks?|gnns?|convolutional (?:neural )?networks?|cnns?|recurrent neural|lstm|"
    r"(?:vision|graph|protein) transformers?|transformer-based|"
    r"generative (?:models?|adversarial|pre-?trained|design tools?)|gans?|variational autoencoders?|autoencoders?|"
    r"(?:denoising|latent|text-to-image|score-based) diffusion|diffusion (?:generative|probabilistic) models?|"
    r"alphafold\d?|rosettafold|esmfold|protein language|structure prediction networks?|"
    r"prompt (?:tuning|engineering)|in-context learning|fine-?tun(?:ing|ed) (?:\w+ ){0,3}models?|"
    r"chain[- ]of[- ]thought|speculative decoding|jailbreak\w*|mechanistic interpretability|ai alignment|"
    r"agentic|ai agents?|autonomous agents?|multi-agent (?:systems?|reinforcement)|"
    r"algorithmic (?:bias|fairness|decision[- ]making)|knowledge graph embeddings?|frontier (?:ai|models?))\b",
    re.IGNORECASE)
# v3 (hand check of control papers): bare "prompting" dropped (an ordinary
# verb, "prompting citizens to act"); "reinforcement learning" in a
# behavioural or neuroscience title is the psychological sense.
_PSYCH_RL = re.compile(r"\b(?:impaired|psychosis|schizophren\w*|depress\w*|anhedoni\w*|dopamin\w*|striat\w*|"
                       r"reward|behaviou?ral|f?mri|eeg|near-infrared|patients?|adolescents?|addiction)\b",
                       re.IGNORECASE)
# Applied machine-learning methods: a separate flag (``is_ml_method``), not
# part of the AI measure. These tools were in routine use (epidemiology,
# engineering, remote sensing) well before 2022, and using them is a
# different activity from AI research or building AI as a product.
_ML_METHOD = re.compile(
    r"\b(random forests?|gradient[- ]boost(?:ing|ed)(?: \w+)?|xgboost|lightgbm|catboost|adaboost|"
    r"support vector (?:machines?|regression|classif\w*)|k-nearest neighbou?rs?|naive bayes|"
    r"automl|automated machine learning|object detection|named[- ]entity recognition|"
    r"adversarial (?:attacks?|examples?|training|robustness)|learning algorithms?|"
    r"ensemble (?:classifiers?|models?|methods?)|boosted regression trees?)\b",
    re.IGNORECASE)
_ML_ACRONYM = re.compile(r"\b(?:SVMs?|ANNs?|ANFIS|KNN)\b")  # case-sensitive
AI_TITLE_VERSION = 3
# Biosecurity topic in the title: with the AI flag it defines AI-biosecurity
# work (``is_aixbio``), the paper type whose timing relative to the trigger
# dates the hypotheses turn on. Bare "pandemic" and "pathogen" are left out
# (COVID-era clinical and microbiology titles); they count only in the
# compound phrases below.
_BIOSEC_TITLE = re.compile(
    r"\b(bio-?security|bio-?safety|bio-?risks?|biological risks?|biothreats?|biological threats?|"
    r"bio-?weapons?|biological weapons?|biological warfare|bio-?terror\w*|bio-?defen[cs]e|"
    r"biological attacks?|catastrophic biolog\w*|dual[- ]use|"
    r"gain[- ]of[- ]function|potential pandemic pathogens?|pandemic pathogens?|pandemic risks?|"
    r"engineered (?:pandemics?|pathogens?)|(?:dna|nucleic acid|gene) synthesis screening|"
    r"synthesis screening|screening (?:of )?(?:synthetic )?(?:dna|nucleic acid)|"
    r"biological weapons convention|bwc|misuse of (?:biolog\w*|biotechnology))\b",
    re.IGNORECASE)
PREPRINT_TYPES = {"preprint"}


_BARE_AI = re.compile(r"\bAI\b")  # case-sensitive
_FLU = re.compile(r"influenza|avian|\bH\d{1,2}N\d{1,2}\b|\bH[579]\b|poultry|\bbirds?\b|\b[HL]PAI\b|"
                  r"chicken|duck|waterfowl|veterinar", re.IGNORECASE)


# Broad field groups over ANZSRC 2020 FoR divisions. Dimensions assigns FoR
# codes to each publication with a classifier (from title and abstract),
# so neighbouring divisions (31 biological vs 32 biomedical; 32 vs 42
# health) are noisy at the boundary; matching uses these groups instead.
FIELD_GROUPS = {
    "30": "life_biomed", "31": "life_biomed", "32": "life_biomed",
    "42": "health", "52": "health",
    "33": "phys_eng", "34": "phys_eng", "37": "phys_eng", "40": "phys_eng", "41": "phys_eng",
    "49": "phys_eng", "51": "phys_eng",
    "46": "computing",
    "35": "social_hum", "36": "social_hum", "38": "social_hum", "39": "social_hum", "43": "social_hum",
    "44": "social_hum", "45": "social_hum", "47": "social_hum", "48": "social_hum", "50": "social_hum",
}


def is_ai_title(title: str | None) -> bool:
    """An AI phrase in the title, or an upper-case "AI" in a title with no
    avian-influenza cues (where "AI" usually means avian influenza)."""
    if not title:
        return False
    hits = [m.group(0).lower() for rx in (_AI_TITLE, _AI_TITLE_V2) for m in rx.finditer(title)]
    if hits and all(h == "reinforcement learning" for h in hits) and _PSYCH_RL.search(title):
        hits = []
    return bool(hits or (_BARE_AI.search(title) and not _FLU.search(title)))


# Extra bio-security phrases counted only alongside an AI term (alone they
# are too broad: "drug misuse", "chem-bio" in chemistry teaching).
_AIXBIO_EXTRA = re.compile(
    r"\b(aix?bio|ai[- ]bio|bio[- ]ai|chem[- ]?bio|biological (?:misuse|capabilit\w*)|misuse|"
    r"weapons of mass destruction|wmds?|high[- ]consequence biolog\w*|biological design tools?|"
    r"synthetic nucleic acids?|non-?proliferation)\b",
    re.IGNORECASE)


def is_aixbio_title(title: str | None) -> bool:
    """AI-biosecurity work: the AI title flag plus a biosecurity phrase
    (or one of the AI-specific bio-risk phrases)."""
    return is_ai_title(title) and bool(_BIOSEC_TITLE.search(title) or _AIXBIO_EXTRA.search(title))


def is_biosec_title(title: str | None) -> bool:
    """A biosecurity topic phrase in the title (biosecurity, dual use,
    bioweapons, gain of function, synthesis screening, ...)."""
    return bool(title) and bool(_BIOSEC_TITLE.search(title))


def is_ml_method_title(title: str | None) -> bool:
    """A named applied machine-learning method in the title (random
    forests, gradient boosting, SVMs, object detection, ...)."""
    if not title:
        return False
    return bool(_ML_METHOD.search(title) or _ML_ACRONYM.search(title))


def for_codes(record: dict) -> list[str]:
    """FoR codes on a record (``category_for``): the leading digits of each
    category name ("4602 Artificial Intelligence" -> "4602")."""
    out = []
    for c in record.get("category_for") or []:
        name = c.get("name") if isinstance(c, dict) else str(c)
        m = re.match(r"\s*(\d{2,6})\b", name or "")
        if m:
            out.append(m.group(1))
    return sorted(set(out))


def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _float(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _author_orgs(record: dict) -> dict[str, str]:
    """{researcher id: first affiliation's GRID id} from ``authors``."""
    out = {}
    for a in record.get("authors") or []:
        if not isinstance(a, dict) or not a.get("researcher_id"):
            continue
        for aff in a.get("affiliations") or []:
            if isinstance(aff, dict) and aff.get("id"):
                out[a["researcher_id"]] = aff["id"]
                break
    return out


def _researchers(record: dict) -> list[str]:
    """Researcher IDs in author order where possible (``authors``), then any
    extra IDs from ``researchers``."""
    ids = [a.get("researcher_id") for a in record.get("authors") or [] if isinstance(a, dict)]
    ids += [x.get("id") for x in record.get("researchers") or [] if isinstance(x, dict)]
    return list(dict.fromkeys(i for i in ids if i))


def _date(record: dict) -> str | None:
    from greylit.dimensions.records import depad_date

    return depad_date(record.get("date_online")) or depad_date(record.get("date"))


def _funders(record: dict) -> list[str]:
    keys = set()
    for f in record.get("funders") or []:
        k = funder_key(f.get("name") if isinstance(f, dict) else f)
        if k:
            keys.add(k)
    for txt in (record.get("acknowledgements"), record.get("funding_section")):
        if isinstance(txt, list):
            txt = " ".join(str(t) for t in txt)
        keys.update(funders_in_text(txt))
    return sorted(keys)


def read_records(paths: Iterable[str | Path]) -> Iterable[dict]:
    """Records from one or more JSONL files (``.gz`` ok), deduplicated by ID."""
    import gzip

    seen = set()
    for p in paths:
        p = Path(p)
        opener = gzip.open if p.suffix == ".gz" else open
        with opener(p, "rt", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                r = json.loads(line)
                if r.get("id") in seen:
                    continue
                seen.add(r.get("id"))
                yield r


def build_pubs(records: Iterable[dict]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """``(pubs, authorships)`` from raw Dimensions records."""
    pubs, auth = [], []
    for r in records:
        pid = r.get("id")
        year = _int(r.get("year"))
        if not pid or year is None:
            continue
        codes = for_codes(r)
        ai_for = bool(AI_FOR & set(codes))
        ai_title = is_ai_title(r.get("title"))
        journal = r.get("journal") or {}
        rids = _researchers(r)
        n_authors = _int(r.get("authors_count")) or len(r.get("authors") or []) or len(rids)
        typ = (r.get("type") or "").lower()
        funders = _funders(r)
        pubs.append({
            "pub_id": pid, "year": year, "date": _date(r), "type": typ,
            "title": r.get("title"), "doi": r.get("doi"),
            "is_preprint": typ in PREPRINT_TYPES,
            "journal_id": journal.get("id") if isinstance(journal, dict) else None,
            "journal_title": journal.get("title") if isinstance(journal, dict) else None,
            "times_cited": _int(r.get("times_cited")) or 0,
            "rcr": _float(r.get("relative_citation_ratio")),
            "n_authors": n_authors, "n_refs": len(r.get("reference_ids") or []),
            "has_for": bool(codes), "for_codes": "; ".join(codes),
            "for_divisions": "; ".join(sorted({c[:2] for c in codes})),
            # main AI measure = title flag; field codes (classifier-assigned)
            # are the robustness check, alone and as "either"
            "is_ai_for": ai_for, "is_ai_title": ai_title, "is_ai": ai_title, "is_ai_any": ai_for or ai_title,
            "is_ml_method": is_ml_method_title(r.get("title")),
            "is_biosec": is_biosec_title(r.get("title")),
            "is_aixbio": ai_title and is_aixbio_title(r.get("title")),
            "funders": "; ".join(funders), "cg_funded": "coefficient_giving" in funders,
            "network_funded": bool(funders),
        })
        orgs = _author_orgs(r)
        for pos, rid in enumerate(rids):
            auth.append({"pub_id": pid, "researcher_id": rid, "position": pos, "org_id": orgs.get(rid)})
    pubs_df = pd.DataFrame(pubs)
    if "rcr" in pubs_df:
        pubs_df["rcr"] = pd.to_numeric(pubs_df.rcr, errors="coerce").astype(float)
    pubs_df = assign_versions(pubs_df)
    return pubs_df, pd.DataFrame(auth, columns=["pub_id", "researcher_id", "position", "org_id"])


def _title_key(t) -> str | None:
    """Normalised title for version matching, or None when too short or
    generic to identify a work ("Introduction", "Yellow fever")."""
    if not isinstance(t, str):
        return None
    k = re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()
    k = re.sub(r"^(addendum|erratum|correction|author correction|publisher correction|retraction)( to)? ", "", k)
    return k if len(k) >= 25 and len(k.split()) >= 4 else None


def assign_versions(pubs: pd.DataFrame, *, max_gap: int = 2) -> pd.DataFrame:
    """Add ``work_id``: records sharing a normalised title within
    ``max_gap`` years (a preprint and its journal or proceedings version,
    the same editorial in several journals, a correction) get the ID of
    the earliest record, which dates the work by first availability.
    Records without a usable title are their own work."""
    out = pubs.copy()
    out["work_id"] = out["pub_id"]
    if "title" not in out or out.empty:
        return out
    key = out["title"].map(_title_key)
    has = key.notna()
    sub = out.loc[has, ["pub_id", "year"]].assign(key=key[has]).sort_values(["key", "year", "pub_id"])
    work, cur_key, cur_id, cur_year = {}, None, None, None
    for pid, year, k in zip(sub.pub_id, sub.year, sub.key):
        if k != cur_key or year - cur_year > max_gap:
            cur_key, cur_id, cur_year = k, pid, year
        work[pid] = cur_id
    out.loc[has, "work_id"] = out.loc[has, "pub_id"].map(work)
    return out


def collapse_versions(pubs: pd.DataFrame, authorships: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Works instead of records: one row per ``work_id`` (earliest year,
    flags true if any version has them, highest citation count, all FoR
    codes) and authorships mapped to works without duplicates. Without a
    ``work_id`` column, returns the inputs unchanged."""
    if "work_id" not in pubs or (pubs.work_id == pubs.pub_id).all():
        return pubs, authorships
    flags = [c for c in ("is_ai", "is_ai_for", "is_ai_title", "is_ai_any", "is_ml_method", "is_biosec", "is_aixbio",
                         "is_aixbio_threat", "is_aixbio_defence", "has_for",
                         "cg_funded", "network_funded")
             if c in pubs]
    keep = ["year", "times_cited", "n_authors", "is_preprint", *flags]
    if "rcr" in pubs:
        keep.append("rcr")
    if "for_divisions" in pubs:
        keep.append("for_divisions")
    size = pubs.groupby("work_id").pub_id.transform("size")
    single = pubs.loc[size == 1, ["work_id", *keep]].assign(n_versions=1)
    multi = pubs[size > 1]
    g = multi.groupby("work_id")
    agg = g.agg(year=("year", "min"), times_cited=("times_cited", "max"), n_authors=("n_authors", "max"),
                n_versions=("pub_id", "size"), **{f: (f, "any") for f in flags})
    agg["is_preprint"] = g.is_preprint.all()          # preprint only, never published
    if "rcr" in pubs:
        agg["rcr"] = g.rcr.max()                      # the published version carries it, if any
    if "for_divisions" in pubs:
        agg["for_divisions"] = g.for_divisions.agg(
            lambda s: "; ".join(sorted({d for v in s.dropna() for d in str(v).split("; ") if d})))
    works = pd.concat([single, agg.reset_index()], ignore_index=True).rename(columns={"work_id": "pub_id"})
    a = authorships.merge(pubs[["pub_id", "work_id"]], on="pub_id")
    a = (a.drop(columns="pub_id").rename(columns={"work_id": "pub_id"})
         .sort_values("org_id", na_position="last", kind="stable").drop_duplicates(["pub_id", "researcher_id"]))
    return works, a[authorships.columns]


def build_panel(pubs: pd.DataFrame, authorships: pd.DataFrame, researchers: Iterable[str], *,
                years: tuple[int, int] = (2016, 2025), max_team: int = 50, persist_min: int = 3,
                persist_window: int = 5) -> pd.DataFrame:
    """Balanced researcher x year panel for ``researchers``. Versions of
    the same work (see ``assign_versions``) count once, in the year the
    work first appeared; ``n_records`` keeps the raw record count."""
    study = set(researchers)
    y0, y1 = years
    raw = authorships[authorships.researcher_id.isin(study)].merge(pubs[["pub_id", "year"]], on="pub_id")
    n_records = raw[(raw.year >= y0) & (raw.year <= y1)].groupby(["researcher_id", "year"]).size()
    pubs, authorships = collapse_versions(pubs, authorships)
    a = authorships[authorships.researcher_id.isin(study)].merge(pubs, on="pub_id")
    a = a[(a.year >= y0) & (a.year <= y1)]
    g = a.groupby(["researcher_id", "year"])
    agg = pd.DataFrame({
        "n_pubs": g.size(),
        "n_records": n_records,
        "n_preprints": g.is_preprint.sum(),
        "n_ai": g.is_ai.sum(), "n_ai_for": g.is_ai_for.sum(), "n_ai_title": g.is_ai_title.sum(),
        **({"n_ai_any": g.is_ai_any.sum()} if "is_ai_any" in a else {}),
        **({"n_ml_method": g.is_ml_method.sum()} if "is_ml_method" in a else {}),
        **({"n_biosec": g.is_biosec.sum(), "n_aixbio": g.is_aixbio.sum()} if "is_aixbio" in a else {}),
        **({"n_aixbio_threat": g.is_aixbio_threat.sum(), "n_aixbio_defence": g.is_aixbio_defence.sum()}
           if "is_aixbio_threat" in a else {}),
        "n_with_for": g.has_for.sum(),
        "citations": g.times_cited.sum(),
        "n_cg_funded": g.cg_funded.sum(), "n_network_funded": g.network_funded.sum(),
    })
    fresh = _freshness(authorships, pubs, study, max_team, persist_min, persist_window)
    idx = pd.MultiIndex.from_product([sorted(study), range(y0, y1 + 1)], names=["researcher_id", "year"])
    panel = agg.reindex(idx).join(fresh.reindex(idx)).fillna(0)
    panel = panel.astype(int)
    if "rcr" in a:
        has = a[a.rcr.notna()].groupby(["researcher_id", "year"])
        panel["n_with_rcr"] = has.size().reindex(idx).fillna(0).astype(int)
        panel["rcr_sum"] = has.rcr.sum().reindex(idx).fillna(0.0)
    panel = panel.reset_index()
    panel.insert(panel.columns.get_loc("n_preprints"), "n_pubs_nopreprint", panel.n_pubs - panel.n_preprints)
    panel["ai_share"] = (panel.n_ai / panel.n_pubs).where(panel.n_pubs > 0)
    return panel


def _freshness(authorships, pubs, study, max_team, persist_min, persist_window) -> pd.DataFrame:
    small = pubs.loc[pubs.n_authors <= max_team, ["pub_id", "year"]]
    a = authorships.merge(small, on="pub_id")
    by_pub = a.groupby("pub_id").researcher_id.apply(list).to_dict()
    year_of = dict(zip(small.pub_id, small.year))
    # researcher -> year -> Counter of coauthors
    joint: dict[str, dict[int, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    for pid, rids in by_pub.items():
        y = year_of[pid]
        for r in rids:
            if r in study:
                for o in rids:
                    if o != r:
                        joint[r][y][o] += 1
    rows = []
    for r, years in joint.items():
        seen: set[str] = set()
        for y in sorted(years):
            co = years[y]
            prior = defaultdict(int)
            for py in range(y - persist_window, y):
                for o, n in years.get(py, {}).items():
                    prior[o] += n
            rows.append({"researcher_id": r, "year": y, "n_coauthors": len(co),
                         "n_new_coauthors": sum(1 for o in co if o not in seen),
                         "n_repeat_coauthors": sum(1 for o in co if prior.get(o, 0) >= persist_min)})
            seen |= set(co)
    cols = ["n_coauthors", "n_new_coauthors", "n_repeat_coauthors"]
    if not rows:
        return pd.DataFrame(columns=cols, index=pd.MultiIndex.from_tuples([], names=["researcher_id", "year"]))
    return pd.DataFrame(rows).set_index(["researcher_id", "year"])[cols]


def build_fields(pubs: pd.DataFrame, authorships: pd.DataFrame, researchers: Iterable[str]) -> pd.DataFrame:
    """Long ``researcher_id, year, division, n`` (FoR 2-digit divisions;
    a paper with k divisions counts 1/k to each, so rows sum to papers
    with codes)."""
    study = set(researchers)
    pubs, authorships = collapse_versions(pubs, authorships)
    p = pubs.loc[pubs.has_for, ["pub_id", "year", "for_divisions"]].copy()
    p["division"] = p.for_divisions.str.split("; ")
    p["w"] = 1 / p.division.str.len()
    p = p.explode("division")
    a = authorships[authorships.researcher_id.isin(study)].merge(p, on="pub_id")
    out = a.groupby(["researcher_id", "year", "division"]).w.sum().rename("n").reset_index()
    return out


def researcher_covariates(panel: pd.DataFrame, fields: pd.DataFrame, *, pre: tuple[int, int] = (2016, 2021),
                          pubs: pd.DataFrame | None = None, authorships: pd.DataFrame | None = None
                          ) -> pd.DataFrame:
    """Per researcher, pre-period characteristics for matching: output,
    AI share, preprint share, citations per paper, coauthors per year,
    funder-linked papers, first year seen in the data, and the dominant FoR
    division (plus its share of the researcher's coded papers).

    Career stage proper (first publication year) comes from the Dimensions
    researcher profile, which the histories don't carry; join it on
    ``researcher_id``."""
    a, b = pre
    pp = panel[(panel.year >= a) & (panel.year <= b)]
    g = pp.groupby("researcher_id")
    out = pd.DataFrame({
        "n_pubs_pre": g.n_pubs.sum(),
        "pubs_per_year_pre": g.n_pubs.sum() / (b - a + 1),
        "n_ai_pre": g.n_ai.sum(),
        "n_preprints_pre": g.n_preprints.sum(),
        "citations_pre": g.citations.sum(),
        "coauthors_per_year_pre": g.n_coauthors.mean(),
        "n_network_funded_pre": g.n_network_funded.sum(),
        "n_cg_funded_pre": g.n_cg_funded.sum(),
    })
    if "n_aixbio" in pp:
        out["n_aixbio_pre"] = g.n_aixbio.sum()
    if "rcr_sum" in pp:
        # field-normalised impact: mean Relative Citation Ratio (NIH iCite;
        # 1.0 = field average, field from the co-citation network, not FoR)
        # over pre-period works that have one (PubMed-indexed only)
        out["n_with_rcr_pre"] = g.n_with_rcr.sum()
        n_rcr = out.n_with_rcr_pre.where(out.n_with_rcr_pre > 0).astype(float)
        out["rcr_mean_pre"] = g.rcr_sum.sum().astype(float) / n_rcr
    out["ai_share_pre"] = (out.n_ai_pre / out.n_pubs_pre).where(out.n_pubs_pre > 0)
    # AI share in the last two pre-period years: a trajectory, not just a
    # level, for matching robustness (missing when no works in those years)
    late = pp[pp.year >= b - 1].groupby("researcher_id")[["n_ai", "n_pubs"]].sum()
    out["n_pubs_late_pre"] = late.n_pubs.reindex(out.index).fillna(0).astype(int)
    out["ai_share_late_pre"] = (late.n_ai / late.n_pubs).where(late.n_pubs > 0).reindex(out.index)
    # robustness measures: field-code flag alone, either flag, applied ML methods
    for col, name in (("n_ai_for", "ai_for_share_pre"), ("n_ai_any", "ai_any_share_pre"),
                      ("n_ml_method", "ml_method_share_pre"), ("n_biosec", "biosec_share_pre")):
        if col in pp:
            out[name] = (g[col].sum() / out.n_pubs_pre).where(out.n_pubs_pre > 0)
    out["preprint_share_pre"] = (out.n_preprints_pre / out.n_pubs_pre).where(out.n_pubs_pre > 0)
    out["cites_per_paper_pre"] = (out.citations_pre / out.n_pubs_pre).where(out.n_pubs_pre > 0)
    if "n_with_rcr_pre" in out:
        out["rcr_coverage_pre"] = (out.n_with_rcr_pre / out.n_pubs_pre).where(out.n_pubs_pre > 0)
    active = panel[panel.n_pubs > 0].groupby("researcher_id").year
    out["first_year_in_data"] = active.min()
    out["last_year_in_data"] = active.max()
    f = fields[(fields.year >= a) & (fields.year <= b)].groupby(["researcher_id", "division"]).n.sum()
    if len(f):
        tot = f.groupby(level=0).sum()
        top = f.sort_values(ascending=False).groupby(level=0).head(1).reset_index(level=1)
        out["top_division_pre"] = top.division
        out["top_division_share_pre"] = top.n / tot
        fg = f.rename(index=lambda d: FIELD_GROUPS.get(str(d), "other"), level=1).groupby(level=[0, 1]).sum()
        topg = fg.sort_values(ascending=False).groupby(level=0).head(1).reset_index(level=1)
        out["field_group_pre"] = topg.division
        out["field_group_share_pre"] = topg.n / tot
    else:
        for c in ("top_division_pre", "top_division_share_pre", "field_group_pre", "field_group_share_pre"):
            out[c] = None
    if pubs is not None and authorships is not None and "org_id" in authorships:
        x = authorships[authorships.researcher_id.isin(out.index) & authorships.org_id.notna()]
        x = x.merge(pubs.loc[(pubs.year >= a) & (pubs.year <= b), ["pub_id"]], on="pub_id")
        modal = x.groupby(["researcher_id", "org_id"]).size().sort_values(ascending=False)
        out["org_pre"] = modal.groupby(level=0).head(1).reset_index(level=1).org_id
    return out.reset_index()


def add_profiles(researchers: pd.DataFrame, profiles: Iterable[dict] = (), orgs: Iterable[dict] = (), *,
                 ref_year: int = 2021) -> pd.DataFrame:
    """Join Dimensions researcher profiles (``first_publication_year`` ->
    ``career_age``, years since first publication at ``ref_year``) and
    organisation records (``types``, ``country_name``) for each
    researcher's modal pre-period organisation (``org_pre``)."""
    out = researchers.copy()
    prof = pd.DataFrame([{"researcher_id": p.get("id"), "first_publication_year": _int(p.get("first_publication_year"))}
                         for p in profiles], columns=["researcher_id", "first_publication_year"])
    out = out.merge(prof, on="researcher_id", how="left")
    out["career_age"] = ref_year - out.first_publication_year
    org = pd.DataFrame([{"org_pre": o.get("id"),
                         "org_pre_type": "; ".join(o.get("types") or []) or None,
                         "org_pre_name": o.get("name"), "org_pre_country": o.get("country_name")}
                        for o in orgs], columns=["org_pre", "org_pre_type", "org_pre_name", "org_pre_country"])
    if "org_pre" in out:
        out = out.merge(org, on="org_pre", how="left")
    return out


def apply_stance(pubs: pd.DataFrame, codes: pd.DataFrame) -> pd.DataFrame:
    """Add ``is_aixbio_threat`` / ``is_aixbio_defence`` from reviewed
    stance codes (``greylit.stance``; ``pub_id, code``). ``both`` counts
    in each. Records without a code are neither; a work counts if any of
    its versions does."""
    c = dict(zip(codes.pub_id.astype(str), codes.code.astype(str)))
    code = pubs.pub_id.astype(str).map(c)
    return pubs.assign(is_aixbio_threat=code.isin(["threat", "both"]),
                       is_aixbio_defence=code.isin(["defence", "both"]))


IDENTITY_ACTIONS = ("merge", "exclude", "flag")


def read_identity(path: str | Path) -> pd.DataFrame:
    """Identity corrections: CSV with ``researcher_id, action, target,
    reason``. ``merge`` folds a split ID into ``target`` (the canonical
    ID); ``exclude`` drops an ID from the study arms (a conflated profile
    mixing several people); ``flag`` sets a boolean researcher column named
    by ``target`` (e.g. ``trigger_author``) for design-level rules."""
    df = pd.read_csv(path, dtype=str).fillna("")
    missing = {"researcher_id", "action", "target"} - set(df.columns)
    if missing:
        raise ValueError(f"identity file needs columns {sorted(missing)}")
    bad = set(df.action) - set(IDENTITY_ACTIONS)
    if bad:
        raise ValueError(f"unknown identity actions {sorted(bad)}; use {IDENTITY_ACTIONS}")
    if (df.action.isin(["merge", "flag"]) & (df.target == "")).any():
        raise ValueError("merge and flag rows need a target")
    return df


def apply_identity(authorships: pd.DataFrame, arms: pd.DataFrame, identity: pd.DataFrame
                   ) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, set[str]]]:
    """Apply identity corrections before the panel is built. Returns
    ``(authorships, arms, flags)``: merged IDs rewritten to their target in
    both tables (one authorship per paper and person, affiliation-bearing
    rows kept), excluded IDs removed from ``arms`` (``id, arm``), and
    ``{flag column: researcher IDs}``."""
    merge = identity[identity.action == "merge"]
    canon = dict(zip(merge.researcher_id, merge.target))
    a = authorships.copy()
    if canon:
        a["researcher_id"] = a.researcher_id.replace(canon)
        if "org_id" in a:
            a = a.sort_values("org_id", na_position="last", kind="stable")
        a = a.drop_duplicates(["pub_id", "researcher_id"]).sort_index()
    ar = arms.copy()
    ar["id"] = ar["id"].replace(canon)
    ar = ar.drop_duplicates("id")
    ar = ar[~ar["id"].isin(set(identity.loc[identity.action == "exclude", "researcher_id"]))]
    flags: dict[str, set[str]] = {}
    for rid, col in identity.loc[identity.action == "flag", ["researcher_id", "target"]].values:
        flags.setdefault(col, set()).add(canon.get(rid, rid))
    return a, ar, flags


def career_status(researchers: pd.DataFrame, *, min_pubs: int = 3, pre_end: int = 2021) -> pd.Series:
    """Classify each researcher by pre-period presence, applied identically
    to every arm:

    - ``incumbent``: at least ``min_pubs`` pre-period publications (main
      matched comparison);
    - ``thin``: 1 to ``min_pubs - 1`` (robustness sample);
    - ``entrant``: none, first seen after ``pre_end`` (field entry: the
      infusion of new researchers, analysed separately);
    - ``possible_id_split``: no pre-period publications in the histories
      but a Dimensions profile whose first publication predates the
      period - the history is probably split across researcher IDs and
      needs checking, not classifying;
    - ``inactive``: no publications at all in the data.
    """
    n = researchers.n_pubs_pre.fillna(0)
    status = pd.Series("entrant", index=researchers.index)
    status[n >= 1] = "thin"
    status[n >= min_pubs] = "incumbent"
    status[researchers.first_year_in_data.isna()] = "inactive"
    if "first_publication_year" in researchers:
        fpy = researchers.first_publication_year
        status[(n == 0) & fpy.notna() & (fpy <= pre_end)] = "possible_id_split"
    return status


def write_panel(out_dir: str | Path, pubs, authorships, panel, fields, meta: dict,
                researchers: pd.DataFrame | None = None) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, df in (("pubs", pubs), ("authorships", authorships)):
        try:
            df.to_parquet(out / f"{name}.parquet", index=False)
        except ImportError:  # no parquet engine installed: compressed CSV instead
            df.to_csv(out / f"{name}.csv.gz", index=False)
    panel.to_csv(out / "panel.csv", index=False)
    fields.to_csv(out / "fields.csv", index=False)
    if researchers is not None:
        researchers.to_csv(out / "researchers.csv", index=False)
    (out / "panel_meta.json").write_text(json.dumps(meta, indent=2, default=str), encoding="utf-8")

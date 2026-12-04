"""Tests for greylit.dimensions against a fake Dimensions API (no network)."""

import json
import re

import pandas as pd
import pytest

from greylit.corpus import CorpusBuilder, DocType
from greylit.dimensions import (
    DimensionsClient,
    DimensionsError,
    check_researchers,
    depad_date,
    find_key,
    from_dimensions_api,
    record_to_document,
    run_pulls,
    where_doi_in,
    where_researchers_in,
)

KEY = "test-key-not-real"


def pub(i, **kw):
    return {"id": f"pub.{1000 + i}", "title": f"Paper {i}", "year": 2023, "type": "article",
            "doi": f"10.1000/p{i}", **kw}


class FakeDimensions:
    """Implements /api/auth and /api/dsl/v2 enough to exercise the client."""

    def __init__(self, pubs=(), hyper=(), fail_first=0, expire_after=None, researchers=None):
        self.pubs = list(pubs)
        self.hyper = {p["id"]: p for p in hyper}  # only retrievable one at a time
        self.fail_first = fail_first
        self.expire_after = expire_after
        self.researchers = researchers or {}
        self.calls = []
        self.tokens = 0
        self.dsl_since_login = 0

    def __call__(self, method, url, headers, body):
        self.calls.append((url, body))
        if url.endswith("/api/auth"):
            if body != {"key": KEY}:
                return 403, {"error": "bad key"}
            self.tokens += 1
            self.dsl_since_login = 0
            return 200, {"token": f"tok{self.tokens}"}
        assert url.endswith("/api/dsl/v2")
        if headers.get("Authorization") != f"JWT tok{self.tokens}":
            return 401, None
        self.dsl_since_login += 1
        if self.expire_after and self.dsl_since_login > self.expire_after:
            return 401, None
        if self.fail_first:
            self.fail_first -= 1
            return 429, None
        if "syntax error" in body:
            return 200, {"errors": {"query": {"header": "Semantic errors found"}}}
        if body.startswith("search researchers"):
            ids = re.findall(r'"(ur\.[^"]+)"', body)
            return 200, {"researchers": [{"id": i, **self.researchers.get(i, {"obsolete": 0})} for i in ids]}
        m = re.search(r'where id = "(pub\.\d+)"', body)
        if m:
            return 200, {"publications": [self.hyper[m.group(1)]] if m.group(1) in self.hyper else []}
        # documented defaults: limit 20 skip 0
        limit = int(m.group(1)) if (m := re.search(r"limit (\d+)", body)) else 20
        skip = int(m.group(1)) if (m := re.search(r"skip (\d+)", body)) else 0
        sel = self.pubs
        dois = re.findall(r'"(10\.[^"]+)"', body)
        if "doi in" in body:
            sel = [p for p in sel if p["doi"] in dois]
        out = {"publications": sel[skip:skip + limit], "_stats": {"total_count": len(sel) + len(self.hyper)}}
        if skip == 0 and self.hyper:
            out["_warnings"] = [f"Records too large and removed: {', '.join(self.hyper)}"]
        return 200, out


def client(fake, **kw):
    return DimensionsClient(KEY, "https://app.dimensions.ai", transport=fake, min_interval=0,
                            sleep=lambda s: None, **kw)


def test_auth_flow_and_key_never_shown():
    fake = FakeDimensions([pub(1)])
    c = client(fake)
    assert c.query("search publications return publications")["publications"][0]["id"] == "pub.1001"
    assert fake.calls[0][0].endswith("/api/auth") and fake.calls[0][1] == {"key": KEY}
    assert KEY not in repr(c)


def test_bad_key_and_dsl_errors():
    fake = FakeDimensions()
    with pytest.raises(DimensionsError, match="authentication failed"):
        DimensionsClient("wrong", transport=fake, min_interval=0, sleep=lambda s: None).query("x")
    with pytest.raises(DimensionsError, match="DSL error"):
        client(fake).query("syntax error here")


def test_reauth_on_401_and_after_ttl():
    fake = FakeDimensions([pub(1)], expire_after=1)
    c = client(fake)
    c.query("search publications return publications limit 1 skip 0")
    c.query("search publications return publications limit 1 skip 0")  # 401 -> logs in again
    assert fake.tokens == 2
    now = [0.0]
    fake2 = FakeDimensions([pub(1)])
    c2 = DimensionsClient(KEY, transport=fake2, min_interval=0, sleep=lambda s: None, clock=lambda: now[0])
    c2.query("search publications return publications limit 1 skip 0")
    now[0] += 101 * 60  # past the refresh point
    c2.query("search publications return publications limit 1 skip 1")
    assert fake2.tokens == 2


def test_retries_429_and_paces_requests():
    fake = FakeDimensions([pub(1)], fail_first=2)
    slept = []
    now = [0.0]

    def sleep(s):
        slept.append(s)
        now[0] += s

    c = DimensionsClient(KEY, transport=fake, sleep=sleep, clock=lambda: now[0])
    c.query("search publications return publications limit 5 skip 0")
    assert any(s >= 2.0 for s in slept)  # backoff
    assert c.min_interval >= 2.0  # 30/minute documented limit


def test_query_all_pages_and_recovers_hyperauthored_records():
    big = pub(99, title="Consortium paper")
    fake = FakeDimensions([pub(i) for i in range(5)], hyper=[big])
    recs = list(client(fake).query_all("where year = 2023", page_size=2))
    assert [r["id"] for r in recs] == [f"pub.{1000 + i}" for i in range(5)] + ["pub.1099"]


def test_cache_makes_pulls_resumable(tmp_path):
    fake = FakeDimensions([pub(i) for i in range(3)])
    list(client(fake, cache_dir=tmp_path).query_all("where year = 2023", page_size=2))
    n = len(fake.calls)
    list(client(fake, cache_dir=tmp_path).query_all("where year = 2023", page_size=2))
    assert len(fake.calls) == n  # nothing re-requested, not even a login
    assert KEY not in "".join(p.read_text() for p in tmp_path.iterdir())


def test_find_key(monkeypatch, tmp_path):
    monkeypatch.delenv("DIMENSIONS_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(DimensionsError, match="No Dimensions API key"):
        find_key()
    (tmp_path / ".dimensions").mkdir()
    (tmp_path / ".dimensions" / "dsl.ini").write_text("[instance.live]\nurl=https://x.dimensions.ai\nkey=ini-key\n")
    assert find_key() == ("ini-key", "https://x.dimensions.ai")
    monkeypatch.setenv("DIMENSIONS_KEY", "env-key")
    assert find_key()[0] == "env-key"


def test_where_builders_batch():
    assert len(where_doi_in([f"10.1/{i}" for i in range(450)])) == 3
    w = where_researchers_in(["ur.1", "ur.2"], years=(2016, 2025))
    assert w == ['where researchers.id in ["ur.1", "ur.2"] and year in [2016:2025]']


@pytest.mark.parametrize("raw,expected", [
    ("2018-01-01", "2018"), ("2018-05-01", "2018-05"), ("2018-05-17", "2018-05-17"), (None, None), ("2018", "2018"),
])
def test_depad_date(raw, expected):
    assert depad_date(raw) == expected


def test_record_to_document():
    r = pub(1, type="article", date="2023-06-01", date_online="2023-05-17", journal={"title": "J Toys"},
            authors=[{"first_name": "Ada", "last_name": "Alpha", "researcher_id": "ur.111", "orcid": "['0000-0001-2345-6789']",
                      "affiliations": [{"name": "Toy Center for Biosecurity", "id": "grid.1"}]},
                     {"first_name": "Bo", "last_name": "Beta", "orcid": ["0000-0002-0000-0001"]},
                     {"first_name": "Cy", "last_name": "Gamma"}],
            funders=[{"name": "Open Philanthropy", "id": "grid.9"}], supporting_grant_ids=["grant.1"],
            acknowledgements="Thanks to X.", funding_section="Funded by Open Philanthropy.")
    d = record_to_document(r)
    assert d.authors == ["Ada Alpha", "Bo Beta", "Cy Gamma"]
    assert d.author_ids == [{"dimensions": "ur.111", "orcid": "0000-0001-2345-6789"},
                            {"orcid": "0000-0002-0000-0001"}, {}]
    two = record_to_document(pub(3, authors=[{"first_name": "A", "last_name": "S",
                                               "orcid": ["0000-0002-3283-7118", "0000-0001-5127-8203"]}]))
    assert two.author_ids == [{"orcid": "0000-0001-5127-8203|0000-0002-3283-7118"}]
    assert d.date == "2023-05-17" and d.doc_type == DocType.JOURNAL and d.venue == "J Toys"
    assert d.affiliations == ["Toy Center for Biosecurity"] and d.funders == ["Open Philanthropy"]
    assert d.grant_ids == ["grant.1"] and "Funded by" in d.acknowledgments
    pre = record_to_document(pub(2, type="article", doi="10.1101/2020.01.01.000001"))
    assert pre.doc_type == DocType.PREPRINT


def test_run_pulls_and_corpus_adapter(tmp_path):
    fake = FakeDimensions([pub(i, authors=[{"first_name": "A", "last_name": f"Author{i}", "researcher_id": f"ur.{i}"}])
                           for i in range(4)])
    cfg = {"output": str(tmp_path / "out"), "_base": str(tmp_path),
           "pulls": [{"name": "by_doi", "dois": ["10.1000/p1", "10.1000/p3"]},
                     {"name": "all", "where": "year = 2023", "page_size": 3}]}
    res = run_pulls(cfg, client=client(fake))
    assert res["by_doi"]["records"] == 2 and res["all"]["records"] == 4
    meta = json.loads((tmp_path / "out" / "by_doi.meta.json").read_text())
    assert meta["queries"][0].startswith("where doi in")
    recs = from_dimensions_api(tmp_path / "out" / "all.jsonl")
    b = CorpusBuilder()
    rep = b.add(recs, "dimensions_api", "pull_t1")
    assert rep.n_new == 4 and b.result().documents[0].author_ids[0]["dimensions"].startswith("ur.")
    (tmp_path / "dois.txt").write_text("# corpus DOIs\n10.1000/p0\n\n10.1000/p2\n")
    res2 = run_pulls({"output": str(tmp_path / "out2"), "_base": str(tmp_path),
                      "pulls": [{"name": "from_file", "dois_file": "dois.txt"}]}, client=client(fake))
    assert res2["from_file"]["records"] == 2
    with pytest.raises(ValueError, match="needs one of"):
        run_pulls({"output": str(tmp_path), "pulls": [{"name": "bad"}]}, client=client(fake))


def test_check_researchers():
    fake = FakeDimensions(researchers={"ur.old": {"obsolete": 1, "redirect": ["ur.new"]},
                                       "ur.split": {"obsolete": 1, "redirect": ["ur.a", "ur.b"]}})
    out = check_researchers(client(fake), ["ur.ok", "ur.old", "ur.split"]).set_index("id")
    assert not out.loc["ur.ok", "obsolete"] and out.loc["ur.old", "redirect"] == "ur.new"
    assert out.loc["ur.split", "redirect"] == "ur.a; ur.b"


# -- control-population steps ------------------------------------------------------------

def test_where_journals_in_splits_years():
    from greylit.dimensions import where_journals_in
    f = where_journals_in(["jour.2", "jour.1"], (2016, 2018), split_years=True)
    assert f == ['where journal.id in ["jour.1", "jour.2"] and year = 2016',
                 'where journal.id in ["jour.1", "jour.2"] and year = 2017',
                 'where journal.id in ["jour.1", "jour.2"] and year = 2018']
    assert where_journals_in(["jour.1"], (2016, 2021)) == ['where journal.id in ["jour.1"] and year in [2016:2021]']


class _FacetClient:
    """Answers researchers-facet queries from a fixed {id: count} table,
    truncating at `cap` entries the way the DSL facet limit does."""

    def __init__(self, counts, cap=1000, crowd=0):
        self.counts, self.cap, self.crowd, self.queries, self.n_requests = counts, cap, crowd, [], 0

    def query(self, dsl, timeout_retries=None):
        import re
        self.queries.append(dsl)
        self.n_requests += 1
        ids = re.findall(r'"(ur\.[^"]+)"', dsl)
        if "researchers.id =" in dsl:  # single-researcher total_count query
            return {"_stats": {"total_count": self.counts.get(ids[0], 0)}, "publications": []}
        rows = [{"id": i, "count": self.counts[i]} for i in ids if self.counts.get(i)]
        rows += [{"id": f"crowd{k}", "count": 50} for k in range(self.crowd if len(ids) > 1 else 0)]
        rows.sort(key=lambda r: -r["count"])
        return {"researchers": rows[:self.cap]}


def test_count_publications_rechecks_ids_lost_to_facet_cap(monkeypatch):
    from greylit.dimensions import count_publications, pull
    counts = {"ur.a": 9, "ur.b": 1, "ur.c": 0}
    # Untruncated facet: absent IDs are zero, one query.
    c = _FacetClient(counts)
    assert count_publications(c, list(counts), (2016, 2021)) == {"ur.a": 9, "ur.b": 1, "ur.c": 0}
    assert len(c.queries) == 1 and "year in [2016:2021]" in c.queries[0]
    # Truncated facet (many coauthors crowd it): low-count IDs re-counted singly.
    monkeypatch.setattr(pull, "FACET_LIMIT", 3)
    c = _FacetClient(counts, cap=3, crowd=5)
    assert count_publications(c, list(counts)) == {"ur.a": 9, "ur.b": 1, "ur.c": 0}
    assert len(c.queries) == 4


def test_researcher_counts_step_and_filtered_histories(tmp_path):
    from greylit.dimensions import run_pulls
    out = tmp_path / "dim"
    out.mkdir()
    venue = [{"id": "pub.1", "researchers": [{"id": "ur.a"}, {"id": "ur.t"}]},
             {"id": "pub.2", "authors": [{"researcher_id": "ur.a"}, {"researcher_id": "ur.b"}]}]
    (out / "venue.jsonl").write_text("\n".join(json.dumps(r) for r in venue))
    (tmp_path / "treated.csv").write_text("dimensions\nur.t\n")

    class C(_FacetClient):
        def query_all(self, search, **kw):
            self.queries.append(search)
            return iter([{"id": "pub.9"}])

    c = C({"ur.a": 5, "ur.b": 2})
    cfg = {"_base": tmp_path, "output": "dim", "pulls": [
        {"name": "counts", "kind": "researcher_counts", "researchers_from_pull": "venue",
         "exclude_from": "treated.csv", "years": [2016, 2021]},
        {"name": "hist", "researchers_from": "counts.csv", "researcher_column": "id",
         "filter": "n_pubs >= 3", "years": [2016, 2025]}]}
    meta = run_pulls(cfg, client=c)
    df = pd.read_csv(out / "counts.csv")
    assert list(df.id) == ["ur.a", "ur.b"] and list(df.n_source) == [2, 1] and list(df.n_pubs) == [5, 2]
    assert meta["counts"]["excluded"] == 1
    assert c.queries[-1] == 'where researchers.id in ["ur.a"] and year in [2016:2025]'


def test_journals_file_respects_include(tmp_path):
    from greylit.dimensions.pull import _filters_for
    (tmp_path / "v.csv").write_text("journal_id,title,include\njour.1,A,true\njour.2,B,false\njour.3,C,TRUE\n")
    f = _filters_for({"journals_file": "v.csv", "years": [2016, 2016]}, lambda x: tmp_path / x, tmp_path)
    assert f == ['where journal.id in ["jour.1", "jour.3"] and year in [2016:2016]']


def test_build_candidates_arms():
    from greylit.control import build_candidates
    treated = {"ur.t1", "ur.t2"}
    recs = [
        {"year": 2019, "researchers": [{"id": "ur.t1"}, {"id": "ur.co"}], "authors": [{}, {}]},
        {"year": 2023, "researchers": [{"id": "ur.t1"}, {"id": "ur.late"}], "authors": [{}, {}]},   # post-period
        {"year": 2018, "researchers": [{"id": "ur.t2"}, {"id": "ur.big"}], "authors": [{}] * 40},    # big team
        {"year": 2020, "researchers": [{"id": "ur.t2"}, {"id": "ur.co"}, {"id": "ur.thin"}], "authors": [{}] * 3},
    ]
    counts = pd.DataFrame({"id": ["ur.co", "ur.late", "ur.big", "ur.clean", "ur.thin", "ur.t1"],
                           "n_source": 1, "n_pubs": [8, 4, 6, 3, 2, 30]})
    out = build_candidates(counts, recs, treated).set_index("id")
    assert "ur.t1" not in out.index
    assert out.loc["ur.co", "arm"] == "coauthor" and out.loc["ur.co", "n_joint_pre"] == 2
    assert out.loc["ur.co", "treated_partners"] == "ur.t1; ur.t2"
    assert out.loc["ur.late", "arm"] == "control"   # post-2022 tie ignored
    assert out.loc["ur.big", "arm"] == "control"    # 40-author paper ignored
    assert out.loc["ur.clean", "arm"] == "control"
    assert out.loc["ur.thin", "arm"] == "ineligible" and bool(out.loc["ur.thin", "coauthor_pre"])


def test_count_publications_halves_batches_that_time_out():
    from greylit.dimensions import DimensionsError, count_publications

    class Slow(_FacetClient):
        def query(self, dsl, timeout_retries=None):
            if dsl.count('"ur.') > 2:
                self.queries.append(dsl)
                raise DimensionsError("timeout", status=408)
            return super().query(dsl)

    counts = {f"ur.{k}": k for k in range(1, 8)}
    c = Slow(counts)
    assert count_publications(c, list(counts), batch=7) == counts


def test_count_publications_other_errors_propagate():
    from greylit.dimensions import DimensionsError, count_publications

    class Bad(_FacetClient):
        def query(self, dsl, timeout_retries=None):
            raise DimensionsError("bad", status=400)

    with pytest.raises(DimensionsError):
        count_publications(Bad({}), ["ur.1", "ur.2"])


def test_entity_source_filters(tmp_path):
    from greylit.dimensions.pull import _filters_for
    (tmp_path / "c.csv").write_text("id,n_pubs\nur.1.2,5\nur.3.4,1\n")
    f = _filters_for({"source": "researchers", "researchers_from": "c.csv", "researcher_column": "id",
                      "filter": "n_pubs >= 3", "years": [2016, 2025]}, lambda x: tmp_path / x, tmp_path)
    assert f == ['where id in ["ur.1.2"]']
    (tmp_path / "prof.jsonl").write_text(json.dumps(
        {"id": "ur.1.2", "current_research_org": {"id": "grid.21107.35", "name": "JHU"},
         "research_orgs": ["grid.38142.3c", "grid.21107.35"]}))
    f = _filters_for({"source": "organizations", "ids_from_pull": "prof",
                      "id_fields": ["current_research_org", "research_orgs"]}, lambda x: tmp_path / x, tmp_path)
    assert f == ['where id in ["grid.21107.35", "grid.38142.3c"]']


def test_count_publications_single_researcher_timeouts():
    """A facet that times out even for two IDs falls back to plain
    total_count queries; an ID whose count still fails is recorded, not fatal."""
    from greylit.dimensions import DimensionsError, count_publications

    class Giant(_FacetClient):
        def query(self, dsl, timeout_retries=None):
            if "return researchers" in dsl and "ur.giant" in dsl:
                self.queries.append(dsl)
                raise DimensionsError("timeout", status=408)
            if "ur.broken" in dsl:
                raise DimensionsError("timeout", status=408)
            return super().query(dsl)

    counts = {"ur.a": 4, "ur.giant": 900, "ur.broken": 7, "ur.b": 1}
    failed = []
    got = count_publications(Giant(counts), list(counts), batch=4, failed=failed)
    assert got == {"ur.a": 4, "ur.giant": 900, "ur.broken": None, "ur.b": 1}
    assert failed == ["ur.broken"]


def test_client_caps_timeout_retries():
    from greylit.dimensions import DimensionsClient, DimensionsError
    calls = []

    def transport(method, url, headers, body):
        if url.endswith("/api/auth"):
            return 200, {"token": "t"}
        calls.append(body)
        return 408, None

    c = DimensionsClient(key="k", base_url="https://x", transport=transport, sleep=lambda s: None)
    with pytest.raises(DimensionsError) as e:
        c.query("search publications return researchers", timeout_retries=1)
    assert e.value.status == 408 and len(calls) == 2


def test_query_all_shrinks_pages_on_timeout():
    from greylit.dimensions import DimensionsClient
    recs = [{"id": f"pub.{i}"} for i in range(300)]
    sizes = []

    def transport(method, url, headers, body):
        if url.endswith("/api/auth"):
            return 200, {"token": "t"}
        lim, skip = map(int, re.search(r"limit (\d+) skip (\d+)", body).groups())
        sizes.append(lim)
        if lim > 100:
            return 408, None
        return 200, {"publications": recs[skip:skip + lim], "_stats": {"total_count": len(recs)}}

    c = DimensionsClient(key="k", base_url="https://x", transport=transport, sleep=lambda s: None)
    got = list(c.query_all("where x", page_size=1000))
    assert [r["id"] for r in got] == [r["id"] for r in recs]
    assert sizes[:4] == [1000, 1000, 250, 250] and set(sizes[4:]) == {62}


def test_lead_only_researcher_ids():
    from greylit.dimensions import researcher_ids
    recs = [{"authors": [{"researcher_id": "ur.f"}, {"researcher_id": "ur.m"}, {"researcher_id": "ur.l"}]},
            {"authors": [{}, {"researcher_id": "ur.m"}, {"researcher_id": "ur.f"}]},
            {"authors": [{"researcher_id": "ur.solo"}]}]
    assert researcher_ids(recs, lead_only=True) == {"ur.f": 2, "ur.l": 1, "ur.solo": 1}
    assert researcher_ids(recs)["ur.m"] == 2


def test_profile_screen_then_filtered_histories(tmp_path):
    """Screen venue lead authors via researcher profiles (entity CSV), then
    pull histories for those passing a filter on the profile fields."""
    from greylit.dimensions import run_pulls
    out = tmp_path / "dim"
    out.mkdir()
    venue = [{"id": "pub.1", "authors": [{"researcher_id": "ur.1.1"}, {"researcher_id": "ur.9.9"},
                                         {"researcher_id": "ur.2.2"}]},
             {"id": "pub.2", "authors": [{"researcher_id": "ur.3.3"}, {"researcher_id": "ur.4.4"}]}]
    (out / "venue.jsonl").write_text("\n".join(json.dumps(r) for r in venue))
    (tmp_path / "treated.csv").write_text("dimensions\nur.4.4\n")
    profiles = {"ur.1.1": (2005, 40), "ur.2.2": (2023, 2), "ur.3.3": (2012, 9)}

    class C:
        n_requests = 0

        def __init__(self):
            self.searches = []

        def query_all(self, search, source="publications", **kw):
            self.searches.append((source, search))
            if source == "researchers":
                ids = re.findall(r'"(ur\.[^"]+)"', search)
                return iter([{"id": i, "first_publication_year": profiles[i][0],
                              "total_publications": profiles[i][1], "research_orgs": ["grid.1"]} for i in ids])
            return iter([{"id": "pub.9"}])

    c, msgs = C(), []
    meta = run_pulls({"_base": tmp_path, "output": "dim", "pulls": [
        {"name": "screen", "source": "researchers", "researchers_from_pull": "venue", "lead_only": True,
         "exclude_from": "treated.csv"},
        {"name": "hist", "researchers_from": "screen.csv", "researcher_column": "id",
         "filter": "total_publications >= 3 and first_publication_year <= 2021", "years": [2016, 2025]}]},
        client=c, progress=msgs.append)
    assert c.searches[0] == ("researchers", 'where id in ["ur.1.1", "ur.2.2", "ur.3.3"]')   # ur.9.9 middle, ur.4.4 treated
    scr = pd.read_csv(out / "screen.csv")
    assert set(scr.columns) == {"id", "first_publication_year", "total_publications"}  # list fields dropped
    assert c.searches[1] == ("publications", 'where researchers.id in ["ur.1.1", "ur.3.3"] and year in [2016:2025]')
    assert meta["screen"]["records"] == 3 and any("[hist] done" in m for m in msgs)


def test_client_rides_out_network_outage():
    from greylit.dimensions import DimensionsClient
    state = {"down": 7, "calls": 0}

    def transport(method, url, headers, body):
        state["calls"] += 1
        if state["down"] > 0:          # router reset: 7 failed connections, incl. the login
            state["down"] -= 1
            return 599, {"network_error": "ReadTimeout"}
        if url.endswith("/api/auth"):
            return 200, {"token": "t"}
        return 200, {"publications": [], "_stats": {"total_count": 0}}

    slept = []
    c = DimensionsClient(key="k", base_url="https://x", transport=transport, sleep=slept.append)
    assert c.query("search publications return publications") == {"publications": [], "_stats": {"total_count": 0}}
    assert len(slept) >= 7 and max(slept) <= 60


def test_http_transport_maps_transport_errors(monkeypatch):
    import httpx

    from greylit.dimensions import client as mod

    def boom(self, *a, **k):
        raise httpx.ReadTimeout("The read operation timed out")
    monkeypatch.setattr(httpx.Client, "request", boom)
    status, data = mod._http_transport()("POST", "https://x/api/dsl/v2", {}, "q")
    assert status == mod.NETWORK_ERROR and "ReadTimeout" in data["network_error"]

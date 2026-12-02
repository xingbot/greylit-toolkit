"""Tests for greylit.dimensions against a fake Dimensions API (no network)."""

import json
import re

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

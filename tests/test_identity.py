"""Tests for greylit.identity (OpenAlex calls are faked; no network)."""

import json

import pandas as pd
import pytest

from greylit.corpus import CorpusBuilder, Document
from greylit.corpus.adapters import SourceRecord, from_scopus
from greylit.identity import (
    OpenAlexClient,
    name_key,
    resolve_identities,
    resolve_persons,
)
from greylit.identity.openalex import CACHE_VERSION
from greylit.identity.resolve import _align, build_authorships, surname


def oa_work(doi, authors, truncated=False):
    """authors: list of (raw_name, openalex_id, orcid)."""
    return {
        "id": "https://openalex.org/W" + doi.split("/")[-1], "doi": f"https://doi.org/{doi}",
        "publication_year": 2024, "is_authors_truncated": truncated,
        "authorships": [{
            "raw_author_name": n, "author": {"id": f"https://openalex.org/{a}" if a else None, "display_name": n,
                                             "orcid": f"https://orcid.org/{o}" if o else None},
            "institutions": [{"display_name": "Toy University"}],
        } for n, a, o in authors],
    }


class FakeOpenAlex:
    def __init__(self, works, full=None):
        self.works = works  # what the list endpoint returns
        self.full = full or {}  # single-work endpoint (untruncated)
        self.calls = []

    def __call__(self, path, params):
        self.calls.append((path, dict(params)))
        if path.startswith("/doi:"):
            return self.full[path[len("/doi:"):]]
        dois = params["filter"][len("doi:"):].split("|")
        return {"results": [w for d, w in self.works.items() if d in dois]}


def corpus_of(*docs):
    b = CorpusBuilder(fuzzy_threshold=None)
    b.add([SourceRecord(d, None) for d in docs], "tracker", "t1")
    return b.result()


# -- names and alignment -----------------------------------------------------------

def test_name_key_and_surname():
    assert name_key("Gamma, Cy") == name_key("Cy Gamma") == "cy gamma"
    assert name_key("José  Núñez") == "jose nunez"
    assert name_key("J. Smith") != name_key("John Smith")  # never guesses
    assert surname("Gamma, Cy") == surname("Cy Gamma") == surname("Gamma C.") == "gamma"
    assert surname("Smith JA") == "smith"
    assert surname("HEEJONG KIM") == "kim"  # ALL CAPS isn't "Surname Initials"


def test_align_positional_out_of_order_and_cjk():
    oa = [{"raw_name": n, "display_name": n, "openalex_id": f"A{i}", "orcid": None, "institutions": []}
          for i, n in enumerate(["Ada Alpha", "Bo Beta", "王增超 Wang Zengchao"])]
    assert set(_align(["ALPHA, ADA", "BETA, BO", "WANG ZENGCHAO, 王增超"], oa)) == {0, 1, 2}
    # different lengths: matched by surname, in any order
    got = _align(["Bo Beta", "Ada Alpha"], oa)
    assert got[0]["openalex_id"] == "A1" and got[1]["openalex_id"] == "A0"
    assert _align(["Nobody Here"], oa) == {}


# -- OpenAlex client ---------------------------------------------------------------------

def test_client_batches_caches_and_refetches_truncated(tmp_path):
    big = [(f"Person {i}", f"A{i}", None) for i in range(150)]
    fake = FakeOpenAlex(
        works={"10.1/a": oa_work("10.1/a", [("Ada Alpha", "A1", "0000-0001")]),
               "10.1/big": oa_work("10.1/big", big[:100], truncated=True)},
        full={"10.1/big": oa_work("10.1/big", big)},
    )
    client = OpenAlexClient(tmp_path, fetch=fake, min_interval=0)
    got = client.works_by_doi(["10.1/a", "10.1/big", "10.1/missing"])
    assert got["10.1/missing"] is None
    assert len(got["10.1/big"]["authorships"]) == 150  # refetched in full
    assert got["10.1/a"]["authorships"][0]["orcid"] == "0000-0001"
    n = len(fake.calls)
    client.works_by_doi(["10.1/a", "10.1/big", "10.1/missing"])  # all cached, incl. the miss
    assert len(fake.calls) == n
    assert not any("mailto" in p for _, p in fake.calls)  # nothing personal sent


def test_client_refetches_stale_cache_versions(tmp_path):
    fake = FakeOpenAlex(works={"10.1/a": oa_work("10.1/a", [("Ada Alpha", "A1", None)])})
    client = OpenAlexClient(tmp_path, fetch=fake, min_interval=0)
    client.works_by_doi(["10.1/a"])
    f = next(tmp_path.iterdir())
    data = json.loads(f.read_text())
    assert data["v"] == CACHE_VERSION
    data["v"] = CACHE_VERSION - 1
    f.write_text(json.dumps(data))
    client.works_by_doi(["10.1/a"])
    assert len(fake.calls) == 2


def test_client_batches_of_50(tmp_path):
    fake = FakeOpenAlex(works={})
    OpenAlexClient(None, fetch=fake, min_interval=0).works_by_doi([f"10.1/{i}" for i in range(120)])
    assert [len(p["filter"].split("|")) for _, p in fake.calls] == [50, 50, 20]


# -- persons -----------------------------------------------------------------------------

def test_resolution_joins_by_ids_and_keeps_name_only_apart():
    c = corpus_of(
        Document(title="One", year=2020, doi="10.1/one", authors=["Inglesby, Thomas", "Ada Alpha"]),
        Document(title="Two", year=2021, doi="10.1/two", authors=["Inglesby, Thomas V", "Bo Beta"]),
        Document(title="Three", year=2022, doi="10.1/three", authors=["INGLESBY, TOM"]),
        Document(title="Grey", year=2022, authors=["Ada Alpha", "Cy Gamma"]),  # no DOI: names only
    )
    fake = FakeOpenAlex(works={
        # OpenAlex splits Inglesby across two author IDs; his ORCID joins them
        "10.1/one": oa_work("10.1/one", [("Thomas Inglesby", "A10", "0000-0001-5845-4732"),
                                         ("Ada Alpha", "A20", None)]),
        "10.1/two": oa_work("10.1/two", [("Thomas V. Inglesby", "A11", "0000-0001-5845-4732"),
                                         ("Bo Beta", None, None)]),
        "10.1/three": oa_work("10.1/three", [("Tom Inglesby", "A11", None)]),
    })
    res = resolve_identities(c, client=OpenAlexClient(None, fetch=fake, min_interval=0))
    a, p = res.authorships, res.persons
    ing = a[a.raw_name.str.contains("nglesby", case=False)]
    assert ing.person_id.nunique() == 1  # three name spellings, two OpenAlex IDs, one person
    person = p[p.person_id == ing.person_id.iloc[0]].iloc[0]
    assert person.id_basis == "orcid" and person.openalex == "A10; A11" and person.n_docs == 3
    # Ada Alpha: OpenAlex-backed on doc One, name-only on the grey-lit doc -> kept apart, flagged
    ada = a[a.raw_name == "Ada Alpha"]
    assert ada.person_id.nunique() == 2
    assert len(res.candidates) == 1 and res.candidates.name_key.iloc[0] == "ada alpha"
    # Bo Beta has no OpenAlex ID: name-only person
    assert p[p.display_name == "Bo Beta"].id_basis.iloc[0] == "name"
    assert not p.id_conflict.any()
    assert any("carry a durable ID" in s for s in res.summary)


def test_algorithmic_id_never_joins_two_orcid_holders():
    """An OpenAlex ID shared by two different ORCID holders (common-name
    lumping) does not merge them; both are flagged ambiguous_link."""
    auth = pd.DataFrame([
        {"doc_id": "d1", "position": 1, "raw_name": "X", "name_key": "x", "orcid": "O1", "openalex": "A1",
         "scopus": None, "dimensions": None, "institutions": None, "id_source": "openalex"},
        {"doc_id": "d2", "position": 1, "raw_name": "Y", "name_key": "y", "orcid": "O2", "openalex": "A1",
         "scopus": None, "dimensions": None, "institutions": None, "id_source": "openalex"},
        {"doc_id": "d3", "position": 1, "raw_name": "X", "name_key": "x", "orcid": None, "openalex": "A1",
         "scopus": None, "dimensions": None, "institutions": None, "id_source": "openalex"},
    ])
    out, persons, _ = resolve_persons(auth)
    assert len(persons) == 2 and persons.ambiguous_link.all() and not persons.id_conflict.any()
    # the ORCID-less authorship still attaches to one of them through A1
    assert out.loc[2, "person_id"] in set(out.loc[[0, 1], "person_id"])


def test_person_ids_stable_and_split_persons_get_new_ids():
    def auth(rows):
        return pd.DataFrame([{"doc_id": d, "position": 1, "raw_name": n, "name_key": name_key(n), "orcid": o,
                              "openalex": a, "scopus": None, "dimensions": None, "institutions": None,
                              "id_source": None} for d, n, o, a in rows])
    first, persons, _ = resolve_persons(auth([("d1", "Ada Alpha", None, "A1"), ("d2", "Ada Alpha", None, "A1"),
                                              ("d3", "Bo Beta", None, None)]))
    # rerun with an extra ORCID for Ada and Bo's name unchanged: same IDs
    again, _, _ = resolve_persons(auth([("d1", "Ada Alpha", "O1", "A1"), ("d3", "Bo Beta", None, None),
                                        ("d4", "Ada Alpha", "O1", None)]), existing_persons=persons)
    ada_id = first.loc[first.raw_name == "Ada Alpha", "person_id"].iloc[0]
    assert set(again.loc[again.raw_name == "Ada Alpha", "person_id"]) == {ada_id}
    assert again.loc[again.raw_name == "Bo Beta", "person_id"].iloc[0] == \
        first.loc[first.raw_name == "Bo Beta", "person_id"].iloc[0]


def test_scopus_author_ids_flow_through(tmp_path):
    csv = tmp_path / "s.csv"
    csv.write_text(
        "Authors,Author(s) ID,Title,Year,DOI,EID\n"
        '"Alpha A.; Beta B.","57200000001;57200000002",Paper,2024,10.1/p,2-s2.0-1\n'
        '"Alpha A.; Beta B.",23,Hand-made row,2024,,2-s2.0-2\n'
    )
    recs = from_scopus(csv, external_id_columns={"tracker": "Author(s) ID"})
    assert recs[0].document.author_ids == [{"scopus": "57200000001"}, {"scopus": "57200000002"}]
    assert recs[1].document.author_ids == []  # "23" is not one ID per author
    assert recs[1].document.external_ids == {"tracker": "23"}
    b = CorpusBuilder()
    b.add(recs, "scopus", "s1")
    a = build_authorships(b.result())
    assert set(a.scopus.dropna()) == {"57200000001", "57200000002"}


def test_no_openalex_still_resolves():
    c = corpus_of(Document(title="Grey", year=2022, authors=["Ada Alpha", "Bo Beta"]))
    res = resolve_identities(c)
    assert len(res.authorships) == 2 and set(res.persons.id_basis) == {"name"}


@pytest.mark.parametrize("cmd_extra", [["--no-openalex"]])
def test_cli_authors(tmp_path, cmd_extra):
    from click.testing import CliRunner

    from greylit.cli import main
    from greylit.corpus import write_corpus

    write_corpus(corpus_of(Document(title="Grey", year=2022, authors=["Ada Alpha"])), tmp_path)
    r = CliRunner().invoke(main, ["corpus", "authors", str(tmp_path), *cmd_extra])
    assert r.exit_code == 0, r.output
    assert (tmp_path / "persons.csv").exists() and (tmp_path / "authorships.csv").exists()
    first = pd.read_csv(tmp_path / "persons.csv").person_id.tolist()
    CliRunner().invoke(main, ["corpus", "authors", str(tmp_path), *cmd_extra])
    assert pd.read_csv(tmp_path / "persons.csv").person_id.tolist() == first


def test_multi_orcid_authors_link_and_are_not_conflicts():
    def row(doc, name, orcid, dim=None):
        return {"doc_id": doc, "position": 1, "raw_name": name, "name_key": name_key(name), "orcid": orcid,
                "openalex": None, "scopus": None, "dimensions": dim, "institutions": None, "id_source": None}
    auth = pd.DataFrame([
        row("d1", "Arif Saleh", "0000-0001-5127-8203|0000-0002-3283-7118"),  # Dimensions: one person, two ORCIDs
        row("d2", "Arif Saleh", "0000-0002-3283-7118"),                      # another source lists only one
        row("d3", "Other Person", "0000-0003-0000-0001", dim="ur.9"),
        row("d4", "Other Person", "0000-0003-0000-0002", dim="ur.9"),        # never co-listed: kept apart
    ])
    out, persons, _ = resolve_persons(auth)
    assert out[out.raw_name == "Arif Saleh"].person_id.nunique() == 1
    arif = persons[persons.display_name == "Arif Saleh"].iloc[0]
    assert arif.orcid == "0000-0001-5127-8203; 0000-0002-3283-7118" and not arif.id_conflict
    others = persons[persons.display_name == "Other Person"]
    assert len(others) == 2 and others.ambiguous_link.all()

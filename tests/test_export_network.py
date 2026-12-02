"""Tests for greylit.corpus.export_network."""

import pandas as pd
from click.testing import CliRunner

from greylit.cli import main
from greylit.corpus import CorpusBuilder, DocType, Document, write_corpus
from greylit.corpus.adapters import SourceRecord
from greylit.corpus.export_network import export_network


def make_corpus(tmp_path):
    b = CorpusBuilder()
    b.add([
        SourceRecord(Document(title="Citing paper", year=2024, doi="10.1000/a", dimensions_id="pub.1",
                              authors=["Ada Alpha"], flags={"bsai_focus": True},
                              references=["dimensions:pub.2", "dimensions:pub.99", "dimensions:pub.1"]), "1"),
        SourceRecord(Document(title="Cited paper", year=2020, doi="10.1000/b", dimensions_id="pub.2",
                              doc_type=DocType.JOURNAL, authors=["Bo Beta"]), "2"),
        SourceRecord(Document(title="Cited paper", year=2019, doi="10.1101/2019.01.01.1", doc_type=DocType.PREPRINT,
                              authors=["Bo Beta"]), "3"),
    ], "dimensions_api", "d1")
    c = b.result()
    write_corpus(c, tmp_path / "corpus", parquet=False)
    ids = {d.title + str(d.year): d.doc_id for d in c.documents}
    pd.DataFrame({"doc_id": [ids["Citing paper2024"], ids["Cited paper2020"]], "position": ["1", "1"],
                  "person_id": ["per_a", "per_b"]}).to_csv(tmp_path / "corpus" / "authorships.csv", index=False)
    pd.DataFrame({"person_id": ["per_a", "per_b"], "display_name": ["Ada Alpha", "Bo Beta"],
                  "id_basis": ["orcid", "name"]}).to_csv(tmp_path / "corpus" / "persons.csv", index=False)
    (tmp_path / "funding").mkdir()
    pd.DataFrame({"person_key": ["per_a"], "in_roster": [True], "funded_since": ["2019-03-01"],
                  "funded_since_observed": [None], "funders": ["coefficient_giving"]}).to_csv(
        tmp_path / "funding" / "funded_roster.csv", index=False)
    return ids


def test_export_network(tmp_path):
    ids = make_corpus(tmp_path)
    export_network(tmp_path / "corpus", tmp_path / "net", funding_dir=tmp_path / "funding", parquet=False)
    works = pd.read_csv(tmp_path / "net" / "works.csv")
    assert set(works.columns) >= {"key", "label", "flag_bsai_focus", "doc_type"}
    e = pd.read_csv(tmp_path / "net" / "citation_edges.csv")
    citing = ids["Citing paper2024"]
    assert set(e.target_key) == {ids["Cited paper2020"], "dimensions:pub.99"}  # self-citation dropped
    assert e.set_index("target_key").loc[ids["Cited paper2020"], "target_in_corpus"]
    assert (e.source_key == citing).all()
    p = pd.read_csv(tmp_path / "net" / "persons.csv").set_index("person_id")
    assert bool(p.loc["per_a", "in_roster"]) and not bool(p.loc["per_b", "in_roster"])
    a = pd.read_csv(tmp_path / "net" / "authorships.csv")
    assert a.year.tolist() == [2024, 2020]
    v = pd.read_csv(tmp_path / "net" / "versions.csv")
    assert len(v) == 1 and v.published_id[0] == ids["Cited paper2020"]


def test_cli_export_network(tmp_path):
    make_corpus(tmp_path)
    r = CliRunner().invoke(main, ["corpus", "export-network", str(tmp_path / "corpus"), "--out", str(tmp_path / "n")])
    assert r.exit_code == 0, r.output
    assert "citation_edges" in r.output and (tmp_path / "n" / "works.csv").exists()

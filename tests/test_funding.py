"""Tests for greylit.funding (synthetic fixtures)."""

import json
from pathlib import Path

import pandas as pd
import pytest
from click.testing import CliRunner

from greylit.cli import main
from greylit.corpus import CorpusBuilder, Document
from greylit.corpus.adapters import SourceRecord
from greylit.funding import (
    OrgMatcher,
    affiliations_from_people_sheet,
    build_funding_network,
    combine_grants,
    funder_key,
    is_institution_wide,
    load_grants,
    write_funding,
)

FX = Path(__file__).parent / "fixtures" / "funding"


@pytest.fixture
def grants():
    return load_grants(FX / "grants.csv")


@pytest.fixture
def affs():
    return affiliations_from_people_sheet(pd.read_csv(FX / "people.csv"))


def roster_row(res, name):
    return res.roster[res.roster.person_name == name].iloc[0]


@pytest.mark.parametrize("label,key", [
    ("OPP", "coefficient_giving"), ("Open Philanthropy Project", "coefficient_giving"),
    ("Coefficient Giving", "coefficient_giving"), ("SFF", "sff"), ("Survival and Flourishing Fund", "sff"),
    ("Long-Term Future Fund", "ea_funds"), ("National Institutes of Health", None), (None, None),
])
def test_funder_key(label, key):
    assert funder_key(label) == key


def test_load_grants(grants):
    assert len(grants) == 10  # titleless SentinelBio row kept
    assert grants.loc[0, "amount"] == 1_000_000  # "$1,000,000" parsed
    assert set(grants.funder_key) == {"coefficient_giving", "sentinelbio", "sff"}
    assert grants.date.isna().sum() == 1
    assert grants.grant_id.is_unique
    # re-loading the same file and combining doesn't duplicate
    assert len(combine_grants(grants, load_grants(FX / "grants.csv"))) == 10


def test_unknown_funder_label_is_an_error(tmp_path):
    p = tmp_path / "g.csv"
    p.write_text("Grant,Organization Name,Date,Source\nX,Y,2020-01-01,Mystery Fund\n")
    with pytest.raises(ValueError, match="Mystery Fund"):
        load_grants(p)
    assert load_grants(p.with_name("g.csv"), source=None, columns={"source": "Nope"}).funder_key.isna().all()


def test_org_matching_is_strict():
    m = OrgMatcher(["University of Southern California", "Summer Program on Applied Rationality and Cognition",
                    "Stanford University", "University of Oxford", "1Day Sooner", "Bipartisan Commission on Biodefense",
                    "Massachusetts Institute of Technology"], aliases={"Epoch AI": "Epoch"})
    assert m.match("University of California") is None  # the false link loose matching made
    assert m.match("Cognition") is None
    assert m.match("Stanford Universty") == ("Stanford University", "typo")
    assert m.match("Oxford University") == ("University of Oxford", "reordered")
    assert m.match("University of Oxford") == ("University of Oxford", "exact")
    assert m.match("1 Day Sooner") == ("1Day Sooner", "typo")
    assert m.match("Bipartisan Commission on Biodefence") == ("Bipartisan Commission on Biodefense", "exact")
    assert m.match("Massachusetts Institute of Technology AI Policy Forum") == (
        "Massachusetts Institute of Technology", "parent")
    assert m.match("Epoch AI") == ("Epoch", "alias")


def test_institution_wide():
    assert is_institution_wide("Example University")
    assert is_institution_wide("Massachusetts Institute of Technology")
    assert not is_institution_wide("Johns Hopkins Center for Health Security")
    assert not is_institution_wide("Example University Media Lab")


def test_roster_rules(grants, affs):
    res = build_funding_network(grants, affs)
    ada = roster_row(res, "Ada Alpha")
    assert ada.in_roster and ada.funded_since == "2017-01-01" and ada.n_grants == 2
    assert ada.funders == "coefficient_giving"
    # whole-university grant: linked, but not in the roster by default
    assert not roster_row(res, "Bo Beta").in_roster
    # a dedicated lab inside a university counts; undated grant links but can't date
    cy = roster_row(res, "Cy Gamma")
    assert cy.in_roster and cy.funded_since == "2019-03-01" and "sentinelbio" in cy.funders
    # "-ence" spelling, and a multi-organization affiliation string
    assert roster_row(res, "Di Delta").in_roster
    ed = roster_row(res, "Ed Epsilon")
    assert ed.in_roster and ed.funded_since == "2020-01-01" and ed.basis == "exact+part"
    # parent-org sub-unit: linked, not in roster
    fa = roster_row(res, "Fa Zeta")
    assert not fa.in_roster and fa.basis == "parent"
    # no match at all -> not in the links/roster
    assert "Gi Eta" not in set(res.roster.person_name)
    assert "linked only via institution-wide" in res.summary[1]


def test_multi_org_recipient_cell_expands(grants, affs):
    res = build_funding_network(grants, affs)
    ed_links = res.links[res.links.person_name == "Ed Epsilon"]
    assert set(ed_links.grant) == {"Org Alpha,Org Beta — Joint grant", "Org Alpha — General Support"}


def test_filters_and_as_of(grants, affs):
    res = build_funding_network(grants, affs, focus_areas=["Potential Risks from Advanced AI"],
                                include_institution_wide=True)
    assert set(res.roster[res.roster.in_roster].person_name) == {"Bo Beta"}
    frozen = build_funding_network(grants, affs, as_of="2018-12-31")
    # Ho Theta is linked through a global-health charity grant (2015): with no
    # focus-area filter it counts, which is why a study should set one.
    assert set(frozen.roster[frozen.roster.in_roster].person_name) == {"Ada Alpha", "Ho Theta"}
    assert roster_row(frozen, "Ada Alpha").n_grants == 1
    focused = build_funding_network(grants, affs, focus_areas=["Biosecurity & Pandemic Preparedness"])
    assert "Ho Theta" not in set(focused.roster[focused.roster.in_roster].person_name)
    excl = build_funding_network(grants, affs, funders=["sff"])
    assert set(excl.roster[excl.roster.in_roster].person_name) == {"Ed Epsilon"}


def test_dated_affiliations_set_funded_since_observed(grants):
    affs = pd.DataFrame([
        {"person_key": "per_1", "person_name": "Ada Alpha", "affiliation": "Toy Center for Biosecurity",
         "year": 2020, "source": "openalex_authorship"},
    ])
    res = build_funding_network(grants, affs)
    r = roster_row(res, "Ada Alpha")
    assert r.funded_since == "2017-01-01"
    assert r.funded_since_observed == "2020"  # first seen there in 2020, after the 2017 grant


def test_people_sheet_keys_reuse_person_ids():
    people = pd.DataFrame([{"person": "Ada Alpha", "affiliations": "X"}, {"person": "Bo Beta", "affiliations": "Y"}])
    persons = pd.DataFrame([{"person_id": "per_aaa", "name_key": "ada alpha", "name_variants": "Alpha, Ada"}])
    a = affiliations_from_people_sheet(people, persons)
    assert dict(zip(a.person_name, a.person_key)) == {"Ada Alpha": "per_aaa", "Bo Beta": "name:bo beta"}


def test_doc_funding_and_write(tmp_path, grants, affs):
    b = CorpusBuilder()
    b.add([SourceRecord(Document(title="Funded", year=2022, funders=["Open Philanthropy Project", "NIH"]), "1"),
           SourceRecord(Document(title="Unfunded", year=2022), "2")], "tracker", "t1")
    res = build_funding_network(grants, affs, corpus=b.result())
    df = res.doc_funding.set_index(res.doc_funding.funders_raw)
    assert df.loc["Open Philanthropy Project; NIH", "funder_keys"] == "coefficient_giving"
    written = write_funding(res, grants, tmp_path, inputs=[FX / "grants.csv"])
    meta = json.loads(written["params"].read_text())
    assert meta["inputs"][0]["sha256"] and meta["roster_sha256"] and meta["built_at_utc"]


def test_funders_found_in_acknowledgment_text(grants, affs):
    from greylit.funding.grants import funders_in_text

    assert funders_in_text("This work is supported by Open Philanthropy Project #133072.") == ["coefficient_giving"]
    assert funders_in_text("E.C.A. was supported by the Center for Effective Altruism.") == ["cea"]
    assert funders_in_text("We thank the SFF reviewers and OPP staff.") == []  # short labels ignored in prose
    b = CorpusBuilder()
    b.add([SourceRecord(Document(title="Text only", year=2021,
                                 acknowledgments="Supported by a grant from the Open Philanthropy Project."), "1")],
          "tracker", "t1")
    df = build_funding_network(grants, affs, corpus=b.result()).doc_funding.iloc[0]
    assert df.funder_keys_structured == "" and df.funder_keys_text == "coefficient_giving"
    assert df.funder_keys == "coefficient_giving"


def test_cli_funding_build(tmp_path):
    r = CliRunner().invoke(main, ["funding", "build", "--grants", str(FX / "grants.csv"),
                                  "--people", str(FX / "people.csv"), "--out", str(tmp_path)])
    assert r.exit_code == 0, r.output
    roster = pd.read_csv(tmp_path / "funded_roster.csv")
    assert roster.in_roster.sum() == 5
    bad = CliRunner().invoke(main, ["funding", "build", "--grants", str(FX / "grants.csv"), "--out", str(tmp_path)])
    assert bad.exit_code != 0 and "--people" in bad.output


def test_extra_institution_wide_recipients(grants, affs):
    res = build_funding_network(grants, affs, institution_wide=["Toy Center for Biosecurity"])
    assert not roster_row(res, "Ada Alpha").in_roster
    assert res.params["institution_wide"] == ["Toy Center for Biosecurity"]

"""Tests for greylit.events."""

from pathlib import Path

import pandas as pd
import pytest
from click.testing import CliRunner

from greylit.cli import main
from greylit.corpus import CorpusBuilder, Document
from greylit.corpus.adapters import SourceRecord
from greylit.events import event_windows, events_from_sheet, link_events, load_events

EXAMPLE = Path(__file__).parents[1] / "docs" / "examples" / "events.example.yaml"

REGISTRY = """
events:
  - {id: trigger, name: Trigger paper, date: 2023-06-06, tier: primary, documents: ["10.1000/trigger"]}
  - {id: report, name: Report, date: 2023-10-16, tier: secondary, group: cluster, documents: ["tracker:70"]}
  - {id: summit, name: Summit, date: 2023-11-01, date_end: 2023-11-02, tier: secondary, group: cluster,
     people: [Zed Outsider]}
  - {id: meeting, name: Undated meeting, tier: candidate, people: ["Ada Alpha", "Zed Outsider"],
     possibly_same_as: summit}
  - {id: placebo, name: Placebo, date: 2021-07, tier: placebo}
  - {id: unverified, name: Unverified, date: 2022-03-07, tier: placebo, verified: false}
"""


@pytest.fixture
def registry(tmp_path):
    p = tmp_path / "events.yaml"
    p.write_text(REGISTRY)
    return load_events(p)


@pytest.fixture
def corpus():
    b = CorpusBuilder()
    b.add([SourceRecord(Document(title="Trigger", year=2023, doi="10.1000/trigger", authors=["Ada Alpha", "Bo Beta"]), "1"),
           SourceRecord(Document(title="Report", year=2023, authors=["Cy Gamma"], external_ids={"tracker": "70"}), "70")],
          "tracker", "t1")
    return b.result()


@pytest.fixture
def roster():
    return pd.DataFrame([
        {"person_name": "Ada Alpha", "in_roster": True, "funded_since": "2019-03-01"},
        {"person_name": "Cy Gamma", "in_roster": True, "funded_since": "2024-01-01"},  # funded after the report
        {"person_name": "Bo Beta", "in_roster": False, "funded_since": "2016-01-01"},  # linked, not in roster
    ])


def test_load_and_validate(registry, tmp_path):
    assert list(registry.id) == ["trigger", "report", "summit", "meeting", "placebo", "unverified"]
    assert registry.set_index("id").loc["meeting", "needs_date"]
    assert registry.set_index("id").loc["trigger", "documents"] == ["doi:10.1000/trigger"]
    bad = tmp_path / "bad.yaml"
    for text, msg in [
        ("events:\n  - {id: a, tier: nonsense}\n", "tier"),
        ("events:\n  - {id: a}\n  - {id: a}\n", "duplicate"),
        ("events:\n  - {id: a, date: someday}\n", "unparseable"),
        ("events:\n  - {id: a, same_as: ghost}\n", "unknown event"),
        ("events: []\n", "no events"),
    ]:
        bad.write_text(text)
        with pytest.raises(ValueError, match=msg):
            load_events(bad)


def test_link_events(registry, corpus, roster):
    linked = link_events(registry, roster, corpus).set_index("id")
    t = linked.loc["trigger"]
    assert t.all_people == ["Ada Alpha", "Bo Beta"]  # from the document's authors
    assert t.n_in_roster == 1 and t.n_funded_before_event == 1 and t.author_in_funded_network
    r = linked.loc["report"]  # found by tracker ID; funded only after the event
    assert r.roster_people == ["Cy Gamma"] and r.n_funded_before_event == 0
    assert linked.loc["summit", "author_in_funded_network"] is False or not linked.loc["summit", "author_in_funded_network"]
    assert linked.loc["placebo", "author_in_funded_network"] is None  # no people: unknown, not False
    m = linked.loc["meeting"]
    assert m.n_in_roster == 1 and pd.isna(m.n_funded_before_event)  # undated: precedence untestable


def test_missing_documents_reported(registry, roster):
    linked = link_events(registry, roster, corpus=None).set_index("id")
    assert linked.loc["trigger", "documents_not_in_corpus"] == ["doi:10.1000/trigger"]


def test_event_windows(registry):
    w = event_windows(registry, buffer_months=6).set_index("window")
    assert list(w.index) == ["placebo", "trigger", "cluster"]
    assert w.loc["cluster", "start"] == "2023-10-16" and w.loc["cluster", "end"] == "2023-11-02"
    assert w.loc["trigger", "effective_start"] == "2023-12-06"
    assert w.loc["placebo", "effective_start"] == "2022-01-01"
    assert set(w.attrs["excluded"]) == {"meeting", "unverified"}
    ungrouped = event_windows(registry, use_groups=False)
    assert {"report", "summit"} <= set(ungrouped.window)


def test_events_from_sheet():
    sheet = pd.DataFrame([
        {"Event": "Toy Convening", "Date": pd.Timestamp("2024-02-01"), "Host": "Toy Org", "Funders": None,
         "Attendees": "Ada Alpha; Bo Beta"},
        {"Event": "Undated Summit", "Date": pd.NaT, "Host": None, "Funders": None, "Attendees": None},
    ])
    out = events_from_sheet(sheet)
    assert out[0]["id"] == "toy_convening" and out[0]["date"] == "2024-02-01"
    assert out[0]["people"] == ["Ada Alpha", "Bo Beta"]
    assert out[1]["date"] is None and out[1]["people"] == []


def test_example_registry_is_valid_and_public():
    ev = load_events(EXAMPLE)
    assert {"eo_14110", "soice_esvelt_preprint", "alphafold2_release", "eo_14110_rescinded"} <= set(ev.id)
    assert not ev.people.map(bool).any()  # public example carries no attendee lists
    assert not ev.set_index("id").loc["urbina_megasyn", "verified"]


def test_cli_events_build(tmp_path, roster):
    roster.to_csv(tmp_path / "roster.csv", index=False)
    r = CliRunner().invoke(main, ["events", "build", str(EXAMPLE), "--roster", str(tmp_path / "roster.csv"),
                                  "--out", str(tmp_path / "out")])
    assert r.exit_code == 0, r.output
    assert "unknown (no people)" in r.output and "urbina_megasyn" in r.output
    assert (tmp_path / "out" / "event_windows.csv").exists()

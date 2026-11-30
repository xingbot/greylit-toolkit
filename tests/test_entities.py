from greylit.entities import (
    build_organizations,
    build_people,
    resolve_entities,
    split_author_string,
)


def test_split_author_string_semicolon_delimited():
    assert split_author_string("Smith J; Lee A; Nguyen T") == ["Smith J", "Lee A", "Nguyen T"]


def test_split_author_string_and_delimited():
    assert split_author_string("Smith J and Lee A") == ["Smith J", "Lee A"]


def test_split_author_string_strips_et_al():
    result = split_author_string("Smith J, et al.")
    assert "et al" not in " ".join(result).lower()


def test_split_author_string_empty():
    assert split_author_string(None) == []
    assert split_author_string("") == []


def test_resolve_entities_merges_exact_duplicates():
    clusters = resolve_entities(["Jane Smith", "Jane Smith", "Amir Patel"])
    names = {c[0] for c in clusters}
    assert "Jane Smith" in names
    jane_cluster = next(c for c in clusters if c[0] == "Jane Smith")
    assert jane_cluster[2] == 2  # count


def test_resolve_entities_respects_do_not_merge():
    clusters = resolve_entities(
        ["J. Smith", "J. Smith"],
        do_not_merge=set(),
    )
    assert len(clusters) == 1

    # Force two distinct spellings that would otherwise cluster, and forbid it
    clusters_separated = resolve_entities(
        ["J. Smith", "J Smith"],
        threshold=1,  # low threshold so they'd merge by default
        do_not_merge={frozenset({"J. Smith", "J Smith"})},
    )
    assert len(clusters_separated) == 2


def test_build_people_counts_roles():
    people = build_people(
        author_strings=["Jane Smith; Amir Patel", "Jane Smith"],
        acknowledgement_strings=["Jane Smith"],
    )
    jane = next(p for p in people if p.name == "Jane Smith")
    assert jane.authorship_count == 2
    assert jane.acknowledgement_count == 1
    assert jane.total == 3


def test_build_organizations_basic():
    orgs = build_organizations(["Example University; Example Institute", "Example University"])
    names = {o.name for o in orgs}
    assert "Example University" in names

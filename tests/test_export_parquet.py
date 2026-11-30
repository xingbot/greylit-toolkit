import sys

import pandas as pd
import pytest

from greylit.export import write_network_tables

VERTICES = pd.DataFrame(
    [
        {"key": "10.1/a", "title": "Doc A", "kind": "corpus"},
        {"key": "10.1/ext", "title": "External Work", "kind": "external"},
    ]
)
EDGES = pd.DataFrame(
    [{"source_key": "10.1/a", "target_key": "10.1/ext", "confidence": "high", "list_type": "reference_list"}]
)


def test_write_network_tables_writes_parquet_and_csv_for_small_tables(tmp_path):
    written = write_network_tables(tmp_path, VERTICES, EDGES, csv_threshold=5000)

    assert (tmp_path / "documents.parquet").exists()
    assert (tmp_path / "documents.csv").exists()
    assert (tmp_path / "citation_edges.parquet").exists()
    assert (tmp_path / "citation_edges.csv").exists()
    assert written["documents_parquet"] == tmp_path / "documents.parquet"

    roundtrip = pd.read_parquet(tmp_path / "documents.parquet")
    assert set(roundtrip["key"]) == {"10.1/a", "10.1/ext"}


def test_write_network_tables_skips_csv_above_threshold(tmp_path):
    written = write_network_tables(tmp_path, VERTICES, EDGES, csv_threshold=0)

    assert (tmp_path / "documents.parquet").exists()
    assert not (tmp_path / "documents.csv").exists()
    assert "documents_csv" not in written


def test_write_network_tables_raises_clear_error_without_pyarrow(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pyarrow", None)
    with pytest.raises(ImportError, match="greylit-toolkit\\[parquet\\]"):
        write_network_tables(tmp_path, VERTICES, EDGES)

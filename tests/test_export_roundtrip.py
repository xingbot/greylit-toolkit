from greylit.export import write_extraction_workbook
from greylit.ingest import load_extraction_workbook
from greylit.models import (
    Citation,
    CitationRegime,
    ExtractionLogEntry,
    ExtractionStatus,
)


def test_extraction_workbook_roundtrip(tmp_path):
    log_entries = [
        ExtractionLogEntry(
            doc_title="Example Report",
            source_type="Think Tank-NGO",
            publisher="Example Institute",
            url_used="https://example.org/report.pdf",
            extraction_method="llm_fetch_direct, 1 call(s)",
            citation_regime=CitationRegime.FORMAL_REFERENCE_LIST,
            citations_extracted=2,
            status=ExtractionStatus.COMPLETE,
            notes="synthetic fixture",
        )
    ]
    citations = [
        Citation(
            source_doc_title="Example Report",
            citation_number="1",
            list_type="reference_list",
            cited_authors="Smith J",
            cited_year="2023",
            cited_title="A Cited Work",
            cited_venue="Journal of Examples",
            cited_url_doi="10.1000/example",
            confidence="high",
        ),
        Citation(
            source_doc_title="Example Report",
            citation_number="2",
            cited_title="Another Cited Work",
            confidence="medium",
        ),
    ]

    out_path = tmp_path / "test_extraction.xlsx"
    write_extraction_workbook(out_path, log_entries, citations)
    assert out_path.exists()

    loaded_log, loaded_citations = load_extraction_workbook(out_path)
    assert len(loaded_log) == 1
    assert loaded_log[0].doc_title == "Example Report"
    assert loaded_log[0].citation_regime == CitationRegime.FORMAL_REFERENCE_LIST
    assert loaded_log[0].status == ExtractionStatus.COMPLETE

    assert len(loaded_citations) == 2
    titles = {c.cited_title for c in loaded_citations}
    assert titles == {"A Cited Work", "Another Cited Work"}

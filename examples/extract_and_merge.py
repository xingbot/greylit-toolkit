"""End-to-end example: extract citations from a few grey-literature URLs,
merge with a PubMed export, resolve entities, and build a cocitation graph.

This is illustrative, not a test — it makes real network calls and costs a
real API call per document. Set ANTHROPIC_API_KEY before running it.

    python examples/extract_and_merge.py
"""

from __future__ import annotations

from greylit.entities import build_people
from greylit.export import write_corpus_workbook, write_extraction_workbook
from greylit.extract import extract_citations
from greylit.models import Citation, ExtractionLogEntry, Publication
from greylit.network import build_cocitation_graph, export_graphml, most_cited

DOCUMENTS = [
    {
        "url": "https://arxiv.org/pdf/2306.13952",
        "title": "Artificial Intelligence and Biological Misuse",
        "source_type": "Preprint",
    },
]


def main() -> None:
    all_log_entries: list[ExtractionLogEntry] = []
    all_citations: list[Citation] = []

    for doc in DOCUMENTS:
        print(f"Extracting: {doc['title']}")
        result = extract_citations(doc["url"], doc_title=doc["title"], source_type=doc["source_type"])
        print(f"  -> {result.log_entry.status.value}, {len(result.citations)} citations")
        all_log_entries.append(result.log_entry)
        all_citations.extend(result.citations)

    write_extraction_workbook("example_extraction.xlsx", all_log_entries, all_citations)
    print("Wrote example_extraction.xlsx")

    # merge with any PubMed export you have on hand, if you have one
    publications: list[Publication] = []
    # publications = load_pubmed_export("your_pubmed_export.csv")

    people = build_people([p.authors for p in publications if p.authors])
    write_corpus_workbook(
        "example_corpus.xlsx", publications=publications, people=people, citations=all_citations
    )
    print("Wrote example_corpus.xlsx")

    if all_citations:
        graph = build_cocitation_graph(all_citations)
        export_graphml(graph, "example_cocitation.graphml")
        print(f"Wrote example_cocitation.graphml ({graph.number_of_nodes()} nodes)")
        print("Most-cited works across the extracted documents:")
        for title, count in most_cited(all_citations, top_n=10):
            print(f"  {count:>2}  {title}")


if __name__ == "__main__":
    main()

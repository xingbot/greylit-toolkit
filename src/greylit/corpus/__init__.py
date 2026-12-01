"""Canonical document table and ingestion layer.

One normalized ``Document`` table built from any number of source exports
(Scopus, Dimensions, PubMed, grey-literature extraction logs, a Notion
tracker, or any mapped table), with stable document IDs and a provenance
table recording which source contained which document and how it was
matched. See ``greylit.corpus.merge`` for the matching and merge rules.
"""

from .adapters import (
    ADAPTERS,
    SourceRecord,
    from_dimensions,
    from_extraction_log,
    from_pubmed,
    from_scopus,
    from_table,
)
from .config import BuildResult, build_from_config, load_config
from .io import documents_frame, read_corpus, write_corpus
from .merge import DEFAULT_PRIORITY, AddReport, Corpus, CorpusBuilder
from .model import DocType, Document, ProvenanceRecord
from .reconcile import ReconcileReport, reconcile, write_report
from .versions import version_links

__all__ = [
    "ADAPTERS",
    "DEFAULT_PRIORITY",
    "AddReport",
    "BuildResult",
    "Corpus",
    "CorpusBuilder",
    "DocType",
    "Document",
    "ProvenanceRecord",
    "ReconcileReport",
    "SourceRecord",
    "build_from_config",
    "documents_frame",
    "from_dimensions",
    "from_extraction_log",
    "from_pubmed",
    "from_scopus",
    "from_table",
    "load_config",
    "read_corpus",
    "reconcile",
    "version_links",
    "write_corpus",
    "write_report",
]

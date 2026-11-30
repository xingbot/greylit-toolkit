"""Known publisher-specific quirks for locating the actual full-text PDF.

Several report-hosting platforms split an HTML landing/abstract page (title,
abstract, BibTeX) from the full-text PDF, and the landing page's own text
doesn't always expose a clean, guessable PDF URL. These helpers encode the
patterns we've confirmed work; `resolve_pdf_url` falls back to asking the LLM
to read the literal link off the landing page when no pattern matches, which
is the general-purpose escape hatch for publishers not listed here.
"""

from __future__ import annotations

import re


def rand_pdf_url(report_number: str) -> str | None:
    """Build a RAND Corporation PDF URL from a report number like 'RRA4999-1'.

    Pattern confirmed against multiple reports: PDFs live under a "hundred
    block" directory one level up from the report's own folder, e.g.
    RRA4999-1 lives under .../research_reports/RRA4900/RRA4999-1/...
    A report whose landing page returns HTTP 403 to a plain HTTP client
    (curl, requests) is very often still retrievable at this direct URL by a
    fetcher that behaves more like a browser — confirm empirically before
    concluding a given report is genuinely inaccessible.
    """
    m = re.match(r"^([A-Z]+)(\d+)-(\d+)$", report_number.strip())
    if not m:
        return None
    prefix, number, _suffix = m.groups()
    hundred_block = f"{prefix}{(int(number) // 100) * 100}"
    return (
        f"https://www.rand.org/content/dam/rand/pubs/research_reports/"
        f"{hundred_block}/{report_number}/RAND_{report_number}.pdf"
    )


def arxiv_pdf_url(arxiv_id: str) -> str:
    """arXiv's `/pdf/<id>` path serves the full PDF (including references);
    the `/abs/<id>` landing page does not carry a reference list at all."""
    arxiv_id = arxiv_id.strip().removeprefix("arXiv:")
    return f"https://arxiv.org/pdf/{arxiv_id}"


def govai_cdn_guess(title_with_underscores: str) -> str:
    """GovAI technical reports are often hosted at this CDN path, but the
    exact slug (hyphens vs. underscores, which doesn't always match the
    visible page title) must be confirmed — see `resolve_pdf_url` below.
    Treat this as a first guess to try, not a confirmed pattern.
    """
    return f"https://govai.b-cdn.net/Technical_Report_{title_with_underscores}.pdf"


# Publishers known to need the "ask the LLM to read the literal href off the
# landing page" fallback rather than a guessable URL pattern (see
# greylit.extract.agent.resolve_pdf_href).
HREF_EXTRACTION_RECOMMENDED_FOR = {
    "governance.ai",
    "govai.b-cdn.net",
}

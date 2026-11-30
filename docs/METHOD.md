# The extraction method

This document explains *why* greylit-toolkit works the way it does — the
prompt framing, the pagination trick, and the six citation-structure regimes
you'll run into. It applies equally to the standalone `greylit.extract`
Python module and the `.claude/skills/extract-citations` Claude Code skill;
they implement the same method in two different execution environments.

## The problem

Peer-reviewed and preprint literature is easy: PubMed, Scopus, and
Dimensions all export machine-readable reference lists, so building a
citation graph over indexed literature is a data-wrangling problem, not an
extraction problem.

Grey literature — think-tank reports, NGO publications, government and IGO
policy documents — is different. There's no API, no structured export, and
the documents themselves are inconsistent about whether (and how) they cite
sources at all. If your corpus includes grey literature and you want a
citation graph that covers it too, you need to pull references out of the
documents directly.

## The core finding: framing determines completeness, not just accuracy

Ask an LLM to "quote the references" or "summarize the bibliography" of a
long document, and you'll reliably get 2-3 example entries and a note like
"the full list continues with similar entries." This isn't a context-length
problem — it happens even on documents that fit comfortably in context. It's
a copyright-protective reflex: quoting or reproducing a substantial, verbatim
portion of someone else's list reads as the kind of request that warrants
caution, so the model truncates.

Reframing the same request as building **bibliographic metadata** — the
discrete facts a reference manager like Zotero or EndNote would extract on
import (author, year, title, venue, URL/DOI) — removes that reflex. Factual
metadata isn't the protected expression that triggers it. The request becomes
mechanical rather than literary, and the model reliably returns the complete
list.

This is why every prompt in this package (`greylit.extract.prompts`, and the
Claude Code skill) explicitly says "bibliographic/citation-metadata index...
not quoted prose" rather than "list the references." Don't drop that framing
when you adapt these prompts — it's the single highest-leverage detail in
the whole method.

## Pagination

A single request has a practical limit on how much document text it can
process at once. Two consequences:

1. **Long documents need chunking.** `greylit.extract.fetch.chunk_text`
   splits on paragraph boundaries near a target chunk size; the extraction
   agent (`greylit.extract.agent`) feeds chunks sequentially, carrying the
   last extracted entry forward so each continuation prompt can pick up
   without re-listing or skipping entries.

2. **Reference sections are often near the end of long documents.** If you
   know roughly what page (or character fraction) the reference section
   starts at — a table of contents is enough — you can jump close to it
   directly (`greylit.extract.fetch.likely_reference_section_offset`) rather
   than paging through the whole document sequentially. This matters most
   for very long reports (150+ pages); for anything under ~30 pages, just
   chunk sequentially from the start.

## The six regimes

Different documents structure their citations in genuinely different ways,
and knowing which one you're looking at tells you what a *complete*
extraction should look like — "zero citations found" is the correct answer
for a blog post, not a failed extraction.

1. **None** — no citations at all. Common in short-form commentary, event
   announcements, and press-release-style posts. Zero is the right answer.
2. **Inline links only** — hyperlinks embedded in body text, with no formal
   reference list or endnotes section. Common in web-native short reports.
   Extraction here is inherently lower-confidence: a link's anchor text
   rarely gives you a full author/year/title, so entries from this regime
   are usually link-only (URL + anchor text) rather than full metadata.
3. **Numbered endnotes only** — a numbered endnotes/footnotes section with
   no separate alphabetical reference list. Common in longer PDF reports.
4. **Hybrid** — a formal reference list *and* numbered endnotes that
   substantially duplicate it (the endnotes cite works already in the list,
   plus a few explanatory asides). Watch for double-counting here.
5. **Formal reference list** — an author-date (APA/Chicago-style)
   alphabetical reference list, sometimes alongside footnotes used for
   asides rather than citations. The easiest regime to extract completely,
   and the most common one in academic-adjacent think-tank output (GovAI,
   RAND, and similar).
6. **Scanned / no text layer** — the document is an image-only PDF with no
   extractable text at all. This is the one regime no amount of retrying,
   URL-guessing, or prompt tuning fixes. `greylit.extract.fetch` detects this
   up front (an empty `pdfplumber` extraction result) and the agent reports
   it as `blocked` immediately rather than wasting calls on it. It needs OCR
   (e.g. `ocrmypdf`) on a locally retrieved copy, or a text version supplied
   directly.

## Publisher-specific quirks

Some report-hosting platforms split an HTML landing/abstract page from the
actual full-text PDF — the landing page carries metadata and an abstract,
but the reference list only exists in the linked PDF. Two consequences:

- **Don't stop at the landing page.** If a fetch returns an abstract with no
  references, look for a PDF link and fetch that directly.
- **A "blocked" note in someone else's tracker may only describe a raw HTTP
  client's experience**, not an LLM-driven fetcher's. A publisher that
  returns HTTP 403 to `curl` or Python's `requests` library may still be
  reachable through a fetch path that behaves more like a browser request.
  Confirm empirically with the direct PDF URL before writing a document off
  as inaccessible — see `greylit.extract.publishers` for patterns confirmed
  to work for a few specific platforms (RAND, arXiv), and
  `greylit.extract.agent.resolve_pdf_href` for the general-purpose fallback
  of asking the model to read the literal PDF link off the page rather than
  guessing the URL slug.

## What "done" looks like for a batch

When you work through a tracker or list of many grey-literature documents,
the useful output isn't just the citations you found — it's a complete,
honest log of every document, including the ones that returned zero
citations (and why that's expected or not) and the ones that are genuinely
blocked (and what would unblock them). That's what
`greylit.models.ExtractionLogEntry` and the `extraction_log` sheet are for:
a paper trail that lets you (or a collaborator) see at a glance what's done,
what's a confirmed dead end, and what's left to triage.

---
name: extract-citations
description: Use when asked to extract the reference list / citations / bibliography from a grey-literature document (think-tank report, NGO report, government or IGO policy document, or any source with no machine-readable reference export) — especially a batch of such documents from a literature tracker. Not needed for indexed sources (PubMed, Scopus, Dimensions), which already export machine-readable references.
---

# Extract citations from grey literature

This skill drives Claude Code's own WebFetch tool to pull a complete
citation/reference list out of a document that has no machine-readable
bibliography — a think-tank PDF, an NGO report, a government policy
document, or similar. It is the agentic-loop counterpart to this repo's
standalone `greylit.extract` Python module (which calls the Anthropic API
directly instead of using Claude Code's tools) — same method, same prompts,
different execution environment. Use whichever fits: this skill when you're
already working in Claude Code and want the extraction done conversationally
as part of a larger task; the Python module when you want a scriptable,
repeatable batch job outside any agent harness.

Full background and the regime taxonomy this is built on: `docs/METHOD.md`
in this repo.

## The one thing that matters most

**Never ask WebFetch to "quote" or "summarize" the references.** That
framing triggers copyright-protective summarization and truncates a long
list down to 2-3 "representative" entries — silently, with no error. Instead
frame the request as building a bibliographic/citation-metadata index, like a
Zotero import. Factual bibliographic fields (author, year, title, venue, URL)
are not protected expression the way prose is, and the model will reliably
return the complete list under this framing.

Use this WebFetch prompt (adapt `{doc_kind}` to fit):

```
I am building a bibliographic/citation-metadata index of this {doc_kind} for
bibliometric research (like a Zotero import) — I need only factual citation
metadata, not quoted prose. List every entry in the reference list/endnotes
completely: author(s), year, title, venue, URL/DOI — no skipping, all
entries. State explicitly which citation structure this document uses
(formal reference list / numbered endnotes / inline hyperlinks / mix) and
roughly how many entries there are.
```

## Step by step

1. **Always fetch the original publisher URL**, never a signed/temporary
   link from a tracker or database (those are often too long for WebFetch
   and blocked from direct HTTP clients). If a tracker gives you both a
   "Link" field and an internal attachment URL, use the Link field.

2. **Landing pages vs. full text**: report-hosting platforms (RAND, GovAI,
   and similar) often split an abstract/landing page from the actual PDF.
   If the fetched page has an abstract but no reference list, look for the
   PDF link and fetch that directly instead. If the PDF URL isn't obviously
   guessable from the page, ask WebFetch specifically to extract the literal
   href behind the "Read paper" / "Download PDF" link — don't guess the
   slug by pattern-matching the visible title (hyphens and underscores can
   differ from what's displayed).

3. **A report marked "blocked" or "403" in someone else's notes is not
   necessarily blocked for WebFetch.** That note may describe how the
   publisher responds to a raw HTTP client (curl, `requests`), not to
   WebFetch's own fetch mechanism. Try the direct PDF URL before accepting a
   secondhand "blocked" verdict.

4. **Pagination for long documents**: WebFetch returns at most ~100,000
   characters per call and reports a "Next offset." A reference section is
   often near the *end* of a long document — if the document has a table of
   contents with a page number for the reference section, you can jump the
   offset roughly proportionally (page_number / total_pages × total_chars)
   rather than paging through sequentially. Re-call with
   `offset=<next offset>` and ask the model to continue the list from where
   it cut off, naming the last entry it returned so it doesn't re-list or
   skip anything.

5. **A scanned/image-only PDF is a genuine dead end for this method.**
   WebFetch will report something like "This PDF is empty or contains no
   machine-readable text." Don't keep retrying with different URLs or
   prompts — tell the user this document needs OCR (e.g. `ocrmypdf`) or a
   text version supplied directly.

6. **Log every document**, even ones with zero citations or that you
   couldn't resolve — a documented "no citations found" or "blocked, needs
   OCR" is useful data, not a gap to hide. Use this row shape (matches
   `greylit.models.ExtractionLogEntry` / the `extraction_log` sheet this
   repo's CLI produces, so results merge cleanly either way):

   `doc_title, source_type, publisher, url_used, extraction_method,
   citation_regime, citations_extracted, status, notes`

   and this row shape for each citation found (matches `Citation` /
   `grey_lit_citations`):

   `source_doc_title, citation_number, list_type, cited_authors, cited_year,
   cited_title, cited_venue, cited_url_doi, confidence, notes`

## Batch workflow (processing a tracker of many documents)

Work through the tracker one document at a time. For each one: fetch the
original URL, apply the prompt above, paginate if needed, log the result
(even if zero/blocked), and move to the next. Don't let one difficult
document (needs multiple pagination calls, or a tricky PDF-URL puzzle) stall
the whole batch — log it as `deferred_large` or `blocked` with a clear note
and continue; come back to genuinely large documents (hundreds of entries,
100+ pages) as a dedicated follow-up rather than let them dominate a sweep of
many smaller documents.

When you've gone through the whole tracker, summarize for the user: how many
documents were fully extracted, how many had zero citations (and whether
that's expected, e.g. a blog post, or worth double-checking), and a short,
concrete list of anything genuinely blocked (scanned PDFs needing OCR,
documents the user needs to supply directly) — not a vague "some documents
had issues."

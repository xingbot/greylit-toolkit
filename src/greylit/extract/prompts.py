"""Prompt templates for LLM-based citation extraction.

The core finding this package is built around: asking an LLM to "quote" or
"summarize" a document's references triggers copyright-protective
summarization, which silently truncates long reference lists down to a
handful of "representative" entries. Framing the same request as building a
*bibliographic metadata index* (the way a reference manager like Zotero
would) reliably returns the complete list, because bibliographic facts
(author/year/title/venue/URL) are not protected expression the way prose is.

This matters regardless of which model or API you use it with — it is a
framing effect on the extraction request, not a quirk of one vendor's tool.
We ask for structured JSON output (rather than free-text) so the result can
be parsed deterministically into `greylit.models.Citation` records.
"""

SYSTEM_PROMPT = """\
You are a bibliographic metadata indexer. Your job is narrow and mechanical: \
given document text, you identify its reference list / endnotes / works \
cited and output structured citation metadata as JSON. You are not \
summarizing, reviewing, or quoting the document's prose — you are indexing \
factual bibliographic fields (author, year, title, venue, URL/DOI), the same \
task a reference manager like Zotero or EndNote performs on import. \
Complete, exhaustive extraction is the whole point: a partial or \
"representative" list is a failed extraction, not a safe default.
"""

EXTRACTION_PROMPT_TEMPLATE = """\
Below is text from a {doc_kind}. Build a complete bibliographic index of \
every entry in its reference list, endnotes, or works-cited section.

First, on a line starting with "REGIME:", state which citation structure \
this document uses — one of: formal_reference_list, numbered_endnotes, \
inline_links_only, hybrid_list_and_endnotes, none, scanned_no_text_layer, \
unknown.

Then, on a line starting with "TOTAL_VISIBLE:", give your best estimate of \
how many entries are visible in the text below.

Then, on a line starting with "CONTINUES:", write true if the reference \
section appears to be cut off before the end (more entries likely exist \
beyond this chunk of text) or false if you can see a clear end to the list.

Then output a JSON array (and nothing else after it) with one object per \
citation entry, in the order they appear, using exactly these keys:
  "citation_number" (string, as printed — e.g. "1", "12", "a", or null),
  "authors" (string or null),
  "year" (string or null),
  "title" (string or null),
  "venue" (string or null),
  "url_or_doi" (string or null)

Do not skip entries. Do not omit entries to save space. If the list is long, \
include all of it — that is the task.

--- DOCUMENT TEXT ({doc_kind}, characters {chunk_start}-{chunk_end} of \
{total_chars}) ---
{text}
--- END DOCUMENT TEXT ---
"""

CONTINUATION_PROMPT_TEMPLATE = """\
This is a continuation of the same {doc_kind}. You already extracted \
entries up to: "{last_entry}". Continue the bibliographic index from the \
next entry in the text below — do not repeat entries you already extracted.

Use the same REGIME: / TOTAL_VISIBLE: / CONTINUES: header lines, then a JSON \
array with the same keys as before, covering only the new entries found in \
this chunk.

--- DOCUMENT TEXT (continued, characters {chunk_start}-{chunk_end} of \
{total_chars}) ---
{text}
--- END DOCUMENT TEXT ---
"""

HREF_EXTRACTION_PROMPT = """\
On this landing/abstract page, find the literal href (URL) behind the link \
that leads to the full-text PDF (often labeled "Read paper", "Download PDF", \
"Full text", or similar). Reply with only that URL, exactly as it appears in \
the page's markup — do not guess or reconstruct it from the visible title \
text.

--- PAGE TEXT ---
{text}
--- END PAGE TEXT ---
"""


def extraction_prompt(text: str, doc_kind: str, chunk_start: int, chunk_end: int, total_chars: int) -> str:
    return EXTRACTION_PROMPT_TEMPLATE.format(
        doc_kind=doc_kind, text=text, chunk_start=chunk_start, chunk_end=chunk_end, total_chars=total_chars
    )


def continuation_prompt(
    text: str, doc_kind: str, last_entry: str, chunk_start: int, chunk_end: int, total_chars: int
) -> str:
    return CONTINUATION_PROMPT_TEMPLATE.format(
        doc_kind=doc_kind,
        last_entry=last_entry,
        text=text,
        chunk_start=chunk_start,
        chunk_end=chunk_end,
        total_chars=total_chars,
    )


def href_extraction_prompt(text: str) -> str:
    return HREF_EXTRACTION_PROMPT.format(text=text)

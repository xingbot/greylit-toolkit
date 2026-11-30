from greylit.extract.fetch import _extract_html_text, chunk_text


def test_extract_html_text_strips_scripts_and_nav():
    html = """
    <html><body>
    <nav>Site nav</nav>
    <script>var x = 1;</script>
    <main><h1>Report Title</h1><p>Some body text.</p></main>
    <footer>Copyright 2026</footer>
    </body></html>
    """
    text = _extract_html_text(html)
    assert "Report Title" in text
    assert "Some body text." in text
    assert "var x" not in text
    assert "Site nav" not in text
    assert "Copyright 2026" not in text


def test_chunk_text_short_text_single_chunk():
    chunks = chunk_text("short text", chunk_chars=1000)
    assert len(chunks) == 1
    start, end, chunk = chunks[0]
    assert (start, end, chunk) == (0, len("short text"), "short text")


def test_chunk_text_splits_long_text_on_paragraph_boundary():
    para = "Paragraph sentence. " * 50  # ~1000 chars per paragraph block
    text = "\n\n".join([para] * 5)
    chunks = chunk_text(text, chunk_chars=1200)
    assert len(chunks) > 1
    # chunks should cover the whole text with no gaps or overlaps
    reconstructed = "".join(c for _, _, c in chunks)
    assert reconstructed == text
    for start, end, chunk in chunks:
        assert text[start:end] == chunk

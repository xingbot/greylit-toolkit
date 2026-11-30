from greylit.extract.publishers import arxiv_pdf_url, govai_cdn_guess, rand_pdf_url


def test_rand_pdf_url_hundred_block():
    assert rand_pdf_url("RRA4999-1") == (
        "https://www.rand.org/content/dam/rand/pubs/research_reports/"
        "RRA4900/RRA4999-1/RAND_RRA4999-1.pdf"
    )


def test_rand_pdf_url_different_prefix():
    assert rand_pdf_url("RRA4741-1") == (
        "https://www.rand.org/content/dam/rand/pubs/research_reports/"
        "RRA4700/RRA4741-1/RAND_RRA4741-1.pdf"
    )


def test_rand_pdf_url_invalid_format_returns_none():
    assert rand_pdf_url("not-a-report-number") is None


def test_arxiv_pdf_url_strips_prefix():
    assert arxiv_pdf_url("arXiv:2602.16703") == "https://arxiv.org/pdf/2602.16703"
    assert arxiv_pdf_url("2602.16703") == "https://arxiv.org/pdf/2602.16703"


def test_govai_cdn_guess_shape():
    url = govai_cdn_guess("A_Biosafety_Agenda_for_AI_Bio_Governance")
    assert url.startswith("https://govai.b-cdn.net/Technical_Report_")
    assert url.endswith(".pdf")

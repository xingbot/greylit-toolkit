from greylit.extract.agent import _json_array_from_response, _parse_header


def test_parse_header_basic():
    text = "REGIME: formal_reference_list\nTOTAL_VISIBLE: 12\nCONTINUES: false\n[]"
    assert _parse_header(text, "REGIME") == "formal_reference_list"
    assert _parse_header(text, "TOTAL_VISIBLE") == "12"
    assert _parse_header(text, "CONTINUES") == "false"


def test_parse_header_missing_returns_default():
    assert _parse_header("no headers here", "REGIME", "unknown") == "unknown"


def test_json_array_from_response_plain():
    text = 'REGIME: formal_reference_list\n[{"citation_number": "1", "title": "Example"}]'
    data = _json_array_from_response(text)
    assert len(data) == 1
    assert data[0]["title"] == "Example"


def test_json_array_from_response_fenced():
    text = """REGIME: formal_reference_list
```json
[{"citation_number": "1", "title": "Example"}, {"citation_number": "2", "title": "Second"}]
```
"""
    data = _json_array_from_response(text)
    assert len(data) == 2
    assert data[1]["title"] == "Second"


def test_json_array_from_response_malformed_returns_empty():
    data = _json_array_from_response("REGIME: unknown\nnot json at all")
    assert data == []

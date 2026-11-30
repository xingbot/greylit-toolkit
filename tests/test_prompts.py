from greylit.extract.prompts import (
    SYSTEM_PROMPT,
    continuation_prompt,
    extraction_prompt,
)


def test_system_prompt_uses_bibliographic_framing_not_quoting():
    # this is the core method-level claim this package is built on (see
    # docs/METHOD.md): frame as metadata indexing, explicitly not prose quoting
    lowered = SYSTEM_PROMPT.lower()
    assert "bibliographic" in lowered
    assert "not" in lowered and "prose" in lowered


def test_extraction_prompt_asks_for_complete_list():
    prompt = extraction_prompt("some text", "report", 0, 100, 100)
    lowered = prompt.lower()
    assert "bibliographic" in lowered
    assert "do not skip" in lowered


def test_extraction_prompt_includes_chunk_text_and_bounds():
    prompt = extraction_prompt("EXAMPLE_TEXT_MARKER", "policy brief", 10, 20, 1000)
    assert "EXAMPLE_TEXT_MARKER" in prompt
    assert "10-20" in prompt
    assert "1000" in prompt
    assert "policy brief" in prompt


def test_continuation_prompt_references_last_entry():
    prompt = continuation_prompt("more text", "report", "12 Smith et al. 2020", 100, 200, 1000)
    assert "12 Smith et al. 2020" in prompt
    assert "more text" in prompt

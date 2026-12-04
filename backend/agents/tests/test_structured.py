from __future__ import annotations

import json
from unittest.mock import Mock

from langchain_core.messages import AIMessage
from pydantic import BaseModel

from shared.structured import invoke_structured


class _Section(BaseModel):
    heading: str


class _Doc(BaseModel):
    title: str
    sections: list[_Section]


def _model_returning(result: dict) -> Mock:
    model = Mock()
    model.with_structured_output.return_value.invoke.return_value = result
    return model


def _raw(args: dict) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": "_Doc", "args": args, "id": "t1"}])


def test_repairs_list_field_sent_as_json_string() -> None:
    raw = _raw({"title": "T", "sections": json.dumps([{"heading": "A"}])})
    parsed, got_raw, error = invoke_structured(
        _model_returning({"raw": raw, "parsed": None, "parsing_error": ValueError("bad")}), _Doc, []
    )
    assert error is None and got_raw is raw
    assert parsed == _Doc(title="T", sections=[_Section(heading="A")])


def test_unrepairable_output_still_returns_error() -> None:
    raw = _raw({"title": "T"})  # sections missing: nothing to decode
    parsed, _, error = invoke_structured(
        _model_returning({"raw": raw, "parsed": None, "parsing_error": ValueError("missing")}), _Doc, []
    )
    assert parsed is None and error is not None


def test_bad_json_string_is_not_repaired() -> None:
    raw = _raw({"title": "T", "sections": "[not json"})
    parsed, _, error = invoke_structured(
        _model_returning({"raw": raw, "parsed": None, "parsing_error": ValueError("bad")}), _Doc, []
    )
    assert parsed is None and error is not None


def test_model_error_log_omits_exception_content(caplog) -> None:
    model = Mock()
    model.with_structured_output.side_effect = ValueError("private model content")
    invoke_structured(model, _Doc, [])
    assert "ValueError" in caplog.text
    assert "private model content" not in caplog.text


def _stream_chunks(fragments: list[str]) -> list[dict]:
    from langchain_core.messages import AIMessageChunk

    return [
        {"raw": AIMessageChunk(content="", tool_call_chunks=[{"name": "_Doc", "args": fragment, "id": "call", "index": 0}])}
        for fragment in fragments
    ]


def test_streamed_prose_is_emitted_incrementally_without_other_block_data() -> None:
    model = Mock()
    bound = model.with_structured_output.return_value
    fragments = ['{"title":"T","sections":[{"heading":"H","blocks":[{"kind":"prose","markdown":"Hello',
                 ' world"},{"kind":"callout","title":"private"}]}]}']
    # ADR: final parse is strict | the accumulated args must validate against _Doc, so "heading"
    # is required even though it is irrelevant to the prose-streaming behavior under test
    bound.stream.return_value = iter(_stream_chunks(fragments))
    deltas = []
    parsed, _, error = invoke_structured(model, _Doc, [], on_prose_delta=deltas.append)
    assert parsed == _Doc(title="T", sections=[_Section(heading="H")])
    assert error is None
    assert len(deltas) >= 2
    assert "".join(deltas) == "Hello world"
    assert "private" not in "".join(deltas)


def test_stream_final_validation_failure_sets_parsing_error_not_partial() -> None:
    """The final args fail validation (missing required 'sections') even though an
    earlier partial of 'title' alone looked fine -- parsed must be None, not a partial doc."""
    model = Mock()
    bound = model.with_structured_output.return_value
    fragments = ['{"title":"T"}']  # no "sections" at all: final args fail _Doc validation
    bound.stream.return_value = iter(_stream_chunks(fragments))
    parsed, raw, error = invoke_structured(model, _Doc, [], on_prose_delta=lambda _: None)
    assert parsed is None
    assert error is not None
    assert raw is not None


def test_stream_ignores_a_stale_validating_partial_when_final_args_are_invalid() -> None:
    """Reproduces the production bug: an early chunk's partial parse validates
    (langchain's own streamed ``parsed``/``parsing_error`` keys say so), but the final
    accumulated tool call is invalid. The result must not be that stale partial doc."""
    from langchain_core.messages import AIMessageChunk

    model = Mock()
    bound = model.with_structured_output.return_value
    stale_partial = _Doc(title="T", sections=[_Section(heading="cut off")])
    parts = [
        {
            # This fragment alone is already complete, valid JSON for _Doc.
            "raw": AIMessageChunk(
                content="",
                tool_call_chunks=[{"name": "_Doc", "args": '{"title":"T","sections":[{"heading":"cut off"}]}', "id": "call", "index": 0}],
            ),
            # ADR: mimics langchain's per-chunk partial parse, which the bug relied on verbatim
            "parsed": stale_partial,
            "parsing_error": None,
        },
        {
            # An extra stray "}" makes the *accumulated* tool call unparseable JSON.
            "raw": AIMessageChunk(
                content="",
                tool_call_chunks=[{"name": "_Doc", "args": "}", "id": "call", "index": 0}],
            ),
            "parsed": None,
            "parsing_error": None,
        },
    ]
    bound.stream.return_value = iter(parts)
    parsed, _, error = invoke_structured(model, _Doc, [], on_prose_delta=lambda _: None)
    assert parsed != stale_partial
    assert parsed is None
    assert error is not None


def test_stream_valid_args_matches_non_streamed_parse() -> None:
    fragments = ['{"title":"T","sections":[{"heading":"A"}]}']
    model = Mock()
    bound = model.with_structured_output.return_value
    bound.stream.return_value = iter(_stream_chunks(fragments))
    streamed_parsed, _, streamed_error = invoke_structured(model, _Doc, [], on_prose_delta=lambda _: None)

    buffered_raw = _raw({"title": "T", "sections": [{"heading": "A"}]})
    buffered_parsed, _, buffered_error = invoke_structured(
        _model_returning({"raw": buffered_raw, "parsed": _Doc(title="T", sections=[_Section(heading="A")]), "parsing_error": None}),
        _Doc,
        [],
    )
    assert streamed_error is None and buffered_error is None
    assert streamed_parsed == buffered_parsed == _Doc(title="T", sections=[_Section(heading="A")])


def test_stream_only_invalid_tool_calls_still_parses_via_json() -> None:
    """When the accumulated raw tool call lands only in invalid_tool_calls (langchain's
    fallback bucket for tool calls it could not classify as valid), we still recover
    args by decoding that bucket's JSON string directly."""
    from types import SimpleNamespace

    chunk = SimpleNamespace(
        tool_call_chunks=[],
        tool_calls=[],
        invalid_tool_calls=[
            {"name": "_Doc", "args": json.dumps({"title": "T", "sections": [{"heading": "A"}]}), "id": "call"}
        ],
    )
    model = Mock()
    bound = model.with_structured_output.return_value
    bound.stream.return_value = iter([{"raw": chunk}])
    parsed, raw, error = invoke_structured(model, _Doc, [], on_prose_delta=lambda _: None)
    assert error is None
    assert parsed == _Doc(title="T", sections=[_Section(heading="A")])


def test_salvage_drops_bad_block_keeps_rest() -> None:
    from shared.schemas.response_blocks import ResponseDocument

    good_block = {"kind": "prose", "markdown": "ok"}
    bad_block = {"kind": "callout"}  # missing required "markdown": fails CalloutBlock validation
    args = {
        "title": "T",
        "summary": "S",
        "key_metrics": [],
        "sections": [{"heading": "H", "blocks": [good_block, bad_block]}],
        "open_questions": [],
    }
    raw = _raw(args)
    model = Mock()
    model.with_structured_output.return_value.invoke.return_value = {
        "raw": raw, "parsed": None, "parsing_error": ValueError("bad block"),
    }
    parsed, _, error = invoke_structured(model, ResponseDocument, [])
    assert error is None
    assert isinstance(parsed, ResponseDocument)
    assert len(parsed.sections) == 1
    assert len(parsed.sections[0].blocks) == 1
    assert parsed.sections[0].blocks[0].kind == "prose"


def test_salvage_drops_section_with_zero_valid_blocks() -> None:
    from shared.schemas.response_blocks import ResponseDocument

    good_section = {"heading": "Good", "blocks": [{"kind": "prose", "markdown": "ok"}]}
    bad_section = {"heading": "Bad", "blocks": [{"kind": "callout"}]}
    args = {
        "title": "T",
        "summary": "S",
        "key_metrics": [],
        "sections": [bad_section, good_section],
        "open_questions": [],
    }
    raw = _raw(args)
    model = Mock()
    model.with_structured_output.return_value.invoke.return_value = {
        "raw": raw, "parsed": None, "parsing_error": ValueError("bad"),
    }
    parsed, _, error = invoke_structured(model, ResponseDocument, [])
    assert error is None
    assert [section.heading for section in parsed.sections] == ["Good"]

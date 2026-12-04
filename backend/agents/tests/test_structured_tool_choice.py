"""Structured output survives a rejected forced tool_choice (Opus 5.5) and a model that
``langchain_aws`` has no capability entry for, which gets no tool_choice at all and may
reply with prose instead of calling the tool (Amazon Ergo)."""
from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from shared import structured
from shared.structured import invoke_structured, structured_model

_REJECTION = ('An error occurred (ValidationException) when calling the Converse operation: The model '
              'returned the following errors: tool_choice: type "tool" and "any" are not supported for this model.')


class _Plan(BaseModel):
    sources: list[str]
    reasoning: str


class _Bound:
    def __init__(self, owner: "_FakeModel", mode: str) -> None:
        self.owner = owner
        self.mode = mode  # "default" | "auto" | "force"

    def invoke(self, messages, *args, **kwargs):
        self.owner.calls.append(self.mode)
        if self.mode == "default" and self.owner.default_error is not None:
            raise self.owner.default_error
        if self.mode == "force" and self.owner.force_error is not None:
            raise self.owner.force_error
        return self.owner.results[self.mode]

    def stream(self, messages, *args, **kwargs):
        self.owner.calls.append(self.mode)
        if self.mode == "default" and self.owner.default_error is not None:
            raise self.owner.default_error
        yield from self.owner.results[self.mode]


class _FakeModel:
    """Minimal ChatBedrockConverse double.

    ``default_error`` models a rejected forced choice (Opus 5.5): the unmodified model raises,
    ``auto`` succeeds. With ``default_error=None`` and a ``default`` result with no tool call,
    it models an unlisted model that ignores the choice (Ergo): ``force`` succeeds instead.
    """

    def __init__(self, model_id: str, *, default_result=None, auto_result=None, force_result=None,
                 default_error=None, force_error=None, calls=None) -> None:
        self.model_id = model_id
        self.mode = "default"
        self.results = {"default": default_result, "auto": auto_result, "force": force_result}
        self.default_error = default_error if default_error is not None else (
            None if default_result is not None else ValueError(_REJECTION))
        self.force_error = force_error
        self.calls = calls if calls is not None else []

    def model_copy(self, update):
        copy = _FakeModel(self.model_id, default_result=self.results["default"], auto_result=self.results["auto"],
                          force_result=self.results["force"], default_error=self.default_error,
                          force_error=self.force_error, calls=self.calls)
        values = update.get("supports_tool_choice_values")
        copy.mode = "auto" if values == ("auto",) else "force" if values == ("tool", "any") else "default"
        return copy

    def with_structured_output(self, schema, include_raw=True):
        return _Bound(self, self.mode)


def _clear_sets() -> None:
    structured._AUTO_TOOL_CHOICE_MODELS.clear()
    structured._FORCE_TOOL_CHOICE_MODELS.clear()
    structured._FORCE_REJECTED_MODELS.clear()


@pytest.fixture(autouse=True)
def _clear_learned_models():
    _clear_sets()
    yield
    _clear_sets()


def _tool_result(args: dict) -> dict:
    raw = AIMessage(content="", tool_calls=[{"name": "_Plan", "args": args, "id": "t1"}])
    return {"raw": raw, "parsed": _Plan.model_validate(args), "parsing_error": None}


def test_rejected_tool_choice_retries_with_auto_and_is_remembered():
    model = _FakeModel("us.anthropic.claude-opus-5-5", auto_result=_tool_result({"sources": ["pubmed"], "reasoning": "r"}))
    result = structured_model(model, _Plan).invoke([])
    assert result["parsed"] == _Plan(sources=["pubmed"], reasoning="r")
    assert model.calls == ["default", "auto"]

    # The next call for the same model goes straight to auto: no failed round trip.
    structured_model(model, _Plan).invoke([])
    assert model.calls == ["default", "auto", "auto"]


def test_auto_reply_as_json_text_is_parsed():
    raw = AIMessage(content='```json\n{"sources": ["chembl"], "reasoning": "text reply"}\n```')
    model = _FakeModel("us.anthropic.claude-opus-5-5", auto_result={"raw": raw, "parsed": None, "parsing_error": None})
    result = structured_model(model, _Plan).invoke([])
    assert result["parsed"] == _Plan(sources=["chembl"], reasoning="text reply")
    assert result["parsing_error"] is None


def test_other_errors_are_not_swallowed():
    model = _FakeModel("us.anthropic.claude-opus-5-5", default_error=RuntimeError("throttled"))
    with pytest.raises(RuntimeError, match="throttled"):
        structured_model(model, _Plan).invoke([])
    assert model.calls == ["default"]


def test_invoke_structured_recovers_through_auto():
    model = _FakeModel("us.anthropic.claude-opus-5-5", auto_result=_tool_result({"sources": ["pubmed"], "reasoning": "r"}))
    parsed, _, error = invoke_structured(model, _Plan, [])
    assert error is None and parsed == _Plan(sources=["pubmed"], reasoning="r")


def test_stream_rejection_retries_with_auto():
    chunk = AIMessage(content="", tool_calls=[{"name": "_Plan", "args": {"sources": ["pubmed"], "reasoning": "s"}, "id": "t1"}])
    model = _FakeModel("us.anthropic.claude-opus-5-5", auto_result=[{"raw": chunk}])
    parts = list(structured_model(model, _Plan).stream([]))
    assert parts == [{"raw": chunk}]
    assert model.calls == ["default", "auto"]


def _no_tool_call_result(text: str) -> dict:
    """Models a model that answered in plain text instead of calling the tool (no exception)."""
    return {"raw": AIMessage(content=text, tool_calls=[]), "parsed": None, "parsing_error": None}


def test_no_tool_call_retries_forced_and_is_remembered():
    """Amazon Ergo: no capability entry in langchain_aws, no tool_choice sent, no tool called."""
    model = _FakeModel(
        "us.amazon.ergo-1.0",
        default_result=_no_tool_call_result("some prose, no tool call"),
        force_result=_tool_result({"sources": ["pubmed", "biorxiv"], "reasoning": "r"}),
    )
    result = structured_model(model, _Plan).invoke([])
    assert result["parsed"] == _Plan(sources=["pubmed", "biorxiv"], reasoning="r")
    assert model.calls == ["default", "force"]

    # The next call for the same model goes straight to forced: no wasted round trip.
    structured_model(model, _Plan).invoke([])
    assert model.calls == ["default", "force", "force"]


def test_default_call_with_a_tool_call_is_not_retried():
    """A model that already calls the tool on its own default choice is left alone."""
    model = _FakeModel("us.amazon.nova-lite-v1:0", default_result=_tool_result({"sources": ["pubmed"], "reasoning": "r"}))
    result = structured_model(model, _Plan).invoke([])
    assert result["parsed"] == _Plan(sources=["pubmed"], reasoning="r")
    assert model.calls == ["default"]


def test_forced_json_text_reply_is_parsed_like_auto():
    raw = AIMessage(content='{"sources": ["pubmed"], "reasoning": "forced text reply"}', tool_calls=[])
    model = _FakeModel(
        "us.amazon.ergo-1.0",
        default_result=_no_tool_call_result("prose"),
        force_result={"raw": raw, "parsed": None, "parsing_error": None},
    )
    result = structured_model(model, _Plan).invoke([])
    assert result["parsed"] == _Plan(sources=["pubmed"], reasoning="forced text reply")


def test_forcing_itself_rejected_keeps_the_original_safe_result_not_a_crash():
    """Mistral Pixtral: unforced call cleanly returns no tool call (parsed=None, no exception);
    forcing then fails with wording `_is_tool_choice_rejection` does not match. This must degrade
    to the original result, not raise -- a regression caught by live testing against Pixtral."""
    model = _FakeModel(
        "us.mistral.pixtral-large-2502-v1:0",
        default_result=_no_tool_call_result("prose, no tool call"),
        force_error=ValueError('This model doesn\'t support the toolConfig.toolChoice.tool field, please reformat.'),
    )
    result = structured_model(model, _Plan).invoke([])
    assert result["parsed"] is None
    assert model.calls == ["default", "force"]
    assert "us.mistral.pixtral-large-2502-v1:0" in structured._FORCE_REJECTED_MODELS
    assert "us.mistral.pixtral-large-2502-v1:0" not in structured._FORCE_TOOL_CHOICE_MODELS

    # The next call for the same model does not repeat the failed force round trip.
    structured_model(model, _Plan).invoke([])
    assert model.calls == ["default", "force", "default"]


def test_already_parsed_result_is_not_retried_even_with_empty_tool_calls():
    """A caller (or a test fixture) that sets `parsed` directly on an AIMessage with no explicit
    `tool_calls` (defaults to `[]`) must not be force-retried -- `parsed` already answers it."""
    raw = AIMessage(content="")  # tool_calls defaults to []
    model = _FakeModel("us.amazon.nova-lite-v1:0",
                       default_result={"raw": raw, "parsed": _Plan(sources=[], reasoning="r"), "parsing_error": None})
    result = structured_model(model, _Plan).invoke([])
    assert result["parsed"] == _Plan(sources=[], reasoning="r")
    assert model.calls == ["default"]
    assert "us.amazon.nova-lite-v1:0" not in structured._FORCE_TOOL_CHOICE_MODELS


def test_stream_does_not_retry_forced_on_no_tool_call():
    """Streaming keeps only the rejection->auto fallback; a no-tool-call result is returned as is,
    never retried forced, since partial prose may already have been shown to the user."""
    no_call_chunk = AIMessage(content="plain prose, no tool", tool_calls=[])
    model = _FakeModel("us.amazon.ergo-1.0", default_result=[{"raw": no_call_chunk}])
    parts = list(structured_model(model, _Plan).stream([]))
    assert parts == [{"raw": no_call_chunk}]
    assert model.calls == ["default"]
    assert "us.amazon.ergo-1.0" not in structured._FORCE_TOOL_CHOICE_MODELS

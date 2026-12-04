"""Structured output survives a model that rejects a forced tool_choice (Opus 5.5)."""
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
    def __init__(self, owner: "_FakeModel") -> None:
        self.owner = owner

    def invoke(self, messages, *args, **kwargs):
        self.owner.calls.append(self.owner.auto)
        if not self.owner.auto:
            raise self.owner.forced_error
        return self.owner.auto_result

    def stream(self, messages, *args, **kwargs):
        self.owner.calls.append(self.owner.auto)
        if not self.owner.auto:
            raise self.owner.forced_error
        yield from self.owner.auto_parts


class _FakeModel:
    """Minimal ChatBedrockConverse double: forced tool choice fails, ``auto`` works."""

    def __init__(self, model_id: str, *, auto_result=None, auto_parts=(), forced_error=None, calls=None) -> None:
        self.model_id = model_id
        self.auto = False
        self.auto_result = auto_result
        self.auto_parts = list(auto_parts)
        self.forced_error = forced_error or ValueError(_REJECTION)
        self.calls = calls if calls is not None else []

    def model_copy(self, update):
        copy = _FakeModel(self.model_id, auto_result=self.auto_result, auto_parts=self.auto_parts,
                          forced_error=self.forced_error, calls=self.calls)
        copy.auto = update.get("supports_tool_choice_values") == ("auto",)
        return copy

    def with_structured_output(self, schema, include_raw=True):
        return _Bound(self)


@pytest.fixture(autouse=True)
def _clear_learned_models():
    structured._AUTO_TOOL_CHOICE_MODELS.clear()
    yield
    structured._AUTO_TOOL_CHOICE_MODELS.clear()


def _tool_result(args: dict) -> dict:
    raw = AIMessage(content="", tool_calls=[{"name": "_Plan", "args": args, "id": "t1"}])
    return {"raw": raw, "parsed": _Plan.model_validate(args), "parsing_error": None}


def test_rejected_tool_choice_retries_with_auto_and_is_remembered():
    model = _FakeModel("us.anthropic.claude-opus-5-5", auto_result=_tool_result({"sources": ["pubmed"], "reasoning": "r"}))
    result = structured_model(model, _Plan).invoke([])
    assert result["parsed"] == _Plan(sources=["pubmed"], reasoning="r")
    assert model.calls == [False, True]

    # The next call for the same model goes straight to auto: no failed round trip.
    structured_model(model, _Plan).invoke([])
    assert model.calls == [False, True, True]


def test_auto_reply_as_json_text_is_parsed():
    raw = AIMessage(content='```json\n{"sources": ["chembl"], "reasoning": "text reply"}\n```')
    model = _FakeModel("us.anthropic.claude-opus-5-5", auto_result={"raw": raw, "parsed": None, "parsing_error": None})
    result = structured_model(model, _Plan).invoke([])
    assert result["parsed"] == _Plan(sources=["chembl"], reasoning="text reply")
    assert result["parsing_error"] is None


def test_other_errors_are_not_swallowed():
    model = _FakeModel("us.anthropic.claude-opus-5-5", forced_error=RuntimeError("throttled"))
    with pytest.raises(RuntimeError, match="throttled"):
        structured_model(model, _Plan).invoke([])
    assert model.calls == [False]


def test_invoke_structured_recovers_through_auto():
    model = _FakeModel("us.anthropic.claude-opus-5-5", auto_result=_tool_result({"sources": ["pubmed"], "reasoning": "r"}))
    parsed, _, error = invoke_structured(model, _Plan, [])
    assert error is None and parsed == _Plan(sources=["pubmed"], reasoning="r")


def test_stream_rejection_retries_with_auto():
    chunk = AIMessage(content="", tool_calls=[{"name": "_Plan", "args": {"sources": ["pubmed"], "reasoning": "s"}, "id": "t1"}])
    model = _FakeModel("us.anthropic.claude-opus-5-5", auto_parts=[{"raw": chunk}])
    parts = list(structured_model(model, _Plan).stream([]))
    assert parts == [{"raw": chunk}]
    assert model.calls == [False, True]

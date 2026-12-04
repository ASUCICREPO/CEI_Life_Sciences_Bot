"""Best-effort structured model calls that never raise.

Contract: ``model`` is a plain (unbound) chat model. This helper binds
``with_structured_output(schema, include_raw=True)`` itself on every call, so
callers pass a fresh ``get_model(...)`` result and never touch the binding.
"""

from __future__ import annotations

import json
import logging
import typing
from typing import Annotated, Any, Callable

from langchain_core.messages import AIMessage

logger = logging.getLogger(__name__)


def _get_raw_args(raw: AIMessage | None) -> dict[str, Any] | None:
    """Best-effort tool-call args dict from a model response.

    Prefers the first valid tool call; falls back to decoding the first
    invalid tool call's raw JSON string. Returns ``None`` if neither yields a
    dict -- callers treat that as "no structured output at all".
    """
    tool_calls = getattr(raw, "tool_calls", None) or []
    if tool_calls:
        args = tool_calls[0].get("args")
        if isinstance(args, dict):
            return args
    invalid_tool_calls = getattr(raw, "invalid_tool_calls", None) or []
    if invalid_tool_calls:
        raw_args = invalid_tool_calls[0].get("args")
        if isinstance(raw_args, str):
            try:
                decoded = json.loads(raw_args)
            except ValueError:
                return None
            if isinstance(decoded, dict):
                return decoded
    return None


def _repair_stringified_fields(schema: type, raw: AIMessage | None) -> Any | None:
    """Re-validate tool-call args after decoding top-level fields that hold JSON text.

    Models sometimes send a list or object field (for example ``sections``) as a
    JSON string. Only top-level ``str`` values that start with ``[`` or ``{`` are
    decoded; anything else is left as the model sent it.
    """
    args = _get_raw_args(raw)
    if args is None or not hasattr(schema, "model_validate"):
        return None
    repaired: dict[str, Any] = {}
    changed = False
    for key, value in args.items():
        if isinstance(value, str) and value.lstrip()[:1] in ("[", "{"):
            try:
                repaired[key] = json.loads(value)
                changed = True
                continue
            except ValueError:
                pass
        repaired[key] = value
    if not changed:
        return None
    try:
        return schema.model_validate(repaired)
    except Exception:  # ADR: repair is best effort | the caller still has its prose fallback
        return None


def _list_item_type(annotation: Any) -> Any | None:
    """The item type of a (possibly ``Annotated``) ``list[...]`` field annotation."""
    if typing.get_origin(annotation) is Annotated:
        annotation = typing.get_args(annotation)[0]
    if typing.get_origin(annotation) is list:
        args = typing.get_args(annotation)
        if args:
            return args[0]
    return None


def _section_schema(schema: type) -> type | None:
    """The per-section model class if ``schema`` looks like a ResponseDocument.

    Detected structurally (a ``sections: list[<model with a 'blocks' field>]``
    field) rather than by importing a concrete schema, so this also works for
    ResponseDocument-shaped schemas introduced later.
    """
    fields = getattr(schema, "model_fields", None) or {}
    field = fields.get("sections")
    if field is None:
        return None
    section_type = _list_item_type(getattr(field, "annotation", None))
    if (
        section_type is not None
        and hasattr(section_type, "model_validate")
        and "blocks" in (getattr(section_type, "model_fields", None) or {})
    ):
        return section_type
    return None


def _salvage_response_document(schema: type, raw: AIMessage | None) -> tuple[Any, list[str]] | None:
    """Best-effort rebuild of a ResponseDocument-like schema, dropping only the
    sections/blocks that fail validation. Returns ``(document, dropped_locations)``
    -- locations are index paths only (for example ``sections[1].blocks[0]``),
    never field content. Returns ``None`` if nothing usable survives.
    """
    section_schema = _section_schema(schema)
    if section_schema is None:
        return None
    args = _get_raw_args(raw)
    if not isinstance(args, dict):
        return None
    sections = args.get("sections")
    if not isinstance(sections, list):
        return None

    dropped: list[str] = []
    kept_sections: list[dict[str, Any]] = []
    for section_index, section in enumerate(sections):
        if not isinstance(section, dict) or not isinstance(section.get("blocks"), list):
            dropped.append(f"sections[{section_index}]")
            continue
        kept_blocks: list[Any] = []
        for block_index, block in enumerate(section["blocks"]):
            try:
                # ADR: validate a single-block section | reuses the real block union check
                section_schema.model_validate({**section, "blocks": [block]})
            except Exception:
                dropped.append(f"sections[{section_index}].blocks[{block_index}]")
                continue
            kept_blocks.append(block)
        if not kept_blocks:
            dropped.append(f"sections[{section_index}]")
            continue
        kept_sections.append({**section, "blocks": kept_blocks})

    if not kept_sections:
        return None
    try:
        rebuilt = schema.model_validate({**args, "sections": kept_sections})
    except Exception:
        return None
    return rebuilt, dropped


def _log_parsing_error(schema: type, error: Exception) -> None:
    payload: dict[str, Any] = {
        "event": "invoke_structured_parsing_error",
        "schema": schema.__name__,
        "error_type": type(error).__name__,
    }
    errors = getattr(error, "errors", None)
    if callable(errors):
        try:
            # ADR: loc/type only | msg/input can carry model-generated content
            payload["errors"] = [{"loc": e.get("loc"), "type": e.get("type")} for e in error.errors()[:20]]
        except Exception:  # ADR: logging must never raise | best-effort diagnostics only
            pass
    logger.warning(payload)


def _log_complete(schema: type, outcome: str, raw: AIMessage | None) -> None:
    metadata = getattr(raw, "response_metadata", None) if raw is not None else None
    stop_reason = None
    if isinstance(metadata, dict):
        stop_reason = metadata.get("stopReason") or metadata.get("stop_reason")
    usage = getattr(raw, "usage_metadata", None) if raw is not None else None
    logger.info({
        "event": "invoke_structured_complete",
        "schema": schema.__name__,
        "outcome": outcome,
        "stop_reason": stop_reason,
        "usage_metadata": usage,
    })


def invoke_structured(
    model: Any,
    schema: type,
    messages: list[dict[str, str]],
    *,
    on_prose_delta: Callable[[str], None] | None = None,
) -> tuple[Any | None, AIMessage | None, str | None]:
    """Invoke ``model`` for a structured ``schema`` response.

    Returns ``(parsed, raw, error)``. ``parsed`` is ``None`` on any failure --
    a raised exception, a model-reported ``parsing_error``, or a missing
    ``parsed`` value -- so callers can fall back to a plain-text path.
    """
    try:
        structured_model = model.with_structured_output(schema, include_raw=True)
        if on_prose_delta is None:
            result = structured_model.invoke(messages)
        else:
            result = _stream_structured(structured_model, schema, messages, on_prose_delta)
    except Exception as exc:  # ADR: catch-all | callers need a guaranteed fallback, never a crash
        logger.warning({"event": "invoke_structured_error", "schema": schema.__name__, "error_type": type(exc).__name__})
        return None, None, type(exc).__name__

    if not isinstance(result, dict):
        return None, None, f"unexpected structured result type: {type(result).__name__}"

    raw = result.get("raw")
    parsing_error = result.get("parsing_error")
    parsed = result.get("parsed")

    if parsing_error is None and parsed is not None:
        _log_complete(schema, "parsed", raw)
        return parsed, raw, None

    if parsing_error is None:
        parsing_error = ValueError("structured output missing 'parsed'")
    _log_parsing_error(schema, parsing_error)

    repaired = _repair_stringified_fields(schema, raw)
    if repaired is not None:
        logger.info({"event": "invoke_structured_repaired", "schema": schema.__name__})
        _log_complete(schema, "repaired", raw)
        return repaired, raw, None

    salvaged = _salvage_response_document(schema, raw)
    if salvaged is not None:
        salvaged_doc, dropped = salvaged
        logger.info({"event": "invoke_structured_salvaged", "schema": schema.__name__, "dropped": dropped})
        _log_complete(schema, "salvaged", raw)
        return salvaged_doc, raw, None

    _log_complete(schema, "failed", raw)
    return None, raw, type(parsing_error).__name__


def _stream_structured(
    model: Any, schema: type, messages: list[dict[str, str]], emit: Callable[[str], None]
) -> dict[str, Any]:
    """Stream model-authored prose from partial structured tool-call arguments.

    Only the first typed prose block is exposed while streaming; arbitrary tool JSON,
    model metadata and all non-prose blocks remain private until full validation.
    """
    # ADR: ignore streamed partial parsed/parsing_error | langchain's parse_result(partial=True)
    # returns None on any validation error and can also return a validating-but-cut-off partial
    # doc; the accumulated raw tool call is re-parsed strictly below instead.
    from langchain_core.utils.json import parse_partial_json
    from shared.schemas.response_blocks import ProseBlock

    raw = None
    args = ""
    shown = ""
    disabled = False
    tool_index = None
    for part in model.stream(messages):
        if not isinstance(part, dict):
            continue
        chunk = part.get("raw")
        if chunk is not None:
            raw = chunk if raw is None else raw + chunk
            for call in getattr(chunk, "tool_call_chunks", []) or []:
                index = call.get("index")
                if tool_index is None and index is not None:
                    tool_index = index
                if index is not None and tool_index is not None and index != tool_index:
                    continue
                fragment = call.get("args")
                if isinstance(fragment, str):
                    args += fragment
            if not disabled and args:
                try:
                    partial = parse_partial_json(args)
                    sections = partial.get("sections", []) if isinstance(partial, dict) else []
                    candidates = [block for section in sections if isinstance(section, dict)
                                  for block in section.get("blocks", []) if isinstance(block, dict)
                                  and block.get("kind") == "prose"]
                    if candidates:
                        text = ProseBlock.model_validate(candidates[0]).markdown
                        if not text.startswith(shown):
                            disabled = True
                        elif text != shown:
                            emit(text[len(shown):])
                            shown = text
                except (TypeError, ValueError, KeyError):
                    pass  # incomplete JSON or incomplete block; wait for the next model chunk

    result: dict[str, Any] = {"raw": raw}
    final_args = _get_raw_args(raw)
    if final_args is None:
        result["parsed"] = None
        result["parsing_error"] = ValueError("no tool call")
    else:
        try:
            result["parsed"] = schema.model_validate(final_args)
            result["parsing_error"] = None
        except Exception as exc:
            result["parsed"] = None
            result["parsing_error"] = exc
    return result

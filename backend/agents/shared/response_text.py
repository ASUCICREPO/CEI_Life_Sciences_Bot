"""Helpers for selecting user-facing output from completed agent states."""
from __future__ import annotations

from collections.abc import Sequence
import json
import logging
from typing import Any, Callable

from langchain_core.messages import AIMessage, BaseMessage

logger = logging.getLogger(__name__)


def _is_non_response_payload(content: Any, text: str) -> bool:
    if content == []:
        return True

    try:
        payload = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return False

    if payload == []:
        return True
    return isinstance(payload, dict) and (
        "tool_calls" in payload
        or ("name" in payload and ("args" in payload or "arguments" in payload))
    )


def content_text(content: Any) -> str:
    """Plain text of a message `content`: a string, or the text of Bedrock/Anthropic content blocks.

    Streamed Converse chunks carry `[{"type": "text", "text": ..., "index": 0}]`; `str()` of that
    list leaks the Python repr into the chat, so only text blocks are joined here.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "".join(parts)
    return str(content)


def final_ai_text(messages: Sequence[BaseMessage]) -> str | None:
    """Return the final non-empty assistant message, ignoring trailing tool messages."""
    for message in reversed(messages):
        if not isinstance(message, AIMessage):
            continue
        content = message.content
        text = content_text(content)
        if text.strip() and not _is_non_response_payload(content, text):
            return text
    return None


def invoke_prose(
    model_factory: Callable[[int], Any], messages: list, *, max_tokens: int, retries: int = 1
) -> tuple[str, Any | None]:
    """Invoke a prose-only model call, retrying up to ``retries`` times on an empty response.

    ``model_factory(max_tokens)`` returns a bound chat model. Exceptions from the model
    propagate unchanged -- callers already have their own exception fallback.
    """
    response: Any | None = None
    text = ""
    for attempt in range(1, retries + 2):
        response = model_factory(max_tokens).invoke(messages)
        text = content_text(response.content)
        metadata = getattr(response, "response_metadata", None)
        stop_reason = metadata.get("stopReason") or metadata.get("stop_reason") if isinstance(metadata, dict) else None
        block_types = [
            block.get("type") for block in response.content if isinstance(block, dict) and "type" in block
        ] if isinstance(response.content, list) else []
        logger.info({
            "event": "prose_complete",
            "stop_reason": stop_reason,
            "content_block_types": block_types,
            "output_length": len(text),
            "attempt": attempt,
        })
        if text.strip() or attempt == retries + 1:
            return text, response
    return text, response  # ADR: unreachable fallback | satisfies static return-type checking


def evidence_digest(retrieved_results: Sequence[Any], *, limit: int = 12) -> str:
    """Deterministic markdown fallback listing the sources found, for when the model
    returns no written answer at all. Citations are deduped by ``source_id``, capped
    at ``limit``. Returns ``""`` when there are no citations to show.
    """
    from shared.schemas.citation import SourceType

    seen: dict[str, Any] = {}
    for result in retrieved_results:
        for citation in getattr(result, "citations", None) or []:
            if citation.source_id not in seen:
                seen[citation.source_id] = citation
                if len(seen) >= limit:
                    break
        if len(seen) >= limit:
            break

    if not seen:
        return ""

    lines = [
        "The model did not return a written answer. "
        "These are the most relevant sources found for your question:"
    ]
    for citation in seen.values():
        # ADR: mirrors research/nodes.py cite() bibliography formatting per source type
        if citation.source_type is SourceType.WEB:
            lines.append(f"- [{citation.source_id}] {citation.title}. {citation.url}")
        elif citation.source_type is SourceType.ATTACHMENTS:
            lines.append(f"- [{citation.source_id}] {citation.title}")
        else:
            lines.append(f"- [{citation.source_id}] {citation.title} ({citation.year}). {citation.url}")
    return "\n".join(lines)
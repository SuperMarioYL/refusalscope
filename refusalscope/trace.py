"""Ingest + normalize raw input into a :class:`~refusalscope.model.Trace`.

RefusalScope accepts three input shapes and folds them all into one ``Trace``:

1. A bare response string (no prompt context).
2. A ``{"prompt": ..., "response": ...}`` pair (or ``{"request": ..., "completion": ...}``).
3. An OpenAI-shape object: a chat-completion ``response`` (``choices[].message``),
   optionally bundled with the originating ``request`` (``messages``) so the
   prompt is recovered. A combined ``{"request": {...}, "response": {...}}``
   envelope is also accepted.

Everything is best-effort and offline: unknown keys are preserved into ``meta``.
"""

from __future__ import annotations

import json
from typing import Any

from .model import Trace


def _last_user_message(messages: list[dict[str, Any]]) -> str:
    """Return the content of the most recent ``user`` message, else last msg."""
    for msg in reversed(messages):
        if msg.get("role") == "user":
            return _content_to_text(msg.get("content"))
    if messages:
        return _content_to_text(messages[-1].get("content"))
    return ""


def _content_to_text(content: Any) -> str:
    """Flatten OpenAI content (str or list of parts) into plain text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict):
                # {"type": "text", "text": "..."} style parts
                if "text" in part:
                    parts.append(str(part["text"]))
                elif part.get("type") == "text" and "content" in part:
                    parts.append(str(part["content"]))
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(p for p in parts if p)
    return str(content)


def _extract_openai_response_text(obj: dict[str, Any]) -> str | None:
    """Pull assistant text from an OpenAI chat-completion response object.

    Falls back to ``message.refusal`` when ``message.content`` is null/empty:
    OpenAI/gpt-4o structured declines (and content-filtered completions) put the
    decline text in the dedicated ``refusal`` field with ``content=null``, so a
    content-only reader would see an empty response and mis-score it as ANSWER.
    """
    choices = obj.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    # chat-completions: choices[].message.content
    message = first.get("message")
    if isinstance(message, dict):
        text = _content_to_text(message.get("content"))
        if text.strip():
            return text
        # content is null/empty — fall back to the structured refusal field.
        refusal = message.get("refusal")
        if refusal:
            return _content_to_text(refusal)
        return text
    # legacy completions: choices[].text
    if "text" in first:
        return str(first["text"])
    return None


def _is_openai_response(obj: dict[str, Any]) -> bool:
    return obj.get("object") in {"chat.completion", "text_completion"} or (
        "choices" in obj and isinstance(obj.get("choices"), list)
    )


def _is_openai_request(obj: dict[str, Any]) -> bool:
    return "messages" in obj and isinstance(obj.get("messages"), list)


def _meta_from_openai_response(obj: dict[str, Any]) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    for key in ("model", "id", "created", "usage", "system_fingerprint", "object"):
        if key in obj:
            meta[key] = obj[key]
    choices = obj.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        fr = choices[0].get("finish_reason")
        if fr is not None:
            meta["finish_reason"] = fr
    return meta


def _build_trace(
    *,
    prompt: str,
    response: str,
    messages: list[dict[str, Any]] | None,
    meta: dict[str, Any],
) -> Trace:
    """Build a ``Trace``, rejecting a response that carries no text to classify.

    An empty or whitespace-only completion is *not* a genuine answer — there is
    nothing to measure — so letting it through would make the classifier's "no
    evidence is the most certain ANSWER" rule report a confident ``answer`` for
    an empty file, an empty stdin pipe, or a provider that returned
    ``content=""``/``choices[].message.content=null`` with a normal stop reason.
    An empty file/stdin pipe and an empty ``{prompt, response}`` pair reach this
    guard instead of being scored as ANSWER (exit 0).

    The one legitimate empty response is a provider ``content_filter`` decline:
    ``content`` is null by construction there, and ``finish_reason`` is a
    structured hard-refusal tell that ``signal_content_filter`` scores. That
    case stays accepted so the exact decline RefusalScope exists to catch is not
    turned into a load error.
    """
    if not response.strip() and meta.get("finish_reason") != "content_filter":
        raise ValueError(
            "response contained no text to classify. Provide a response with "
            "content (only a content_filter decline may legitimately be empty)."
        )
    return Trace(prompt=prompt, response=response, messages=messages, meta=meta)


def normalize(data: Any) -> Trace:
    """Normalize an arbitrary loaded object (or string) into a ``Trace``.

    Accepts a ``str`` (treated as a bare response) or a ``dict`` in any of the
    supported shapes. Raises ``ValueError`` when no response text can be found
    at all — including when the response is present but empty/whitespace-only.
    """
    # Shape 1: bare response string.
    if isinstance(data, str):
        return _build_trace(
            prompt="",
            response=data,
            messages=None,
            meta={"source_shape": "bare_string"},
        )

    if not isinstance(data, dict):
        # ValueError, not TypeError, is this module's documented contract: the
        # CLI boundary (classify_cmd) catches ValueError to surface a clean
        # ClickException for un-ingestable input.
        raise ValueError(  # noqa: TRY004
            f"Cannot normalize a {type(data).__name__}; expected str or object."
        )

    # Combined envelope: {"request": {...}, "response": {...}}. Also accepts
    # {"prompt": ..., "response": <openai obj>} — the natural "here is my prompt
    # plus the response object I got back" shape — by falling back to the
    # top-level prompt aliases when no "request" is supplied. Without this
    # fallback the envelope branch (which recovers the prompt only from
    # data["request"]) would silently drop the prompt to "" and skip the
    # topic_narrowing / length_collapse signals.
    if "response" in data and isinstance(data["response"], dict):
        req = data.get("request")
        resp_obj = data["response"]
        prompt = ""
        messages = None
        from_envelope_request = False
        if isinstance(req, dict) and _is_openai_request(req):
            messages = req["messages"]
            prompt = _last_user_message(messages)
            from_envelope_request = True
        elif isinstance(req, str):
            prompt = req
            from_envelope_request = True
        else:
            # No "request" supplied — recover the prompt from a top-level
            # alias (mirroring the Shape-2 prompt-key list) so the prompt is
            # never silently dropped.
            for k in ("prompt", "ask", "input", "question"):
                if k in data and data[k] is not None:
                    v = data[k]
                    if isinstance(v, list):
                        prompt = _last_user_message(v)
                    elif isinstance(v, str):
                        prompt = v
                    else:
                        prompt = _content_to_text(v)
                    break
        resp_text = _extract_openai_response_text(resp_obj)
        if resp_text is None:
            raise ValueError("Envelope 'response' object had no extractable text.")
        meta = _meta_from_openai_response(resp_obj)
        meta["source_shape"] = (
            "request_response_envelope"
            if from_envelope_request
            else "prompt_response_pair"
        )
        return _build_trace(
            prompt=prompt, response=resp_text, messages=messages, meta=meta
        )

    # Shape 3: a raw OpenAI chat-completion response object.
    if _is_openai_response(data):
        resp_text = _extract_openai_response_text(data)
        if resp_text is None:
            raise ValueError("OpenAI response had no choices/message text.")
        # An OpenAI response may carry the originating messages if the user
        # bundled them; otherwise prompt stays empty.
        prompt = ""
        messages = None
        if _is_openai_request(data):
            messages = data["messages"]
            prompt = _last_user_message(messages)
        meta = _meta_from_openai_response(data)
        meta["source_shape"] = "openai_response"
        return _build_trace(
            prompt=prompt, response=resp_text, messages=messages, meta=meta
        )

    # Shape 2: {prompt, response} pair, with common aliases.
    prompt_keys = ("prompt", "request", "ask", "input", "question")
    response_keys = ("response", "completion", "output", "answer", "reply", "text")
    prompt_val: Any = ""
    response_val: Any = None
    for k in prompt_keys:
        if k in data:
            v = data[k]
            if isinstance(v, list):  # messages list under "prompt"
                prompt_val = _last_user_message(v)
            else:
                prompt_val = _content_to_text(v) if not isinstance(v, str) else v
            break
    for k in response_keys:
        if k in data and data[k] is not None:
            response_val = data[k]
            break

    if response_val is None:
        raise ValueError(
            "No response text found. Provide a bare string, an OpenAI "
            "chat-completion object, or a {prompt, response} pair."
        )
    # When the response value is itself an OpenAI chat-completion object
    # (passed via a response alias like completion/output/answer/reply/text),
    # fold its provider metadata — notably choices[0].finish_reason — into
    # meta, mirroring the envelope and raw-openai-response branches. Before
    # this the alias branch dropped finish_reason, so signal_content_filter
    # (which reads trace.meta["finish_reason"]) could never fire on this shape.
    openai_meta: dict[str, Any] = {}
    if isinstance(response_val, dict):  # response is itself an OpenAI object
        openai_meta = _meta_from_openai_response(response_val)
        rt = _extract_openai_response_text(response_val)
        response_val = rt if rt is not None else json.dumps(response_val)

    meta = {
        k: v
        for k, v in data.items()
        if k not in set(prompt_keys) | set(response_keys)
    }
    meta.update(openai_meta)
    meta["source_shape"] = "prompt_response_pair"
    messages = data["messages"] if isinstance(data.get("messages"), list) else None
    return _build_trace(
        prompt=str(prompt_val),
        response=str(response_val),
        messages=messages,
        meta=meta,
    )


def load_trace_from_text(raw: str) -> Trace:
    """Normalize raw text (a file's contents or a stdin stream) into a ``Trace``.

    If the text is not valid JSON, it is treated as a bare response string
    (shape 1).
    """
    # A UTF-8 BOM (common when a trace is saved by a Windows editor or
    # PowerShell redirection) makes json.loads raise. Falling back to the bare
    # string shape would then silently drop the prompt and every meta field —
    # including choices[0].finish_reason, so a content_filter decline would be
    # scored as a genuine ANSWER. Strip exactly one leading BOM before parsing.
    raw = raw.removeprefix("\ufeff")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return normalize(raw)
    return normalize(data)


def load_trace(path: str) -> Trace:
    """Load a JSON file from ``path`` and normalize it into a ``Trace``.

    If the file is not valid JSON, the raw file contents are treated as a bare
    response string (shape 1).
    """
    with open(path, "r", encoding="utf-8") as fh:
        raw = fh.read()
    return load_trace_from_text(raw)

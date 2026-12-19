"""Trajectory extraction and processing utilities.

This module provides functions for extracting, redacting, and truncating
trajectory data from ADK agent execution events.

The main entry point is [`extract_trajectory`][gepa_adk.utils.events.extract_trajectory],
which orchestrates a three-stage pipeline:

1. Extract raw data (tool calls, state deltas, token usage); each tool call
   carries the response dict matched to it by call ID, and its time in
   seconds from the first event
2. Apply redaction to sensitive fields
3. Apply truncation to oversized strings

All functions except [`extract_trajectory`][gepa_adk.utils.events.extract_trajectory]
are private helpers prefixed with underscore. The extraction logic is designed
to gracefully handle both real ADK Event objects and test mocks.

Attributes:
    extract_trajectory (function): Main trajectory extraction API with
        configurable redaction and truncation.
    extract_reasoning_from_events (function): Extract reflection reasoning
        from ADK events, preferring thought-tagged parts.
    extract_output_from_state (function): Read an agent's output from
        session state by ``output_key``, rendering structured values
        (dict, list, pydantic model) as JSON text, including pydantic
        models and other values nested inside a dict or list.

Exported Functions:
    - [`extract_trajectory`][gepa_adk.utils.events.extract_trajectory]:
      Main extraction API with configuration support
    - [`extract_reasoning_from_events`][gepa_adk.utils.events.extract_reasoning_from_events]:
      Extract reflection reasoning from event stream

Examples:
    Extract reasoning from events:

    ```python
    from gepa_adk.utils.events import extract_reasoning_from_events

    reasoning = extract_reasoning_from_events(captured_events)
    ```

See Also:
    - [`gepa_adk.domain.trajectory`][gepa_adk.domain.trajectory]:
      Domain models (ADKTrajectory, ToolCallRecord)
    - [`gepa_adk.domain.types`][gepa_adk.domain.types]:
      Configuration (TrajectoryConfig)

Notes:
    These utilities handle infrastructure concerns like data transformation
    and security (redaction), not domain logic. They consume domain models
    but don't define them.
"""

import json
from typing import Any

import structlog
from pydantic import BaseModel
from pydantic_core import to_jsonable_python

from gepa_adk.domain.trajectory import ADKTrajectory, TokenUsage, ToolCallRecord
from gepa_adk.domain.types import TrajectoryConfig

logger = structlog.get_logger(__name__)


def _redact_sensitive(
    data: Any,
    sensitive_keys: tuple[str, ...],
    marker: str = "[REDACTED]",
) -> Any:
    """Recursively redact sensitive fields from nested data structures.

    Traverses dictionaries and sequences to replace values of sensitive keys
    with a redaction marker. Returns a new data structure without modifying
    the input.

    Args:
        data: Data structure to redact (dict, list, tuple, or primitive).
        sensitive_keys: Tuple of exact key names to redact (case-sensitive).
        marker: Replacement value for sensitive fields. Defaults to "[REDACTED]".

    Returns:
        New data structure with sensitive values replaced. Type matches input:
        - dict → dict (with redacted values)
        - list → list (with redacted elements)
        - tuple → tuple (with redacted elements)
        - primitives → unchanged

    Examples:
        Basic dictionary redaction:

        ```python
        data = {"user": "alice", "password": "secret123"}
        result = _redact_sensitive(data, ("password",))
        # result == {"user": "alice", "password": "[REDACTED]"}
        ```

        Nested structure with lists:

        ```python
        data = {
            "configs": [
                {"name": "prod", "api_key": "abc123"},
                {"name": "dev", "api_key": "xyz789"},
            ]
        }
        result = _redact_sensitive(data, ("api_key",))
        # result["configs"][0]["api_key"] == "[REDACTED]"
        ```

        Multiple sensitive keys:

        ```python
        data = {"password": "pass", "token": "tok", "name": "user"}
        result = _redact_sensitive(data, ("password", "token"))
        # result == {"password": "[REDACTED]", "token": "[REDACTED]", "name": "user"}
        ```

    Notes:
        Strict exact key matching is used (case-sensitive). For example,
        "password" will not match "Password" or "user_password".
        Original data structure is never modified.
    """
    if isinstance(data, dict):
        return {
            key: marker
            if key in sensitive_keys
            else _redact_sensitive(value, sensitive_keys, marker)
            for key, value in data.items()
        }
    elif isinstance(data, list):
        return [_redact_sensitive(item, sensitive_keys, marker) for item in data]
    elif isinstance(data, tuple):
        return tuple(_redact_sensitive(item, sensitive_keys, marker) for item in data)
    else:
        return data


def _truncate_strings(
    data: Any,
    max_length: int,
) -> Any:
    """Recursively truncate long strings in nested data structures.

    Traverses dictionaries and sequences to truncate strings exceeding the
    maximum length. Adds a marker indicating how many characters were removed.
    Returns a new data structure without modifying the input.

    Args:
        data: Data structure to truncate (dict, list, tuple, or primitive).
        max_length: Maximum string length before truncation. Must be positive.

    Returns:
        New data structure with strings truncated. Type matches input:
        - dict → dict (with truncated string values)
        - list → list (with truncated string elements)
        - tuple → tuple (with truncated string elements)
        - str → truncated string if len > max_length
        - other primitives → unchanged

    Examples:
        Basic string truncation:

        ```python
        data = "a" * 100
        result = _truncate_strings(data, max_length=50)
        # result == "a" * 50 + "...[truncated 50 chars]"
        ```

        Dictionary with mixed content:

        ```python
        data = {
            "short": "hello",
            "long": "x" * 1000,
            "number": 42,
        }
        result = _truncate_strings(data, max_length=100)
        # result["short"] == "hello"
        # result["long"] == "x" * 100 + "...[truncated 900 chars]"
        # result["number"] == 42
        ```

        Nested structures:

        ```python
        data = {
            "results": [
                {"content": "a" * 200},
                {"content": "b" * 50},
            ]
        }
        result = _truncate_strings(data, max_length=100)
        # result["results"][0]["content"] ends with "...[truncated 100 chars]"
        # result["results"][1]["content"] == "b" * 50
        ```

    Notes:
        String values are the only type truncated. Numbers, booleans, None,
        and other types pass through unchanged. Original data is never modified.
        Marker format is "...[truncated N chars]" where N is chars removed.
    """
    if isinstance(data, dict):
        return {
            key: _truncate_strings(value, max_length) for key, value in data.items()
        }
    elif isinstance(data, list):
        return [_truncate_strings(item, max_length) for item in data]
    elif isinstance(data, tuple):
        return tuple(_truncate_strings(item, max_length) for item in data)
    elif isinstance(data, str) and len(data) > max_length:
        truncated_count = len(data) - max_length
        return f"{data[:max_length]}...[truncated {truncated_count} chars]"
    else:
        return data


def _event_parts(event: Any) -> Any:
    """Return the content parts of a non-partial event.

    Args:
        event (Any): ADK Event object or test mock.

    Returns:
        The event's ``content.parts``, or an empty tuple when the event is
        partial or has no content or parts.

    Notes:
        Partial events are skipped because ADK's streaming aggregator repeats
        their calls and responses in the final non-partial event.
    """
    if getattr(event, "partial", None) is True:
        return ()
    return getattr(getattr(event, "content", None), "parts", None) or ()


def _seconds(value: Any) -> float | None:
    """Return a timestamp as a float when it is a real number.

    Args:
        value (Any): Candidate timestamp, such as ``Event.timestamp``.

    Returns:
        The value as a float for an ``int`` or ``float`` that is not a
        ``bool``; otherwise None (for example a test mock attribute).
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _call_id(item: Any) -> str | None:
    """Return the ID of a function call or response when it is usable.

    Args:
        item (Any): A ``FunctionCall`` or ``FunctionResponse``, or a mock.

    Returns:
        The ID when it is a non-empty string, otherwise None, so a missing
        ID never matches another missing ID and a mock never matches at all.
    """
    item_id = getattr(item, "id", None)
    return item_id if isinstance(item_id, str) and item_id else None


def _collect_responses(events: list[Any]) -> dict[str, Any]:
    """Map each function-call ID to its last non-partial response.

    Args:
        events (list[Any]): ADK Event objects from agent execution.

    Returns:
        Dict from call ID to the ``FunctionResponse.response`` value. When
        several responses share an ID, the last one in the stream wins, as a
        confirmation-gated call first receives an error response.
    """
    responses: dict[str, Any] = {}
    for event in events:
        for part in _event_parts(event):
            response = getattr(part, "function_response", None)
            response_id = _call_id(response)
            if response_id is not None:
                responses[response_id] = getattr(response, "response", None)
    return responses


def _extract_tool_calls(events: list[Any]) -> tuple[ToolCallRecord, ...]:
    """Extract tool call records from ADK Event stream.

    Reads the ``function_call`` of each part in ``Event.content.parts``, in
    event and part order, as ADK's own ``Event.get_function_calls`` does.
    Each call's result is the ``response`` of the ``FunctionResponse`` whose
    ``id`` equals the call's ID, wherever it sits in the stream.

    Args:
        events (list[Any]): ADK Event objects from agent execution.

    Returns:
        Tuple of ToolCallRecord instances in chronological order (by appearance
        in event stream). Each record carries the tool name, arguments, the
        matched response dict as ``result`` (None when no response matched)
        and ``timestamp``: seconds from the first event to the call's event.

    Examples:
        Basic tool call extraction:

        ```python
        events = [...]  # From ADK runner
        tool_calls = _extract_tool_calls(events)
        # tool_calls[0].name == "search"
        # tool_calls[0].arguments == {"query": "AI"}
        # tool_calls[0].result == {"hits": 3}
        ```

    Notes:
        Events with ``partial`` set to True are skipped for calls and
        responses alike. Responses match by ID only, never by name or order;
        a call without an ID keeps result None, the last response for an ID
        wins, and a response matching no call adds no record. ``events[0]``
        is the time reference even when it carries no call; when either
        timestamp is not a number, ``timestamp`` is 0.0. Events without
        content or parts, and parts without a function call, contribute
        nothing. A name that is not a non-empty string falls back to
        ``"unknown"``, and non-dict arguments become ``{}``.
    """
    responses = _collect_responses(events)
    origin = _seconds(getattr(events[0], "timestamp", None)) if events else None
    tool_calls: list[ToolCallRecord] = []

    for event in events:
        event_time = _seconds(getattr(event, "timestamp", None))
        timestamp = (
            event_time - origin
            if event_time is not None and origin is not None
            else 0.0
        )
        for part in _event_parts(event):
            call = getattr(part, "function_call", None)
            if call is None:
                continue
            name = getattr(call, "name", None)
            args = getattr(call, "args", None)
            call_id = _call_id(call)
            tool_calls.append(
                ToolCallRecord(
                    name=name if isinstance(name, str) and name else "unknown",
                    arguments=args if isinstance(args, dict) else {},
                    result=responses.get(call_id) if call_id is not None else None,
                    timestamp=timestamp,
                )
            )

    return tuple(tool_calls)


def _extract_state_deltas(events: list[Any]) -> tuple[dict[str, Any], ...]:
    """Extract state change records from ADK Event stream.

    Scans Event.actions.state_delta attributes to capture session state
    modifications during agent execution.

    Args:
        events (list[Any]): List of ADK Event objects from agent execution.

    Returns:
        Tuple of dictionaries containing state delta information. Each dict
        represents a state change captured from Event.actions.state_delta;
        a None, empty or non-dict delta is skipped.

    Examples:
        State delta extraction:

        ```python
        events = [...]  # From ADK runner with state changes
        state_deltas = _extract_state_deltas(events)
        # state_deltas[0] == {"search_count": 1}
        ```

    Notes:
        Skips events with None, empty or missing state_delta attributes. ADK's
        EventActions.state_delta defaults to an empty dict, so an empty delta
        means the event changed no state. State deltas capture changes to
        session or agent state during execution; ADK provides the delta (new
        values), not before/after.
    """
    state_deltas: list[dict[str, Any]] = []

    for event in events:
        if hasattr(event, "actions") and hasattr(event.actions, "state_delta"):
            state_delta = event.actions.state_delta
            # Every ADK event carries {} when nothing changed; record only changes.
            if isinstance(state_delta, dict) and state_delta:
                state_deltas.append(state_delta)

    return tuple(state_deltas)


def _extract_token_usage(events: list[Any]) -> TokenUsage | None:
    """Extract token usage metadata from ADK Event stream.

    Searches for usage_metadata on response events to aggregate token
    consumption from LLM calls during agent execution.

    Args:
        events: List of ADK Event objects from agent execution.

    Returns:
        TokenUsage instance if usage metadata found, None otherwise.
        Returns the last found usage data (most complete metrics).

    Examples:
        Token usage extraction:

        ```python
        events = [...]  # From ADK runner
        token_usage = _extract_token_usage(events)
        if token_usage:
            print(f"Total tokens: {token_usage.total_tokens}")
        ```

    Notes:
        Searches for usage_metadata attributes on events. Maps ADK fields:
        - prompt_token_count → input_tokens
        - candidates_token_count → output_tokens
        - total_token_count → total_tokens
        Returns last usage data found (accumulates across multiple calls).
    """
    usage_data = None

    for event in events:
        if hasattr(event, "usage_metadata") and event.usage_metadata is not None:
            metadata = event.usage_metadata
            # Map ADK usage_metadata fields to our TokenUsage model
            usage_data = TokenUsage(
                input_tokens=getattr(metadata, "prompt_token_count", 0),
                output_tokens=getattr(metadata, "candidates_token_count", 0),
                total_tokens=getattr(metadata, "total_token_count", 0),
            )

    return usage_data


def extract_reasoning_from_events(events: list[Any] | None) -> str | None:
    """Extract reflection reasoning from ADK event stream.

    Extracts thought-tagged parts (``part.thought=True``) from final
    response events, preferring ``actions.response_content`` over
    ``content.parts`` to avoid duplication (mirrors
    ``extract_final_output`` precedence). Returns None if no events,
    no final responses, or no thought-tagged text found. Models without
    thinking support produce None — this is intentional to avoid
    returning the proposed text as misleading "reasoning".

    Args:
        events: List of ADK Event objects from agent execution, or None.

    Returns:
        Extracted reasoning text, or None if no reasoning could be found.
    """
    if not events:
        return None

    # Collect thought-tagged parts from final response events
    thought_parts: list[str] = []

    for event in events:
        if not hasattr(event, "is_final_response") or not event.is_final_response():
            continue

        # Prefer actions.response_content over content.parts to avoid
        # duplication — mirrors extract_final_output precedence.
        parts_sources: list[Any] = []
        actions = getattr(event, "actions", None)
        response_content = (
            getattr(actions, "response_content", None) if actions else None
        )
        if response_content:
            parts_sources = list(response_content)
        else:
            content = getattr(event, "content", None)
            parts = getattr(content, "parts", None) if content else None
            if parts:
                parts_sources = list(parts)

        for part in parts_sources:
            text = getattr(part, "text", None)
            if text and getattr(part, "thought", False):
                thought_parts.append(text)

    if thought_parts:
        return "\n".join(thought_parts)

    return None


def extract_final_output(
    events: list[Any],
    *,
    prefer_concatenated: bool = False,
) -> str:
    """Extract final output text from ADK event stream.

    Extracts the final response text from ADK events, handling both
    `event.actions.response_content` (preferred) and `event.content.parts`
    (fallback) response sources. Filters out reasoning/thought content
    marked with `part.thought=True`.

    Args:
        events: List of ADK Event objects from agent execution.
        prefer_concatenated: If True, concatenate all non-thought text parts
            from all final response events. If False (default), return only
            the last non-thought text part from the last final response event.

    Returns:
        Extracted output text as a string. Returns empty string if no valid
        output can be extracted (empty events, no final responses, all thought
        parts, or missing attributes).

    Examples:
        Basic extraction (default mode - returns LAST final response):

        ```python
        events = await runner.run_async(...)
        output = extract_final_output(events)
        ```

        Streaming/concatenation mode for CriticScorer:

        ```python
        events = await runner.run_async(...)
        output = extract_final_output(events, prefer_concatenated=True)
        ```

    Notes:
        Scans events for is_final_response()=True, filters thought parts,
        skips empty/None text, and handles missing attributes gracefully.
        Response source priority: response_content > content.parts. Default
        mode returns LAST final response (for multi-agent pipelines).
    """
    if not events:
        return ""

    collected_parts: list[str] = []
    last_output: str = ""

    for event in events:
        # Skip non-final events
        if not hasattr(event, "is_final_response") or not event.is_final_response():
            continue

        # Try to extract text from this event
        event_text = _extract_text_from_event(event)

        if event_text:
            if prefer_concatenated:
                collected_parts.append(event_text)
            else:
                # Default mode: keep updating to get LAST final response
                last_output = event_text

    # For concatenated mode, join all collected parts
    if prefer_concatenated:
        return "".join(collected_parts)

    return last_output


def _extract_text_from_event(event: Any) -> str:
    """Extract text from a single ADK event.

    Tries response_content first (preferred), then falls back to content.parts.
    Filters out thought/reasoning parts.

    Args:
        event: Single ADK Event object.

    Returns:
        Extracted text from the event, or empty string if none found.
    """
    # Try event.actions.response_content first (preferred for final responses)
    text = _extract_from_response_content(event)
    if text:
        return text

    # Fallback to event.content.parts
    return _extract_from_content_parts(event)


def _extract_from_response_content(event: Any) -> str:
    """Extract text from event.actions.response_content.

    Args:
        event: ADK Event object.

    Returns:
        First non-thought text from response_content, or empty string.
    """
    actions = getattr(event, "actions", None)
    if not actions:
        return ""

    response_content = getattr(actions, "response_content", None)
    if not response_content:
        return ""

    return _extract_text_from_parts(response_content)


def _extract_from_content_parts(event: Any) -> str:
    """Extract text from event.content.parts.

    Args:
        event: ADK Event object.

    Returns:
        First non-thought text from content.parts, or empty string.
    """
    content = getattr(event, "content", None)
    if not content:
        return ""

    parts = getattr(content, "parts", None)
    if not parts:
        return ""

    return _extract_text_from_parts(parts)


def _extract_text_from_parts(parts: Any) -> str:
    """Extract first non-thought text from a list of parts.

    Filters out parts where thought=True and parts with empty/None text.

    Args:
        parts: List of Part objects (from response_content or content.parts).

    Returns:
        First valid non-thought text, or empty string if none found.
    """
    if not parts:
        return ""

    for part in parts:
        # Skip thought/reasoning parts (the bug fix!)
        if getattr(part, "thought", False):
            continue

        # Get text, skip if empty or None
        text = getattr(part, "text", None)
        if text:
            return text

    return ""


def extract_trajectory(
    events: list[Any],
    final_output: str = "",
    error: str | None = None,
    config: TrajectoryConfig | None = None,
) -> ADKTrajectory:
    """Extract trajectory from ADK execution events with optional processing.

    Extracts tool calls, state deltas, and token usage from ADK event stream,
    applying redaction and truncation based on configuration.

    Args:
        events (list[Any]): List of ADK Event objects from agent execution.
        final_output (str): Final text response from the agent. Defaults to empty string.
        error (str | None): Error message if execution failed. Defaults to None.
        config (TrajectoryConfig | None): Extraction configuration. If None, uses
            TrajectoryConfig defaults.

    Returns:
        ADKTrajectory with extracted and processed data according to config.

    Examples:
        Basic extraction with defaults:

        ```python
        from google.adk.events import Event

        events = [...]  # From ADK runner
        trajectory = extract_trajectory(events, final_output="Response")
        ```

        Custom configuration:

        ```python
        config = TrajectoryConfig(
            include_tool_calls=True,
            include_state_deltas=False,
            redact_sensitive=True,
            max_string_length=5000,
        )
        trajectory = extract_trajectory(events, config=config)
        ```

        With error:

        ```python
        trajectory = extract_trajectory(
            events=[],
            final_output="",
            error="Agent timeout after 30s",
        )
        ```

    Notes:
        Extraction follows this order:
        1. Extract raw data from events (tool calls, state, tokens)
        2. Apply redaction if config.redact_sensitive is True
        3. Apply truncation if config.max_string_length is not None
        4. Build immutable ADKTrajectory

        Empty events list is valid and returns empty trajectory.

        Known limits:

        - Tool-call timestamps count from the first event in ``events``. A
          call carried by that first event reads 0.0, a call on an event
          timed earlier than the first event reads negative, and a caller
          that passes one agent's events gets times from that agent's first
          event.
        - A result is matched to its call by ADK's call ID. When two calls
          share an ID, both carry the last response with that ID.
        - ADK removes ``temp:`` keys from a state delta before it yields the
          event, so they never appear in ``state_deltas``.
        - Tool calls made inside an ``AgentTool`` and code-execution parts
          are not recorded.
    """
    if config is None:
        config = TrajectoryConfig()

    logger.debug(
        "trajectory.extraction.start",
        event_count=len(events),
        config_include_tool_calls=config.include_tool_calls,
        config_include_state_deltas=config.include_state_deltas,
        config_include_token_usage=config.include_token_usage,
        config_redact_sensitive=config.redact_sensitive,
        config_max_string_length=config.max_string_length,
    )

    # Step 1: Extract raw data from events
    tool_calls_list: list[ToolCallRecord] = []
    if config.include_tool_calls:
        tool_calls_list = list(_extract_tool_calls(events))

    state_deltas_list: list[dict[str, Any]] = []
    if config.include_state_deltas:
        state_deltas_list = list(_extract_state_deltas(events))

    token_usage = None
    if config.include_token_usage:
        token_usage = _extract_token_usage(events)

    # Step 2: Apply redaction if configured
    if config.redact_sensitive and config.sensitive_keys:
        # Redact tool call arguments and results
        tool_calls_list = [
            ToolCallRecord(
                name=tc.name,
                arguments=_redact_sensitive(tc.arguments, config.sensitive_keys),
                result=_redact_sensitive(tc.result, config.sensitive_keys),
                timestamp=tc.timestamp,
            )
            for tc in tool_calls_list
        ]

        # Redact state deltas
        state_deltas_list = [
            _redact_sensitive(delta, config.sensitive_keys)
            for delta in state_deltas_list
        ]

    # Step 3: Apply truncation if configured
    if config.max_string_length is not None:
        # Truncate tool call arguments and results
        tool_calls_list = [
            ToolCallRecord(
                name=tc.name,
                arguments=_truncate_strings(tc.arguments, config.max_string_length),
                result=_truncate_strings(tc.result, config.max_string_length),
                timestamp=tc.timestamp,
            )
            for tc in tool_calls_list
        ]

        # Truncate state deltas
        state_deltas_list = [
            _truncate_strings(delta, config.max_string_length)
            for delta in state_deltas_list
        ]

    # Step 4: Build immutable trajectory
    logger.debug(
        "trajectory.extraction.complete",
        tool_calls_count=len(tool_calls_list),
        state_deltas_count=len(state_deltas_list),
        has_token_usage=token_usage is not None,
        has_error=error is not None,
    )

    return ADKTrajectory(
        tool_calls=tuple(tool_calls_list),
        state_deltas=tuple(state_deltas_list),
        token_usage=token_usage,
        final_output=final_output,
        error=error,
    )


def extract_output_from_state(
    session_state: dict[str, Any],
    output_key: str | None,
) -> str | None:
    """Extract output from session state using output_key.

    A shared utility for extracting agent output from ADK session state using
    the output_key mechanism. Complements extract_final_output() for use when
    agents have output_key configured.

    Args:
        session_state: ADK session state dictionary.
        output_key: Key where agent stored its output, or None.

    Returns:
        Output string if found in state, None otherwise. A string value is
        returned unchanged. Structured values are returned as JSON text: a
        pydantic ``BaseModel`` via ``model_dump_json()``, and a ``dict`` or
        ``list`` via ``pydantic_core.to_jsonable_python`` then
        ``json.dumps``. Values nested inside a dict or list become JSON
        values too: a pydantic model becomes an object, a ``date`` or
        ``datetime`` an ISO string, an ``Enum`` its value, a ``set`` a list,
        and a ``UUID`` or ``Decimal`` a string. A nested object with no JSON
        form renders as ``str(obj)`` instead of raising. Any other value is
        returned as ``str(value)``.
        Caller should implement fallback logic when None is returned.

    Examples:
        Basic extraction:

        ```python
        state = {"proposed_component_text": "Be helpful and concise"}
        result = extract_output_from_state(state, "proposed_component_text")
        # result == "Be helpful and concise"
        ```

        Structured output from an agent with ``output_schema`` is JSON:

        ```python
        state = {"decision": {"label": "x", "probability": 0.62}}
        result = extract_output_from_state(state, "decision")
        # result == '{"label": "x", "probability": 0.62}'
        ```

        Missing key returns None:

        ```python
        state = {"other_key": "value"}
        result = extract_output_from_state(state, "proposed_component_text")
        # result is None
        ```

        None output_key returns None:

        ```python
        state = {"proposed_component_text": "text"}
        result = extract_output_from_state(state, None)
        # result is None
        ```

    Notes:
        State-based extraction complements event-based extraction for ADK's
        output_key mechanism. Callers should implement fallback logic
        (e.g., extract_final_output) when this function returns None.
    """
    if not output_key:
        return None
    if output_key in session_state:
        value = session_state[output_key]
        if value is not None:
            return _state_value_to_text(value)
    return None


def _state_value_to_text(value: Any) -> str:
    """Render a session state value as text, using JSON for structured data.

    Args:
        value: A non-None value read from session state.

    Returns:
        The string unchanged, JSON text for a pydantic model, dict or list,
        and ``str(value)`` for anything else. A dict or list is converted
        with ``to_jsonable_python(value, fallback=str)``, so nested pydantic
        models, dates, enums, sets, UUIDs and Decimals become JSON values and
        a leaf with no JSON form becomes ``str(leaf)``.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, BaseModel):
        return value.model_dump_json()
    if isinstance(value, dict | list):
        return json.dumps(to_jsonable_python(value, fallback=str))
    return str(value)


def partition_events_by_agent(events: list[Any]) -> dict[str, list[Any]]:
    """Partition ADK events by their originating agent.

    Separates a mixed event stream (e.g., from SequentialAgent) into
    per-agent event lists based on the `event.author` field. Each agent's
    events can then be processed independently for trajectory extraction.

    Args:
        events: List of ADK Event objects from multi-agent execution.
            Each event should have an `author` attribute identifying
            the agent that generated it.

    Returns:
        Dictionary mapping agent names to their respective event lists.
        Events with author='user' or missing author are excluded.
        Empty dict returned if no agent events found.

    Examples:
        Basic partitioning from SequentialAgent:

        ```python
        events = await runner.run_async(sequential_agent, ...)
        partitions = partition_events_by_agent(events)
        # partitions == {
        #     "generator": [Event(...), Event(...)],
        #     "critic": [Event(...), Event(...)],
        # }
        ```

        Building per-agent trajectories:

        ```python
        partitions = partition_events_by_agent(events)
        trajectories = {}
        for agent_name, agent_events in partitions.items():
            trajectories[agent_name] = extract_trajectory(agent_events)
        ```

    Notes:
        Sorts events into agent-specific lists by examining `event.author`.
        User events are excluded since they represent input, not agent output.
    """
    partitions: dict[str, list[Any]] = {}

    for event in events:
        author = getattr(event, "author", None)
        # Skip user events and events without author
        if not author or author == "user":
            continue

        if author not in partitions:
            partitions[author] = []
        partitions[author].append(event)

    return partitions


__all__ = [
    "extract_final_output",
    "extract_output_from_state",
    "extract_reasoning_from_events",
    "extract_trajectory",
    "partition_events_by_agent",
]

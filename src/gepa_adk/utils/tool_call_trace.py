"""Tool call entries for the reflection trace.

``TrajectoryConfig.reflection_trace`` decides what the reflection model sees
of a trial's tool calls. ``"summary"`` gives the number of calls.
``"calls"`` gives one ``{name, arguments, result}`` entry per call, in call
order, with ``arguments`` and ``result`` as JSON text with sorted keys.

Attributes:
    TOOL_CALL_TEXT_LIMIT (int): Longest ``arguments`` or ``result`` string
        kept whole in a ``"calls"`` entry.
    truncate_with_marker (function): Cut a string and append the
        ``…[truncated, N chars omitted]`` marker the proposer also uses.
    build_tool_call_trace (function): Build the ``tool_calls`` part of a
        trial trace.

Examples:
    ```python
    from gepa_adk.domain.types import TrajectoryConfig
    from gepa_adk.utils.tool_call_trace import build_tool_call_trace

    config = TrajectoryConfig(reflection_trace="calls")
    trace = build_tool_call_trace(trajectory.tool_calls, config)
    # {"tool_calls": [{"name": "search", "arguments": "{...}", "result": ...}]}
    ```

See Also:
    - [`gepa_adk.domain.types.TrajectoryConfig`]
      [gepa_adk.domain.types.TrajectoryConfig]: The ``reflection_trace`` switch.
    - [`gepa_adk.utils.events`][gepa_adk.utils.events]: Extraction of the
      tool call records.

Notes:
    Calls mode redacts ``sensitive_keys`` whatever ``redact_sensitive``
    says, because the entries go to the reflection model.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from gepa_adk.domain.trajectory import ToolCallRecord
from gepa_adk.domain.types import TrajectoryConfig
from gepa_adk.utils.events import _redact_sensitive

__all__ = ["TOOL_CALL_TEXT_LIMIT", "build_tool_call_trace", "truncate_with_marker"]

TOOL_CALL_TEXT_LIMIT = 2000


def truncate_with_marker(text: str, max_chars: int) -> str:
    """Cut ``text`` to ``max_chars`` and mark how much was dropped.

    Args:
        text: The string to cut.
        max_chars: Longest length kept whole.

    Returns:
        ``text`` unchanged when it fits, otherwise its first ``max_chars``
        characters followed by ``…[truncated, N chars omitted]``, where N is
        the number of characters dropped.

    Examples:
        ```python
        truncate_with_marker("abcdef", 4)  # "abcd…[truncated, 2 chars omitted]"
        ```
    """
    if len(text) <= max_chars:
        return text
    omitted = len(text) - max_chars
    return text[:max_chars] + f"…[truncated, {omitted} chars omitted]"


def _value_extends(old: Any, new: Any) -> bool:
    """Return whether ``new`` equals ``old`` or grows it by prefix.

    Args:
        old: Argument value of the earlier call.
        new: Argument value of the later call.

    Returns:
        True when the values are equal, or both are lists or both are
        strings and ``new`` starts with ``old``.
    """
    if new == old:
        return True
    same_sequence_type = (isinstance(old, list) and isinstance(new, list)) or (
        isinstance(old, str) and isinstance(new, str)
    )
    return same_sequence_type and new[: len(old)] == old


def _extends(prev: ToolCallRecord, call: ToolCallRecord) -> bool:
    """Return whether ``call`` extends the call directly before it.

    Args:
        prev: The previous call.
        call: The current call.

    Returns:
        True when both share a name and argument keys, every value of
        ``call`` equals or extends the one in ``prev``, and the arguments
        are not identical.
    """
    if call.name != prev.name or call.arguments == prev.arguments:
        return False
    if call.arguments.keys() != prev.arguments.keys():
        return False
    return all(_value_extends(prev.arguments[k], v) for k, v in call.arguments.items())


def _collapse(tool_calls: Sequence[ToolCallRecord]) -> list[ToolCallRecord]:
    """Keep only the last call of each run of extending calls.

    Args:
        tool_calls: Calls in call order.

    Returns:
        The calls with every call that the next call extends removed.
    """
    kept: list[ToolCallRecord] = []
    for call in tool_calls:
        if kept and _extends(kept[-1], call):
            kept[-1] = call
        else:
            kept.append(call)
    return kept


def _serialise(value: Any, sensitive_keys: tuple[str, ...]) -> str:
    """Redact, serialise and cap one arguments or result value.

    Args:
        value: The arguments dict or result to serialise.
        sensitive_keys: Keys whose values are replaced with ``[REDACTED]``.

    Returns:
        JSON text with sorted keys, cut to ``TOOL_CALL_TEXT_LIMIT``.
    """
    redacted = _redact_sensitive(value, sensitive_keys)
    text = json.dumps(redacted, sort_keys=True, default=str)
    return truncate_with_marker(text, TOOL_CALL_TEXT_LIMIT)


def build_tool_call_trace(
    tool_calls: Sequence[ToolCallRecord], config: TrajectoryConfig
) -> dict[str, Any]:
    """Build the ``tool_calls`` part of a trial trace.

    Args:
        tool_calls: The trial's tool calls in call order.
        config: Supplies ``reflection_trace`` and ``sensitive_keys``.

    Returns:
        An empty dict when there are no calls. With ``"summary"``,
        ``{"tool_calls": <count>}``. With ``"calls"``, ``{"tool_calls":
        [...]}`` holding one ``{name, arguments, result}`` entry per call
        left after collapsing runs of extending calls; ``result`` is None
        when no response was captured.

    Examples:
        ```python
        build_tool_call_trace((), TrajectoryConfig())  # {}
        ```
    """
    if not tool_calls:
        return {}
    if config.reflection_trace != "calls":
        return {"tool_calls": len(tool_calls)}
    keys = config.sensitive_keys
    return {
        "tool_calls": [
            {
                "name": call.name,
                "arguments": _serialise(call.arguments, keys),
                "result": None
                if call.result is None
                else _serialise(call.result, keys),
            }
            for call in _collapse(tool_calls)
        ]
    }

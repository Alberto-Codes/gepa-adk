"""Unit tests for trajectory extraction utilities.

Tests verify redaction, truncation, and extraction logic for trajectory data.
Uses pytest conventions with three-layer testing approach.
"""

import json
import tomllib
from pathlib import Path

import pytest
from google.adk.events import Event, EventActions
from google.genai import types
from packaging.requirements import Requirement
from packaging.version import Version

from gepa_adk.domain.trajectory import ADKTrajectory
from gepa_adk.domain.types import DEFAULT_SENSITIVE_KEYS, TrajectoryConfig
from gepa_adk.utils.events import (
    _redact_sensitive,
    _truncate_strings,
    extract_output_from_state,
    extract_trajectory,
    partition_events_by_agent,
)

pytestmark = pytest.mark.unit


class TestRedactSensitive:
    """Tests for _redact_sensitive function."""

    def test_redact_single_key_in_flat_dict(self) -> None:
        """Redact single sensitive key in flat dictionary."""
        data = {"user": "alice", "password": "secret123"}
        result = _redact_sensitive(data, ("password",))

        assert result["user"] == "alice"
        assert result["password"] == "[REDACTED]"

    def test_redact_multiple_keys(self) -> None:
        """Redact multiple sensitive keys in same dictionary."""
        data = {
            "user": "alice",
            "password": "pass",
            "api_key": "key123",
            "name": "test",
        }
        result = _redact_sensitive(data, ("password", "api_key"))

        assert result["user"] == "alice"
        assert result["name"] == "test"
        assert result["password"] == "[REDACTED]"
        assert result["api_key"] == "[REDACTED]"

    def test_redact_nested_dict(self) -> None:
        """Redact sensitive keys in nested dictionaries."""
        data = {
            "config": {
                "db": {"host": "localhost", "password": "dbpass"},
                "api": {"url": "https://api.example.com", "token": "abc123"},
            }
        }
        result = _redact_sensitive(data, ("password", "token"))

        assert result["config"]["db"]["host"] == "localhost"
        assert result["config"]["db"]["password"] == "[REDACTED]"
        assert result["config"]["api"]["url"] == "https://api.example.com"
        assert result["config"]["api"]["token"] == "[REDACTED]"

    def test_redact_in_list(self) -> None:
        """Redact sensitive keys in list of dictionaries."""
        data = [
            {"name": "user1", "password": "pass1"},
            {"name": "user2", "password": "pass2"},
        ]
        result = _redact_sensitive(data, ("password",))

        assert result[0]["name"] == "user1"
        assert result[0]["password"] == "[REDACTED]"
        assert result[1]["name"] == "user2"
        assert result[1]["password"] == "[REDACTED]"

    def test_redact_in_tuple(self) -> None:
        """Redact sensitive keys in tuple of dictionaries."""
        data = (
            {"name": "config1", "api_key": "key1"},
            {"name": "config2", "api_key": "key2"},
        )
        result = _redact_sensitive(data, ("api_key",))

        assert isinstance(result, tuple)
        assert result[0]["name"] == "config1"
        assert result[0]["api_key"] == "[REDACTED]"
        assert result[1]["name"] == "config2"
        assert result[1]["api_key"] == "[REDACTED]"

    def test_redact_deeply_nested(self) -> None:
        """Redact sensitive keys in deeply nested structures."""
        data = {
            "level1": {
                "level2": {
                    "level3": [
                        {"password": "deep_secret", "public": "visible"},
                    ],
                },
            },
        }
        result = _redact_sensitive(data, ("password",))

        assert result["level1"]["level2"]["level3"][0]["public"] == "visible"
        assert result["level1"]["level2"]["level3"][0]["password"] == "[REDACTED]"

    def test_redact_no_sensitive_keys_found(self) -> None:
        """Return unchanged data when no sensitive keys match."""
        data = {"user": "alice", "email": "alice@example.com"}
        result = _redact_sensitive(data, ("password", "api_key"))

        assert result == data

    def test_redact_empty_dict(self) -> None:
        """Handle empty dictionary."""
        data = {}
        result = _redact_sensitive(data, ("password",))

        assert result == {}

    def test_redact_primitives_unchanged(self) -> None:
        """Primitive types pass through unchanged."""
        assert _redact_sensitive("text", ("password",)) == "text"
        assert _redact_sensitive(42, ("password",)) == 42
        assert _redact_sensitive(True, ("password",)) is True
        assert _redact_sensitive(None, ("password",)) is None

    def test_redact_custom_marker(self) -> None:
        """Use custom redaction marker."""
        data = {"password": "secret"}
        result = _redact_sensitive(data, ("password",), marker="***")

        assert result["password"] == "***"

    def test_redact_case_sensitive(self) -> None:
        """Redaction is case-sensitive (exact match only)."""
        data = {"password": "secret", "Password": "secret2", "PASSWORD": "secret3"}
        result = _redact_sensitive(data, ("password",))

        assert result["password"] == "[REDACTED]"
        assert result["Password"] == "secret2"
        assert result["PASSWORD"] == "secret3"

    def test_redact_does_not_mutate_input(self) -> None:
        """Original data structure is not modified."""
        data = {"password": "secret", "user": "alice"}
        original = data.copy()
        _redact_sensitive(data, ("password",))

        assert data == original

    @pytest.mark.parametrize(
        "key",
        ["secret", "credential", "authorization", "bearer"],
        ids=lambda k: f"new-key-{k}",
    )
    def test_redact_new_default_keys(self, key: str) -> None:
        """Each new default sensitive key is redacted in nested dicts."""
        data = {"outer": {key: "sensitive_value", "safe": "visible"}}
        result = _redact_sensitive(data, DEFAULT_SENSITIVE_KEYS)

        assert result["outer"][key] == "[REDACTED]"
        assert result["outer"]["safe"] == "visible"


class TestTruncateStrings:
    """Tests for _truncate_strings function."""

    def test_truncate_long_string(self) -> None:
        """Truncate string exceeding max length."""
        data = "a" * 100
        result = _truncate_strings(data, max_length=50)

        assert result == "a" * 50 + "...[truncated 50 chars]"

    def test_truncate_short_string_unchanged(self) -> None:
        """String within limit passes through unchanged."""
        data = "short"
        result = _truncate_strings(data, max_length=50)

        assert result == "short"

    def test_truncate_exact_length_unchanged(self) -> None:
        """String at exact limit passes through unchanged."""
        data = "a" * 50
        result = _truncate_strings(data, max_length=50)

        assert result == "a" * 50

    def test_truncate_strings_in_dict(self) -> None:
        """Truncate strings in dictionary values."""
        data = {
            "short": "hello",
            "long": "x" * 200,
            "number": 42,
        }
        result = _truncate_strings(data, max_length=100)

        assert result["short"] == "hello"
        assert result["long"] == "x" * 100 + "...[truncated 100 chars]"
        assert result["number"] == 42

    def test_truncate_strings_in_list(self) -> None:
        """Truncate strings in list elements."""
        data = ["short", "b" * 200, "c" * 50]
        result = _truncate_strings(data, max_length=100)

        assert result[0] == "short"
        assert result[1] == "b" * 100 + "...[truncated 100 chars]"
        assert result[2] == "c" * 50

    def test_truncate_strings_in_tuple(self) -> None:
        """Truncate strings in tuple elements."""
        data = ("short", "d" * 300)
        result = _truncate_strings(data, max_length=100)

        assert isinstance(result, tuple)
        assert result[0] == "short"
        assert result[1] == "d" * 100 + "...[truncated 200 chars]"

    def test_truncate_nested_structures(self) -> None:
        """Truncate strings in deeply nested structures."""
        data = {
            "level1": {
                "level2": [
                    {"content": "e" * 500},
                ],
            },
        }
        result = _truncate_strings(data, max_length=100)

        expected = "e" * 100 + "...[truncated 400 chars]"
        assert result["level1"]["level2"][0]["content"] == expected

    def test_truncate_non_string_types_unchanged(self) -> None:
        """Non-string types pass through unchanged."""
        data = {
            "number": 42,
            "boolean": True,
            "none": None,
            "list": [1, 2, 3],
        }
        result = _truncate_strings(data, max_length=10)

        assert result == data

    def test_truncate_empty_string(self) -> None:
        """Empty string passes through unchanged."""
        result = _truncate_strings("", max_length=50)
        assert result == ""

    def test_truncate_marker_format(self) -> None:
        """Truncation marker includes correct character count."""
        data = "a" * 1000
        result = _truncate_strings(data, max_length=100)

        assert result.endswith("...[truncated 900 chars]")

    def test_truncate_does_not_mutate_input(self) -> None:
        """Original data structure is not modified."""
        data = {"text": "x" * 200}
        original = data.copy()
        _truncate_strings(data, max_length=50)

        assert data == original


class TestExtractTrajectory:
    """Tests for extract_trajectory function."""

    def test_extract_empty_events(self) -> None:
        """Extract trajectory from empty events list."""
        trajectory = extract_trajectory(events=[], final_output="Empty run")

        assert isinstance(trajectory, ADKTrajectory)
        assert trajectory.tool_calls == ()
        assert trajectory.state_deltas == ()
        assert trajectory.token_usage is None
        assert trajectory.final_output == "Empty run"
        assert trajectory.error is None

    def test_extract_with_default_config(self) -> None:
        """Extract trajectory with default configuration."""
        trajectory = extract_trajectory(events=[], final_output="Test output")

        assert isinstance(trajectory, ADKTrajectory)
        assert trajectory.final_output == "Test output"

    def test_extract_with_custom_config(self) -> None:
        """Extract trajectory with custom configuration."""
        config = TrajectoryConfig(include_tool_calls=False)
        trajectory = extract_trajectory(events=[], config=config)

        assert isinstance(trajectory, ADKTrajectory)

    def test_extract_with_error(self) -> None:
        """Extract trajectory with error message."""
        trajectory = extract_trajectory(
            events=[],
            final_output="",
            error="Agent timeout after 30s",
        )

        assert trajectory.error == "Agent timeout after 30s"
        assert trajectory.final_output == ""

    def test_extract_returns_immutable_trajectory(self) -> None:
        """Extracted trajectory is immutable (frozen dataclass)."""
        trajectory = extract_trajectory(events=[], final_output="Test")

        with pytest.raises(AttributeError, match="cannot assign to field"):
            trajectory.final_output = "Modified"  # type: ignore[misc]


def _call_event(
    *calls: tuple[str | None, dict | None],
    partial: bool | None = None,
    text: str | None = None,
) -> Event:
    """Build a real ADK Event whose content parts carry function calls.

    Args:
        *calls: ``(name, args)`` pairs, one function-call part each, in order.
        partial: Value for ``Event.partial``; ADK marks streamed chunks True.
        text: Optional text part placed before the function-call parts.

    Returns:
        A ``google.adk.events.Event`` with model-role content.
    """
    parts: list[types.Part] = []
    if text is not None:
        parts.append(types.Part(text=text))
    parts.extend(
        types.Part(function_call=types.FunctionCall(id=f"t{i}", name=name, args=args))
        for i, (name, args) in enumerate(calls)
    )
    return Event(
        author="agent",
        invocation_id="inv1",
        partial=partial,
        content=types.Content(role="model", parts=parts),
    )


class TestExtractToolCallsFromContentParts:
    """Tool calls come from function-call parts of real ADK Events."""

    def test_one_call_event_yields_one_record(self) -> None:
        """A single function-call part yields exactly one record."""
        trajectory = extract_trajectory([_call_event(("lookup", {"city": "Phoenix"}))])

        assert len(trajectory.tool_calls) == 1
        record = trajectory.tool_calls[0]
        assert record.name == "lookup"
        assert record.arguments == {"city": "Phoenix"}
        assert record.result is None
        assert record.timestamp == 0.0

    def test_calls_across_events_keep_event_and_part_order(self) -> None:
        """Two calls in one event plus one later give three, in order."""
        events = [
            _call_event(("search", {"q": "a"}), ("fetch", {"url": "b"})),
            _call_event(("summarize", {"n": 3})),
        ]

        trajectory = extract_trajectory(events)

        assert len(trajectory.tool_calls) == 3
        assert [c.name for c in trajectory.tool_calls] == [
            "search",
            "fetch",
            "summarize",
        ]
        assert [c.arguments for c in trajectory.tool_calls] == [
            {"q": "a"},
            {"url": "b"},
            {"n": 3},
        ]

    def test_partial_event_is_skipped_in_favour_of_final(self) -> None:
        """A streamed partial call repeated in the final event counts once."""
        events = [
            _call_event(("lookup", {"city": "Phoenix"}), partial=True),
            _call_event(("lookup", {"city": "Phoenix"}), partial=False),
        ]

        trajectory = extract_trajectory(events)

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].name == "lookup"
        assert trajectory.tool_calls[0].arguments == {"city": "Phoenix"}

    def test_text_only_event_yields_no_calls(self) -> None:
        """An event with only a text part yields zero records."""
        event = Event(
            author="agent",
            invocation_id="inv1",
            content=types.Content(role="model", parts=[types.Part(text="hello")]),
        )

        trajectory = extract_trajectory([event])

        assert len(trajectory.tool_calls) == 0

    def test_include_tool_calls_false_yields_no_calls(self) -> None:
        """Disabling tool-call capture ignores call parts."""
        config = TrajectoryConfig(include_tool_calls=False)

        trajectory = extract_trajectory(
            [_call_event(("lookup", {"city": "Phoenix"}))], config=config
        )

        assert len(trajectory.tool_calls) == 0

    def test_sensitive_argument_is_redacted(self) -> None:
        """A sensitive argument is redacted while others are kept."""
        config = TrajectoryConfig(redact_sensitive=True, sensitive_keys=("api_key",))

        trajectory = extract_trajectory(
            [_call_event(("auth", {"api_key": "sk-123", "user": "alice"}))],
            config=config,
        )

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].name == "auth"
        assert trajectory.tool_calls[0].arguments == {
            "api_key": "[REDACTED]",
            "user": "alice",
        }

    def test_mixed_text_and_call_event_yields_one_call(self) -> None:
        """A text part beside a function-call part yields only the call."""
        trajectory = extract_trajectory(
            [_call_event(("lookup", {"city": "Phoenix"}), text="Checking.")]
        )

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].name == "lookup"
        assert trajectory.tool_calls[0].arguments == {"city": "Phoenix"}


def _id_call_event(
    *calls: tuple[str | None, str, dict],
    timestamp: float = 1000.0,
) -> Event:
    """Build a real ADK Event carrying function calls with explicit IDs.

    Args:
        *calls: ``(id, name, args)`` triples, one function-call part each.
        timestamp: Absolute ``Event.timestamp`` in epoch seconds.

    Returns:
        A ``google.adk.events.Event`` with model-role content.
    """
    return Event(
        author="agent",
        invocation_id="inv1",
        timestamp=timestamp,
        content=types.Content(
            role="model",
            parts=[
                types.Part(
                    function_call=types.FunctionCall(id=call_id, name=name, args=args)
                )
                for call_id, name, args in calls
            ],
        ),
    )


def _response_event(
    *responses: tuple[str | None, str, dict],
    partial: bool | None = None,
    timestamp: float = 1001.0,
) -> Event:
    """Build a real ADK Event carrying function responses.

    Args:
        *responses: ``(id, name, response)`` triples, one part each, in order.
        partial: Value for ``Event.partial``.
        timestamp: Absolute ``Event.timestamp`` in epoch seconds.

    Returns:
        A ``google.adk.events.Event`` with user-role content, as ADK emits.
    """
    return Event(
        author="agent",
        invocation_id="inv1",
        partial=partial,
        timestamp=timestamp,
        content=types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(
                        id=call_id, name=name, response=response
                    )
                )
                for call_id, name, response in responses
            ],
        ),
    )


class TestExtractToolCallResultsAndTimestamps:
    """Results come from ID-matched responses; timestamps from event times."""

    def test_call_with_later_response_gets_its_result(self) -> None:
        """A response with the call's ID fills that call's result."""
        events = [
            _id_call_event(("c1", "weather", {"city": "Paris"})),
            _response_event(("c1", "weather", {"temp": 22})),
        ]

        trajectory = extract_trajectory(events)

        assert len(trajectory.tool_calls) == 1
        record = trajectory.tool_calls[0]
        assert record.name == "weather"
        assert record.arguments == {"city": "Paris"}
        assert record.result == {"temp": 22}
        assert record.timestamp == 0.0

    def test_same_tool_calls_keep_own_results_when_responses_reversed(self) -> None:
        """Two same-tool calls match by ID, not by name or order."""
        events = [
            _id_call_event(
                ("c1", "weather", {"city": "Paris"}),
                ("c2", "weather", {"city": "Rome"}),
            ),
            _response_event(
                ("c2", "weather", {"temp": 30}),
                ("c1", "weather", {"temp": 22}),
            ),
        ]

        trajectory = extract_trajectory(events)

        assert len(trajectory.tool_calls) == 2
        assert [c.arguments for c in trajectory.tool_calls] == [
            {"city": "Paris"},
            {"city": "Rome"},
        ]
        assert [c.result for c in trajectory.tool_calls] == [
            {"temp": 22},
            {"temp": 30},
        ]

    def test_call_without_response_keeps_none_result(self) -> None:
        """A call that never gets a response keeps result None."""
        events = [
            _id_call_event(("c1", "weather", {"city": "Paris"})),
            _response_event(("c9", "other", {"ok": True})),
        ]

        trajectory = extract_trajectory(events)

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].name == "weather"
        assert trajectory.tool_calls[0].result is None

    def test_none_returning_tool_result_dict_is_kept(self) -> None:
        """ADK's ``{"result": None}`` for a None return stays a dict."""
        events = [
            _id_call_event(("c1", "noop", {})),
            _response_event(("c1", "noop", {"result": None})),
        ]

        trajectory = extract_trajectory(events)

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].result == {"result": None}

    def test_later_response_for_same_id_wins(self) -> None:
        """A confirmation error then a real response keeps the later one."""
        events = [
            _id_call_event(("c1", "transfer", {"amount": 5})),
            _response_event(("c1", "transfer", {"error": "needs confirmation"})),
            _response_event(("c1", "transfer", {"status": "done"}), timestamp=1003.0),
        ]

        trajectory = extract_trajectory(events)

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].result == {"status": "done"}

    def test_sensitive_result_key_is_redacted(self) -> None:
        """Redaction reaches a captured result, keeping other keys."""
        events = [
            _id_call_event(("c1", "creds", {})),
            _response_event(("c1", "creds", {"api_key": "s3cret", "city": "Paris"})),
        ]
        config = TrajectoryConfig(redact_sensitive=True, sensitive_keys=("api_key",))

        trajectory = extract_trajectory(events, config=config)

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].result == {
            "api_key": "[REDACTED]",
            "city": "Paris",
        }

    def test_long_result_string_is_truncated(self) -> None:
        """Truncation reaches a captured result."""
        events = [
            _id_call_event(("c1", "page", {})),
            _response_event(("c1", "page", {"body": "x" * 15, "n": 1})),
        ]
        config = TrajectoryConfig(max_string_length=10)

        trajectory = extract_trajectory(events, config=config)

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].result == {
            "body": "x" * 10 + "...[truncated 5 chars]",
            "n": 1,
        }

    def test_timestamps_are_seconds_from_first_event(self) -> None:
        """Calls 2.5 seconds apart get timestamps 0.0 and 2.5."""
        events = [
            _id_call_event(("c1", "a", {}), timestamp=1000.0),
            _id_call_event(("c2", "b", {}), timestamp=1002.5),
        ]

        trajectory = extract_trajectory(events)

        assert len(trajectory.tool_calls) == 2
        assert [c.timestamp for c in trajectory.tool_calls] == [
            pytest.approx(0.0),
            pytest.approx(2.5),
        ]

    def test_timestamp_reference_is_first_event_without_call(self) -> None:
        """The first event is the reference even when it has no call."""
        first = Event(
            author="user",
            invocation_id="inv1",
            timestamp=1000.0,
            content=types.Content(role="user", parts=[types.Part(text="hi")]),
        )
        events = [first, _id_call_event(("c1", "a", {}), timestamp=1001.0)]

        trajectory = extract_trajectory(events)

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].timestamp == pytest.approx(1.0)

    def test_none_id_call_never_matches_none_id_response(self) -> None:
        """A call without an ID keeps result None even beside a None-ID response."""
        events = [
            _id_call_event((None, "weather", {"city": "Paris"})),
            _response_event((None, "weather", {"temp": 22})),
        ]

        trajectory = extract_trajectory(events)

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].result is None

    def test_partial_response_is_ignored(self) -> None:
        """A response on a partial event does not fill the result."""
        events = [
            _id_call_event(("c1", "weather", {"city": "Paris"})),
            _response_event(("c1", "weather", {"temp": 22}), partial=True),
        ]

        trajectory = extract_trajectory(events)

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].result is None

    def test_unmatched_response_adds_no_record(self) -> None:
        """A response whose ID matches no call adds no record."""
        events = [
            _id_call_event(("c1", "weather", {"city": "Paris"})),
            _response_event(
                ("zz", "ghost", {"boo": 1}), ("c1", "weather", {"temp": 22})
            ),
        ]

        trajectory = extract_trajectory(events)

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].name == "weather"
        assert trajectory.tool_calls[0].result == {"temp": 22}


class TestExtractToolCalls:
    """Tests for tool call extraction functionality."""

    def test_extract_tool_calls_with_include_true(self) -> None:
        """Extract tool calls when include_tool_calls=True (default)."""
        # Create mock event with function call
        event = _call_event(("search", {"query": "AI"}))

        config = TrajectoryConfig(include_tool_calls=True)
        trajectory = extract_trajectory(events=[event], config=config)

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].name == "search"
        assert trajectory.tool_calls[0].arguments == {"query": "AI"}
        assert trajectory.tool_calls[0].result is None
        assert trajectory.tool_calls[0].timestamp == 0.0

    def test_extract_tool_calls_with_include_false(self) -> None:
        """Skip tool call extraction when include_tool_calls=False."""
        event = _call_event(("search", {"query": "AI"}))

        config = TrajectoryConfig(include_tool_calls=False)
        trajectory = extract_trajectory(events=[event], config=config)

        assert trajectory.tool_calls == ()

    def test_extract_multiple_tool_calls(self) -> None:
        """Extract multiple tool calls in chronological order."""
        event = _call_event(
            ("search", {"query": "AI"}),
            ("calculator", {"expression": "2+2"}),
        )

        trajectory = extract_trajectory(events=[event])

        assert len(trajectory.tool_calls) == 2
        assert trajectory.tool_calls[0].name == "search"
        assert trajectory.tool_calls[1].name == "calculator"

    def test_extract_tool_calls_no_args(self) -> None:
        """Handle tool calls with missing or non-dict args."""
        event = _call_event(("hello", None))

        trajectory = extract_trajectory(events=[event])

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].arguments == {}

    def test_extract_tool_calls_unknown_name(self) -> None:
        """Handle tool calls whose name is missing."""
        event = _call_event((None, {"key": "value"}))

        trajectory = extract_trajectory(events=[event])

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].name == "unknown"
        assert trajectory.tool_calls[0].arguments == {"key": "value"}


def _delta_event(state_delta: dict | None = None, text: str = "hi") -> Event:
    """Build a real ADK Event with a text part and an optional state delta.

    Args:
        state_delta: Value for ``EventActions.state_delta``; None keeps
            ADK's default empty dict, which means no state change.
        text: Text of the single model-role content part.

    Returns:
        A ``google.adk.events.Event`` with model-role content.
    """
    actions = (
        EventActions() if state_delta is None else EventActions(state_delta=state_delta)
    )
    return Event(
        author="agent",
        invocation_id="inv1",
        content=types.Content(role="model", parts=[types.Part(text=text)]),
        actions=actions,
    )


class TestExtractStateDeltas:
    """Tests for state delta extraction functionality."""

    def test_text_only_events_record_no_state_deltas(self) -> None:
        """Real events without a state change yield no deltas."""
        trajectory = extract_trajectory(events=[_delta_event(), _delta_event()])

        assert len(trajectory.state_deltas) == 0
        assert trajectory.state_deltas == ()

    def test_mixed_stream_records_only_changed_deltas_in_order(self) -> None:
        """Only events whose delta is non-empty are recorded, in order."""
        events = [
            _delta_event(),
            _delta_event({"count": 1}),
            _delta_event(),
            _delta_event({"stage": "done"}),
        ]

        trajectory = extract_trajectory(events=events)

        assert len(trajectory.state_deltas) == 2
        assert trajectory.state_deltas == ({"count": 1}, {"stage": "done"})

    def test_real_event_delta_skipped_when_include_false(self) -> None:
        """include_state_deltas=False drops even a real state change."""
        config = TrajectoryConfig(include_state_deltas=False)

        trajectory = extract_trajectory(
            events=[_delta_event({"count": 1})], config=config
        )

        assert len(trajectory.state_deltas) == 0
        assert trajectory.state_deltas == ()

    def test_real_event_delta_sensitive_key_redacted(self) -> None:
        """A sensitive key in a recorded delta is redacted, others kept."""
        event = _delta_event({"api_key": "sk-123", "count": 1})

        trajectory = extract_trajectory(events=[event])

        assert len(trajectory.state_deltas) == 1
        assert trajectory.state_deltas[0] == {"api_key": "[REDACTED]", "count": 1}

    def test_event_with_tool_call_and_delta_yields_one_of_each(self) -> None:
        """An event carrying a function call and a state change yields both."""
        event = Event(
            author="agent",
            invocation_id="inv1",
            content=types.Content(
                role="model",
                parts=[
                    types.Part(
                        function_call=types.FunctionCall(
                            id="t0", name="search", args={"q": "x"}
                        )
                    )
                ],
            ),
            actions=EventActions(state_delta={"search_count": 1}),
        )

        trajectory = extract_trajectory(events=[event])

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].name == "search"
        assert trajectory.tool_calls[0].arguments == {"q": "x"}
        assert len(trajectory.state_deltas) == 1
        assert trajectory.state_deltas == ({"search_count": 1},)

    def test_extract_state_deltas_with_include_true(self, mocker) -> None:
        """Extract state deltas when include_state_deltas=True (default)."""
        mock_actions = mocker.MagicMock()
        mock_actions.state_delta = {"search_count": 1}

        mock_event = mocker.MagicMock()
        mock_event.actions = mock_actions

        config = TrajectoryConfig(include_state_deltas=True)
        trajectory = extract_trajectory(events=[mock_event], config=config)

        assert len(trajectory.state_deltas) == 1
        assert trajectory.state_deltas[0] == {"search_count": 1}

    def test_extract_state_deltas_with_include_false(self, mocker) -> None:
        """Skip state delta extraction when include_state_deltas=False."""
        mock_actions = mocker.MagicMock()
        mock_actions.state_delta = {"search_count": 1}

        mock_event = mocker.MagicMock()
        mock_event.actions = mock_actions

        config = TrajectoryConfig(include_state_deltas=False)
        trajectory = extract_trajectory(events=[mock_event], config=config)

        assert trajectory.state_deltas == ()

    def test_extract_multiple_state_deltas(self, mocker) -> None:
        """Extract multiple state deltas in order."""
        mock_event1 = mocker.MagicMock()
        mock_event1.actions = mocker.MagicMock()
        mock_event1.actions.state_delta = {"count": 1}

        mock_event2 = mocker.MagicMock()
        mock_event2.actions = mocker.MagicMock()
        mock_event2.actions.state_delta = {"count": 2}

        trajectory = extract_trajectory(events=[mock_event1, mock_event2])

        assert len(trajectory.state_deltas) == 2
        assert trajectory.state_deltas[0] == {"count": 1}
        assert trajectory.state_deltas[1] == {"count": 2}


class TestExtractTokenUsage:
    """Tests for token usage extraction functionality."""

    def test_extract_token_usage_with_include_true(self, mocker) -> None:
        """Extract token usage when include_token_usage=True (default)."""
        mock_metadata = mocker.MagicMock()
        mock_metadata.prompt_token_count = 100
        mock_metadata.candidates_token_count = 50
        mock_metadata.total_token_count = 150

        mock_event = mocker.MagicMock()
        mock_event.usage_metadata = mock_metadata

        config = TrajectoryConfig(include_token_usage=True)
        trajectory = extract_trajectory(events=[mock_event], config=config)

        assert trajectory.token_usage is not None
        assert trajectory.token_usage.input_tokens == 100
        assert trajectory.token_usage.output_tokens == 50
        assert trajectory.token_usage.total_tokens == 150

    def test_extract_token_usage_with_include_false(self, mocker) -> None:
        """Skip token usage extraction when include_token_usage=False."""
        mock_metadata = mocker.MagicMock()
        mock_metadata.prompt_token_count = 100
        mock_metadata.candidates_token_count = 50
        mock_metadata.total_token_count = 150

        mock_event = mocker.MagicMock()
        mock_event.usage_metadata = mock_metadata

        config = TrajectoryConfig(include_token_usage=False)
        trajectory = extract_trajectory(events=[mock_event], config=config)

        assert trajectory.token_usage is None


class TestRedactionIntegration:
    """Tests for redaction applied during trajectory extraction."""

    def test_redact_tool_call_arguments(self) -> None:
        """Redact sensitive keys in tool call arguments."""
        event = _call_event(("auth", {"username": "alice", "password": "secret"}))

        config = TrajectoryConfig(redact_sensitive=True)
        trajectory = extract_trajectory(events=[event], config=config)

        assert trajectory.tool_calls[0].arguments["username"] == "alice"
        assert trajectory.tool_calls[0].arguments["password"] == "[REDACTED]"

    def test_extract_tool_call_without_result(self) -> None:
        """A call with no function response keeps a None result under redaction."""
        event = _call_event(("get_config", {}))

        config = TrajectoryConfig(redact_sensitive=True)
        trajectory = extract_trajectory(events=[event], config=config)

        # Verify tool call was extracted
        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].name == "get_config"
        assert trajectory.tool_calls[0].result is None

    def test_redact_state_deltas(self, mocker) -> None:
        """Redact sensitive keys in state deltas."""
        mock_actions = mocker.MagicMock()
        mock_actions.state_delta = {"user": "alice", "api_key": "secret123"}

        mock_event = mocker.MagicMock()
        mock_event.actions = mock_actions

        config = TrajectoryConfig(redact_sensitive=True, sensitive_keys=("api_key",))
        trajectory = extract_trajectory(events=[mock_event], config=config)

        assert trajectory.state_deltas[0]["user"] == "alice"
        assert trajectory.state_deltas[0]["api_key"] == "[REDACTED]"

    def test_redaction_disabled(self) -> None:
        """Skip redaction when redact_sensitive=False."""
        event = _call_event(("auth", {"password": "secret"}))

        config = TrajectoryConfig(redact_sensitive=False)
        trajectory = extract_trajectory(events=[event], config=config)

        assert trajectory.tool_calls[0].arguments["password"] == "secret"

    def test_custom_sensitive_keys(self) -> None:
        """Use custom sensitive keys for redaction."""
        event = _call_event(("store", {"ssn": "123-45-6789", "name": "Alice"}))

        config = TrajectoryConfig(sensitive_keys=("ssn",))
        trajectory = extract_trajectory(events=[event], config=config)

        assert trajectory.tool_calls[0].arguments["name"] == "Alice"
        assert trajectory.tool_calls[0].arguments["ssn"] == "[REDACTED]"

    def test_default_config_redacts_new_key(self) -> None:
        """Default TrajectoryConfig redacts new default keys like 'secret'."""
        event = _call_event(("vault", {"secret": "mysecret", "name": "test"}))

        trajectory = extract_trajectory(events=[event])

        assert trajectory.tool_calls[0].arguments["secret"] == "[REDACTED]"
        assert trajectory.tool_calls[0].arguments["name"] == "test"


class TestTruncationIntegration:
    """Tests for truncation applied during trajectory extraction."""

    def test_truncate_tool_call_arguments(self) -> None:
        """Truncate long strings in tool call arguments."""
        event = _call_event(("process", {"data": "x" * 200}))

        config = TrajectoryConfig(max_string_length=100)
        trajectory = extract_trajectory(events=[event], config=config)

        result = trajectory.tool_calls[0].arguments["data"]
        assert result == "x" * 100 + "...[truncated 100 chars]"

    def test_truncate_state_deltas(self, mocker) -> None:
        """Truncate long strings in state deltas."""
        mock_actions = mocker.MagicMock()
        mock_actions.state_delta = {"content": "y" * 300}

        mock_event = mocker.MagicMock()
        mock_event.actions = mock_actions

        config = TrajectoryConfig(max_string_length=100)
        trajectory = extract_trajectory(events=[mock_event], config=config)

        result = trajectory.state_deltas[0]["content"]
        assert result == "y" * 100 + "...[truncated 200 chars]"

    def test_truncation_disabled(self) -> None:
        """Skip truncation when max_string_length=None."""
        event = _call_event(("store", {"data": "z" * 1000}))

        config = TrajectoryConfig(max_string_length=None)
        trajectory = extract_trajectory(events=[event], config=config)

        assert trajectory.tool_calls[0].arguments["data"] == "z" * 1000


class TestRedactionAndTruncationOrder:
    """Tests for correct order of redaction before truncation."""

    def test_redaction_before_truncation(self) -> None:
        """Redacted values are not truncated (already short)."""
        event = _call_event(("auth", {"password": "x" * 200, "data": "y" * 200}))

        config = TrajectoryConfig(
            redact_sensitive=True,
            max_string_length=100,
        )
        trajectory = extract_trajectory(events=[event], config=config)

        # password is redacted (becomes short "[REDACTED]")
        assert trajectory.tool_calls[0].arguments["password"] == "[REDACTED]"
        # data is truncated (not redacted)
        assert "truncated 100 chars" in trajectory.tool_calls[0].arguments["data"]


class TestEdgeCases:
    """Tests for edge cases and graceful degradation."""

    def test_empty_events_list(self) -> None:
        """Handle empty events list gracefully."""
        trajectory = extract_trajectory(events=[], final_output="No events")

        assert trajectory.tool_calls == ()
        assert trajectory.state_deltas == ()
        assert trajectory.token_usage is None
        assert trajectory.final_output == "No events"
        assert trajectory.error is None

    def test_events_with_missing_attributes(self, mocker) -> None:
        """Handle events with missing or None attributes."""
        mock_event1 = mocker.MagicMock(spec=[])  # No attributes
        mock_event2 = mocker.MagicMock()
        mock_event2.actions = None  # actions is None

        trajectory = extract_trajectory(events=[mock_event1, mock_event2])

        assert trajectory.tool_calls == ()
        assert trajectory.state_deltas == ()

    def test_missing_token_usage_metadata(self, mocker) -> None:
        """Return None token_usage when metadata missing."""
        mock_event = mocker.MagicMock(spec=[])  # No usage_metadata

        config = TrajectoryConfig(include_token_usage=True)
        trajectory = extract_trajectory(events=[mock_event], config=config)

        assert trajectory.token_usage is None

    def test_none_response_handling(self) -> None:
        """Handle None values in tool call results."""
        event = _call_event(("test", None))

        trajectory = extract_trajectory(events=[event])

        assert len(trajectory.tool_calls) == 1
        assert trajectory.tool_calls[0].arguments == {}  # Empty dict, not None

    def test_graceful_degradation_with_partial_events(self, mocker) -> None:
        """Extract what's available even with incomplete event data."""
        # Event 1: Has tool call but no state delta. A real Event would carry
        # an empty state_delta dict, so a mock with real content parts is used.
        mock_actions1 = mocker.MagicMock()
        mock_actions1.state_delta = None

        mock_event1 = mocker.MagicMock()
        mock_event1.partial = False
        mock_event1.content = _call_event(("tool1", {})).content
        mock_event1.actions = mock_actions1
        mock_event1.usage_metadata = None

        # Event 2: Has state delta but no tool call
        mock_actions2 = mocker.MagicMock()
        mock_actions2.state_delta = {"key": "value"}

        mock_event2 = mocker.MagicMock()
        mock_event2.actions = mock_actions2

        # Event 3: Has token usage but nothing else
        mock_metadata = mocker.MagicMock()
        mock_metadata.prompt_token_count = 10
        mock_metadata.candidates_token_count = 5
        mock_metadata.total_token_count = 15

        mock_event3 = mocker.MagicMock()
        mock_event3.usage_metadata = mock_metadata

        trajectory = extract_trajectory(events=[mock_event1, mock_event2, mock_event3])

        # Should extract all available data
        assert len(trajectory.tool_calls) == 1
        assert len(trajectory.state_deltas) == 1
        assert trajectory.token_usage is not None
        assert trajectory.token_usage.total_tokens == 15


# =============================================================================
# Tests for extract_final_output function (TC-001 through TC-010)
# =============================================================================


class MockPart:
    """Mock ADK Part object for testing extract_final_output."""

    def __init__(self, text: str | None = None, thought: bool | None = None) -> None:
        """Initialize mock part."""
        self.text = text
        if thought is not None:
            self.thought = thought


class MockContent:
    """Mock ADK Content object for testing."""

    def __init__(self, parts: list[MockPart] | None = None) -> None:
        """Initialize mock content."""
        self.parts = parts


class MockActions:
    """Mock ADK EventActions object for testing."""

    def __init__(self, response_content: list[MockPart] | None = None) -> None:
        """Initialize mock actions."""
        self.response_content = response_content


class MockEvent:
    """Mock ADK Event object for testing."""

    def __init__(
        self,
        is_final: bool = True,
        actions: MockActions | None = None,
        content: MockContent | None = None,
    ) -> None:
        """Initialize mock event."""
        self._is_final = is_final
        self.actions = actions
        self.content = content

    def is_final_response(self) -> bool:
        """Return whether this is a final response event."""
        return self._is_final


class TestExtractFinalOutput:
    """Unit tests for extract_final_output function.

    Tests cover TC-001 through TC-010 from the contract specification.
    Verifies FR-001, FR-002, FR-003, FR-004, FR-005, FR-012, FR-013.
    """

    def test_tc001_extract_from_response_content(self) -> None:
        """TC-001: Extract from response_content when available."""
        from gepa_adk.utils.events import extract_final_output

        event = MockEvent(
            is_final=True,
            actions=MockActions(response_content=[MockPart(text="Hello")]),
        )

        result = extract_final_output([event])
        assert result == "Hello"

    def test_tc002_fallback_to_content_parts(self) -> None:
        """TC-002: Fallback to content.parts when response_content unavailable."""
        from gepa_adk.utils.events import extract_final_output

        event = MockEvent(
            is_final=True,
            actions=None,
            content=MockContent(parts=[MockPart(text="World")]),
        )

        result = extract_final_output([event])
        assert result == "World"

    def test_tc003_filter_thought_parts(self) -> None:
        """TC-003: Filter out parts where thought=True."""
        from gepa_adk.utils.events import extract_final_output

        event = MockEvent(
            is_final=True,
            content=MockContent(
                parts=[
                    MockPart(text="Thinking...", thought=True),
                    MockPart(text="Answer"),
                ]
            ),
        )

        result = extract_final_output([event])
        assert result == "Answer"

    def test_tc004_all_thought_parts_returns_empty(self) -> None:
        """TC-004: Return empty string when all parts have thought=True."""
        from gepa_adk.utils.events import extract_final_output

        event = MockEvent(
            is_final=True,
            content=MockContent(parts=[MockPart(text="Thinking...", thought=True)]),
        )

        result = extract_final_output([event])
        assert result == ""

    def test_tc005_empty_events_list(self) -> None:
        """TC-005: Return empty string for empty events list."""
        from gepa_adk.utils.events import extract_final_output

        result = extract_final_output([])
        assert result == ""

    def test_tc006_concatenated_mode(self) -> None:
        """TC-006: Concatenate all parts when prefer_concatenated=True."""
        from gepa_adk.utils.events import extract_final_output

        events = [
            MockEvent(
                is_final=True,
                content=MockContent(parts=[MockPart(text="chunk1")]),
            ),
            MockEvent(
                is_final=True,
                content=MockContent(parts=[MockPart(text="chunk2")]),
            ),
        ]

        result = extract_final_output(events, prefer_concatenated=True)
        assert result == "chunk1chunk2"

    def test_tc007_skip_non_final_events(self) -> None:
        """TC-007: Skip events where is_final_response() returns False."""
        from gepa_adk.utils.events import extract_final_output

        events = [
            MockEvent(
                is_final=False,
                content=MockContent(parts=[MockPart(text="Not final")]),
            ),
        ]

        result = extract_final_output(events)
        assert result == ""

    def test_tc008_multiple_events_default_mode(self) -> None:
        """TC-008: Default mode returns text from LAST final event.

        For multi-agent pipelines (SequentialAgent), the last final response
        is the pipeline result. Returning the first would score intermediate
        outputs instead of the final result.
        """
        from gepa_adk.utils.events import extract_final_output

        events = [
            MockEvent(
                is_final=True,
                content=MockContent(parts=[MockPart(text="first")]),
            ),
            MockEvent(
                is_final=True,
                content=MockContent(parts=[MockPart(text="second")]),
            ),
        ]

        result = extract_final_output(events)
        assert result == "second"

    def test_multi_agent_pipeline_returns_last_agent_output(self) -> None:
        """Multi-agent pipeline (SequentialAgent) returns final agent's output.

        Simulates a Generator → Refiner → Writer pipeline where each agent
        produces a final response. The scorer should receive Writer's output.
        """
        from gepa_adk.utils.events import extract_final_output

        events = [
            MockEvent(
                is_final=True,
                content=MockContent(parts=[MockPart(text="Generator output")]),
            ),
            MockEvent(
                is_final=True,
                content=MockContent(parts=[MockPart(text="Refiner output")]),
            ),
            MockEvent(
                is_final=True,
                content=MockContent(parts=[MockPart(text="Writer output")]),
            ),
        ]

        result = extract_final_output(events)
        assert result == "Writer output"

    def test_last_output_skips_empty_intermediate_events(self) -> None:
        """Default mode skips empty/thought-only events and returns LAST non-empty.

        Verifies that intermediate events with empty text don't reset the
        last_output tracking - we should get the last event with actual content.
        """
        from gepa_adk.utils.events import extract_final_output

        events = [
            MockEvent(
                is_final=True,
                content=MockContent(parts=[MockPart(text="First output")]),
            ),
            MockEvent(
                is_final=True,
                content=MockContent(parts=[MockPart(text="")]),  # Empty
            ),
            MockEvent(
                is_final=True,
                content=MockContent(parts=[MockPart(text=None)]),  # None
            ),
            MockEvent(
                is_final=True,
                content=MockContent(parts=[MockPart(text="Last output")]),
            ),
        ]

        result = extract_final_output(events)
        assert result == "Last output"

    def test_tc009_graceful_handling_missing_attributes(self) -> None:
        """TC-009: Gracefully handle event without actions or content."""
        from gepa_adk.utils.events import extract_final_output

        # Create minimal event with only is_final_response method
        class MinimalEvent:
            def is_final_response(self) -> bool:
                return True

        result = extract_final_output([MinimalEvent()])
        assert result == ""

    def test_tc010_part_without_thought_attribute(self) -> None:
        """TC-010: Treat missing thought attribute as False."""
        from gepa_adk.utils.events import extract_final_output

        # Part without thought attribute
        part = MockPart(text="Text")
        if hasattr(part, "thought"):
            delattr(part, "thought")

        event = MockEvent(
            is_final=True,
            content=MockContent(parts=[part]),
        )

        result = extract_final_output([event])
        assert result == "Text"

    def test_empty_text_parts_skipped(self) -> None:
        """Parts with empty or None text should be skipped."""
        from gepa_adk.utils.events import extract_final_output

        event = MockEvent(
            is_final=True,
            content=MockContent(
                parts=[
                    MockPart(text=""),
                    MockPart(text=None),
                    MockPart(text="Valid"),
                ]
            ),
        )

        result = extract_final_output([event])
        assert result == "Valid"

    def test_response_content_with_thought_filtering(self) -> None:
        """Thought filtering should work on response_content too."""
        from gepa_adk.utils.events import extract_final_output

        event = MockEvent(
            is_final=True,
            actions=MockActions(
                response_content=[
                    MockPart(text="Reasoning...", thought=True),
                    MockPart(text="Final answer"),
                ]
            ),
        )

        result = extract_final_output([event])
        assert result == "Final answer"

    def test_concatenated_mode_filters_thoughts(self) -> None:
        """Concatenated mode should also filter thought parts."""
        from gepa_adk.utils.events import extract_final_output

        events = [
            MockEvent(
                is_final=True,
                content=MockContent(
                    parts=[
                        MockPart(text="Thinking...", thought=True),
                        MockPart(text="chunk1"),
                    ]
                ),
            ),
            MockEvent(
                is_final=True,
                content=MockContent(parts=[MockPart(text="chunk2")]),
            ),
        ]

        result = extract_final_output(events, prefer_concatenated=True)
        assert "Thinking" not in result
        assert result == "chunk1chunk2"

    def test_empty_response_content_falls_back(self) -> None:
        """Empty response_content should fallback to content.parts."""
        from gepa_adk.utils.events import extract_final_output

        event = MockEvent(
            is_final=True,
            actions=MockActions(response_content=[]),
            content=MockContent(parts=[MockPart(text="Fallback")]),
        )

        result = extract_final_output([event])
        assert result == "Fallback"


# =============================================================================
# Tests for partition_events_by_agent function
# =============================================================================


class MockAgentEvent:
    """Mock ADK Event object with author field for testing partition_events_by_agent."""

    def __init__(self, author: str | None = None) -> None:
        """Initialize mock event with author."""
        if author is not None:
            self.author = author


class TestPartitionEventsByAgent:
    """Unit tests for partition_events_by_agent function.

    Verifies event partitioning by agent author field for multi-agent
    trajectory extraction from SequentialAgent/ParallelAgent events.
    """

    def test_partition_single_agent_events(self) -> None:
        """Events from single agent are grouped together."""
        events = [
            MockAgentEvent(author="generator"),
            MockAgentEvent(author="generator"),
            MockAgentEvent(author="generator"),
        ]

        result = partition_events_by_agent(events)

        assert len(result) == 1
        assert "generator" in result
        assert len(result["generator"]) == 3

    def test_partition_multiple_agents(self) -> None:
        """Events are partitioned into separate lists per agent."""
        events = [
            MockAgentEvent(author="generator"),
            MockAgentEvent(author="critic"),
            MockAgentEvent(author="generator"),
            MockAgentEvent(author="refiner"),
            MockAgentEvent(author="critic"),
        ]

        result = partition_events_by_agent(events)

        assert len(result) == 3
        assert "generator" in result
        assert "critic" in result
        assert "refiner" in result
        assert len(result["generator"]) == 2
        assert len(result["critic"]) == 2
        assert len(result["refiner"]) == 1

    def test_partition_empty_events_returns_empty_dict(self) -> None:
        """Empty events list returns empty dictionary."""
        result = partition_events_by_agent([])

        assert result == {}

    def test_partition_excludes_user_events(self) -> None:
        """Events with author='user' are excluded from partitions."""
        events = [
            MockAgentEvent(author="user"),
            MockAgentEvent(author="generator"),
            MockAgentEvent(author="user"),
            MockAgentEvent(author="critic"),
        ]

        result = partition_events_by_agent(events)

        assert "user" not in result
        assert len(result) == 2
        assert len(result["generator"]) == 1
        assert len(result["critic"]) == 1

    def test_partition_excludes_events_without_author_attribute(self) -> None:
        """Events missing author attribute are excluded."""
        # Create event without author attribute
        event_no_author = object()  # Basic object has no author attr
        event_with_author = MockAgentEvent(author="generator")

        events = [event_no_author, event_with_author]

        result = partition_events_by_agent(events)

        assert len(result) == 1
        assert "generator" in result
        assert len(result["generator"]) == 1

    def test_partition_excludes_events_with_none_author(self) -> None:
        """Events with author=None are excluded."""

        # MockAgentEvent with no author set (has attr but value is None)
        class EventWithNoneAuthor:
            author = None

        events = [
            EventWithNoneAuthor(),
            MockAgentEvent(author="generator"),
        ]

        result = partition_events_by_agent(events)

        assert len(result) == 1
        assert "generator" in result

    def test_partition_preserves_event_order_within_agent(self) -> None:
        """Events maintain chronological order within each agent's partition."""
        event1 = MockAgentEvent(author="generator")
        event2 = MockAgentEvent(author="generator")
        event3 = MockAgentEvent(author="generator")

        events = [event1, event2, event3]

        result = partition_events_by_agent(events)

        # Verify order is preserved (same object references)
        assert result["generator"][0] is event1
        assert result["generator"][1] is event2
        assert result["generator"][2] is event3

    def test_partition_all_user_events_returns_empty_dict(self) -> None:
        """Partitioning only user events returns empty dictionary."""
        events = [
            MockAgentEvent(author="user"),
            MockAgentEvent(author="user"),
        ]

        result = partition_events_by_agent(events)

        assert result == {}

    def test_partition_sequential_agent_interleaved_events(self) -> None:
        """Simulates SequentialAgent event stream with interleaved agents."""
        # Simulate: generator -> critic -> refiner execution
        events = [
            MockAgentEvent(author="user"),  # Input
            MockAgentEvent(author="generator"),  # Generator processing
            MockAgentEvent(author="generator"),  # Generator output
            MockAgentEvent(author="critic"),  # Critic processing
            MockAgentEvent(author="critic"),  # Critic feedback
            MockAgentEvent(author="refiner"),  # Refiner processing
            MockAgentEvent(author="refiner"),  # Refiner output
        ]

        result = partition_events_by_agent(events)

        assert len(result) == 3
        assert len(result["generator"]) == 2
        assert len(result["critic"]) == 2
        assert len(result["refiner"]) == 2

    def test_partition_empty_string_author_excluded(self) -> None:
        """Events with empty string author are excluded."""

        class EventWithEmptyAuthor:
            author = ""

        events = [
            EventWithEmptyAuthor(),
            MockAgentEvent(author="generator"),
        ]

        result = partition_events_by_agent(events)

        assert "" not in result
        assert len(result) == 1
        assert "generator" in result


class TestExtractReasoningFromEvents:
    """Unit tests for extract_reasoning_from_events function."""

    def test_none_events_returns_none(self) -> None:
        """Verify None input returns None."""
        from gepa_adk.utils.events import extract_reasoning_from_events

        assert extract_reasoning_from_events(None) is None

    def test_empty_events_returns_none(self) -> None:
        """Verify empty list returns None."""
        from gepa_adk.utils.events import extract_reasoning_from_events

        assert extract_reasoning_from_events([]) is None

    def test_thought_parts_preferred_over_text(self) -> None:
        """Verify thought-tagged parts are preferred over regular text."""
        from gepa_adk.utils.events import extract_reasoning_from_events

        event = MockEvent(
            is_final=True,
            content=MockContent(
                parts=[
                    MockPart(text="thinking about it", thought=True),
                    MockPart(text="final answer", thought=False),
                ]
            ),
        )

        result = extract_reasoning_from_events([event])
        assert result == "thinking about it"

    def test_returns_none_when_no_thought_parts(self) -> None:
        """Verify None returned when no thought-tagged parts exist."""
        from gepa_adk.utils.events import extract_reasoning_from_events

        event = MockEvent(
            is_final=True,
            content=MockContent(parts=[MockPart(text="regular text")]),
        )

        result = extract_reasoning_from_events([event])
        assert result is None

    def test_non_final_events_skipped(self) -> None:
        """Verify non-final events are skipped."""
        from gepa_adk.utils.events import extract_reasoning_from_events

        event = MockEvent(
            is_final=False,
            content=MockContent(parts=[MockPart(text="intermediate", thought=True)]),
        )

        result = extract_reasoning_from_events([event])
        assert result is None

    def test_multiple_thought_parts_joined(self) -> None:
        """Verify multiple thought parts are joined with newlines."""
        from gepa_adk.utils.events import extract_reasoning_from_events

        event = MockEvent(
            is_final=True,
            content=MockContent(
                parts=[
                    MockPart(text="first thought", thought=True),
                    MockPart(text="second thought", thought=True),
                ]
            ),
        )

        result = extract_reasoning_from_events([event])
        assert result == "first thought\nsecond thought"

    def test_empty_text_parts_skipped(self) -> None:
        """Verify parts with empty/None text are skipped."""
        from gepa_adk.utils.events import extract_reasoning_from_events

        event = MockEvent(
            is_final=True,
            content=MockContent(
                parts=[
                    MockPart(text=None, thought=True),
                    MockPart(text="", thought=True),
                    MockPart(text="valid thought", thought=True),
                ]
            ),
        )

        result = extract_reasoning_from_events([event])
        assert result == "valid thought"


_PYPROJECT = Path(__file__).resolve().parents[3] / "pyproject.toml"
_PYDANTIC_FLOOR = Version("2.12.0")
_GOOGLE_ADK_FLOOR = Version("1.39.1")
_LITELLM_FLOOR = Version("1.84")


def _declared_floor(deps: list[str], name: str) -> Version:
    """Return the highest lower bound declared for one requirement.

    Args:
        deps: Requirement strings from a pyproject dependency list.
        name: The distribution name to look up.

    Returns:
        The largest lower-bound version in that requirement's specifier.
    """
    reqs = [Requirement(dep) for dep in deps if Requirement(dep).name == name]
    assert len(reqs) == 1, f"expected one {name} requirement, got {reqs}"
    lower_bounds = [
        Version(spec.version)
        for spec in reqs[0].specifier
        if spec.operator in (">=", ">", "==", "~=")
    ]
    assert lower_bounds, f"no lower bound in {reqs[0]}"
    return max(lower_bounds)


class _NoJsonForm:
    """An object pydantic cannot serialize natively, with a fixed ``str()``."""

    def __str__(self) -> str:
        """Return the marker text the fallback path must emit.

        Returns:
            A fixed marker string.
        """
        return "no-json-form-marker"


class TestPydanticFloor:
    """Pin the pydantic floor and the ``fallback=`` path that depends on it."""

    def test_pydantic_floor_meets_google_adk_requirement(self) -> None:
        """Declare a pydantic lower bound of at least 2.12.0.

        google-adk 1.39.1, the declared google-adk floor, requires
        ``pydantic>=2.12.0``, and ``to_jsonable_python(..., fallback=)`` is
        used by ``extract_output_from_state``.
        """
        project = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))["project"]
        reqs = [
            Requirement(dep)
            for dep in project["dependencies"]
            if Requirement(dep).name == "pydantic"
        ]
        assert len(reqs) == 1
        lower_bounds = [
            Version(spec.version)
            for spec in reqs[0].specifier
            if spec.operator in (">=", ">", "==", "~=")
        ]
        assert lower_bounds, f"no lower bound in {reqs[0]}"
        assert max(lower_bounds) >= _PYDANTIC_FLOOR, (
            f"pydantic floor {max(lower_bounds)} < {_PYDANTIC_FLOOR}"
        )

    def test_pydantic_floor_fallback_renders_str_of_unserializable_leaf(
        self,
    ) -> None:
        """Render a nested leaf with no JSON form as its ``str()`` text."""
        state = {"out": {"label": "x", "obj": _NoJsonForm(), "items": [1, 2]}}

        result = extract_output_from_state(state, "out")

        assert result is not None
        assert json.loads(result) == {
            "label": "x",
            "obj": "no-json-form-marker",
            "items": [1, 2],
        }


class TestDependencyFloors:
    """Pin the google-adk and litellm floors and the ``db`` extra to what CI tests."""

    def test_google_adk_floor_is_the_tested_minimum(self) -> None:
        """Declare a google-adk lower bound of at least 1.39.1, the CI floor leg."""
        project = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))["project"]

        floor = _declared_floor(project["dependencies"], "google-adk")

        assert floor >= _GOOGLE_ADK_FLOOR, (
            f"google-adk floor {floor} < {_GOOGLE_ADK_FLOOR}"
        )

    def test_litellm_floor_meets_google_adk_litellm_extra(self) -> None:
        """Declare a litellm lower bound of at least 1.84.

        google-adk 2.9.2's ``litellm`` extra requires ``litellm>=1.84``.
        """
        project = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))["project"]

        floor = _declared_floor(project["dependencies"], "litellm")

        assert floor >= _LITELLM_FLOOR, f"litellm floor {floor} < {_LITELLM_FLOOR}"

    def test_db_extra_pulls_google_adk_db_at_the_same_floor(self) -> None:
        """Declare a ``db`` extra that installs ``google-adk[db]`` at the floor."""
        project = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))["project"]
        extras = project.get("optional-dependencies", {})

        assert "db" in extras, f"no db extra in {sorted(extras)}"
        reqs = [Requirement(dep) for dep in extras["db"]]
        assert len(reqs) == 1
        assert reqs[0].name == "google-adk"
        assert reqs[0].extras == {"db"}
        assert _declared_floor(extras["db"], "google-adk") >= _GOOGLE_ADK_FLOOR

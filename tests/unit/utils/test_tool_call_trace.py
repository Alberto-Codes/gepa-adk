"""Unit tests for the tool call entries sent to the reflection model."""

from __future__ import annotations

import json
from typing import Any

import pytest

from gepa_adk.domain.trajectory import ToolCallRecord
from gepa_adk.domain.types import TrajectoryConfig
from gepa_adk.utils.tool_call_trace import (
    TOOL_CALL_TEXT_LIMIT,
    build_tool_call_trace,
    truncate_with_marker,
)

pytestmark = pytest.mark.unit

CALLS = TrajectoryConfig(reflection_trace="calls")


def _call(name: str, arguments: dict[str, Any], result: Any = None) -> ToolCallRecord:
    return ToolCallRecord(name=name, arguments=arguments, result=result, timestamp=0.0)


def _entries(*calls: ToolCallRecord, config: TrajectoryConfig = CALLS) -> Any:
    return build_tool_call_trace(calls, config)["tool_calls"]


class TestToolCallEntries:
    """Each call becomes a {name, arguments, result} entry in call order."""

    def test_two_tools_give_two_entries_in_call_order(self) -> None:
        """Two different tools give two exact entries in call order."""
        entries = _entries(
            _call("search", {"query": "paris", "limit": 3}, {"hits": ["a", "b"]}),
            _call("fetch", {"url": "https://x.test"}, {"status": 200, "body": "ok"}),
        )

        assert entries == [
            {
                "name": "search",
                "arguments": '{"limit": 3, "query": "paris"}',
                "result": '{"hits": ["a", "b"]}',
            },
            {
                "name": "fetch",
                "arguments": '{"url": "https://x.test"}',
                "result": '{"body": "ok", "status": 200}',
            },
        ]

    def test_missing_result_is_none(self) -> None:
        """A call with no captured response has a None result."""
        entries = _entries(_call("ping", {"host": "a"}, None))

        assert entries == [
            {"name": "ping", "arguments": '{"host": "a"}', "result": None}
        ]
        assert entries[0]["result"] is None

    def test_no_calls_gives_no_tool_calls_key_in_calls_mode(self) -> None:
        """Calls mode adds no tool_calls key when there are no calls."""
        assert build_tool_call_trace((), CALLS) == {}

    def test_no_calls_gives_no_tool_calls_key_in_summary_mode(self) -> None:
        """Summary mode adds no tool_calls key when there are no calls."""
        assert build_tool_call_trace((), TrajectoryConfig()) == {}

    def test_summary_mode_gives_the_call_count(self) -> None:
        """Summary mode keeps today's call count."""
        calls = (_call("a", {"x": 1}, {"r": 1}), _call("b", {"y": 2}, None))

        assert build_tool_call_trace(calls, TrajectoryConfig()) == {"tool_calls": 2}


class TestCollapse:
    """A run of calls that each extend the previous one keeps only its last."""

    def test_tool_mapped_over_three_items_keeps_three_entries(self) -> None:
        """One tool mapped over different items keeps every call."""
        entries = _entries(
            _call("lookup", {"id": "a"}, {"v": 1}),
            _call("lookup", {"id": "b"}, {"v": 2}),
            _call("lookup", {"id": "c"}, {"v": 3}),
        )

        assert [e["arguments"] for e in entries] == [
            '{"id": "a"}',
            '{"id": "b"}',
            '{"id": "c"}',
        ]

    def test_growing_list_run_keeps_only_last_entry(self) -> None:
        """Four calls each growing a list by one item keep only the last."""
        entries = _entries(
            _call("plan", {"steps": ["s1"], "goal": "g"}, {"n": 1}),
            _call("plan", {"steps": ["s1", "s2"], "goal": "g"}, {"n": 2}),
            _call("plan", {"steps": ["s1", "s2", "s3"], "goal": "g"}, {"n": 3}),
            _call("plan", {"steps": ["s1", "s2", "s3", "s4"], "goal": "g"}, {"n": 4}),
        )

        assert entries == [
            {
                "name": "plan",
                "arguments": '{"goal": "g", "steps": ["s1", "s2", "s3", "s4"]}',
                "result": '{"n": 4}',
            }
        ]

    def test_growing_string_prefix_collapses(self) -> None:
        """A string argument growing by prefix collapses to the last call."""
        entries = _entries(
            _call("write", {"text": "Hel"}, None),
            _call("write", {"text": "Hello"}, None),
            _call("write", {"text": "Hello world"}, {"ok": True}),
        )

        assert entries == [
            {
                "name": "write",
                "arguments": '{"text": "Hello world"}',
                "result": '{"ok": true}',
            }
        ]

    def test_identical_repeats_all_stay(self) -> None:
        """Identical repeated calls are not merged."""
        call = _call("poll", {"job": "j1"}, {"state": "running"})

        entries = _entries(call, call, call)

        assert len(entries) == 3
        assert all(e["arguments"] == '{"job": "j1"}' for e in entries)

    def test_interleaved_extension_is_not_merged(self) -> None:
        """A different call between two extending calls keeps all three."""
        entries = _entries(
            _call("plan", {"steps": ["s1"]}),
            _call("other", {"steps": ["s1"]}),
            _call("plan", {"steps": ["s1", "s2"]}),
        )

        assert [(e["name"], e["arguments"]) for e in entries] == [
            ("plan", '{"steps": ["s1"]}'),
            ("other", '{"steps": ["s1"]}'),
            ("plan", '{"steps": ["s1", "s2"]}'),
        ]

    def test_different_argument_keys_do_not_collapse(self) -> None:
        """A call with a different argument key set is not an extension."""
        entries = _entries(
            _call("plan", {"steps": ["s1"]}),
            _call("plan", {"steps": ["s1", "s2"], "extra": 1}),
        )

        assert len(entries) == 2

    def test_changed_non_prefix_value_does_not_collapse(self) -> None:
        """A changed scalar argument stops the collapse."""
        entries = _entries(
            _call("plan", {"steps": ["s1"], "goal": "a"}),
            _call("plan", {"steps": ["s1", "s2"], "goal": "b"}),
        )

        assert len(entries) == 2


class TestCap:
    """Each arguments or result string over the limit is cut with a marker."""

    def test_limit_is_2000(self) -> None:
        """The per-string cap is 2000 characters."""
        assert TOOL_CALL_TEXT_LIMIT == 2000

    def test_long_result_is_cut_with_marker(self) -> None:
        """A result over the cap is cut and ends with the exact marker."""
        payload = "x" * 3000
        serialised = json.dumps({"body": payload}, sort_keys=True)

        result = _entries(_call("fetch", {"u": 1}, {"body": payload}))[0]["result"]

        omitted = len(serialised) - 2000
        assert result == serialised[:2000] + f"…[truncated, {omitted} chars omitted]"
        assert omitted == 1012

    def test_long_arguments_are_cut_with_marker(self) -> None:
        """Arguments over the cap are cut and end with the exact marker."""
        serialised = json.dumps({"q": "y" * 2500}, sort_keys=True)

        arguments = _entries(_call("search", {"q": "y" * 2500}))[0]["arguments"]

        assert arguments == (
            serialised[:2000] + f"…[truncated, {len(serialised) - 2000} chars omitted]"
        )

    def test_exactly_2000_chars_is_not_cut(self) -> None:
        """A serialised result of exactly 2000 characters is kept whole."""
        # {"body": "<pad>"} adds 12 characters around the padding.
        result_value = {"body": "z" * 1988}
        serialised = json.dumps(result_value, sort_keys=True)
        assert len(serialised) == 2000

        result = _entries(_call("fetch", {}, result_value))[0]["result"]

        assert result == serialised
        assert "truncated" not in result

    def test_2001_chars_is_cut_by_one(self) -> None:
        """A serialised result of 2001 characters loses one character."""
        result = _entries(_call("fetch", {}, {"body": "z" * 1989}))[0]["result"]

        assert result.endswith("…[truncated, 1 chars omitted]")
        assert len(result) == 2000 + len("…[truncated, 1 chars omitted]")

    def test_truncate_with_marker_matches_proposer_format(self) -> None:
        """The marker matches the proposer's truncation marker."""
        assert truncate_with_marker("abcdef", 4) == "abcd…[truncated, 2 chars omitted]"
        assert truncate_with_marker("abcd", 4) == "abcd"


class TestRedaction:
    """Calls mode redacts sensitive_keys whatever redact_sensitive says."""

    SECRET = "s3cr3t-value-123"

    def _trace(self, config: TrajectoryConfig) -> dict[str, Any]:
        calls = (
            _call(
                "login",
                {"user": "alice", "password": self.SECRET},
                {"session": {"token": self.SECRET, "ok": True}},
            ),
        )
        return build_tool_call_trace(calls, config)

    def test_secret_redacted_when_redact_sensitive_is_false(self) -> None:
        """Sensitive keys are redacted even with redact_sensitive=False."""
        config = TrajectoryConfig(reflection_trace="calls", redact_sensitive=False)

        trace = self._trace(config)

        assert self.SECRET not in json.dumps(trace)
        assert trace["tool_calls"] == [
            {
                "name": "login",
                "arguments": '{"password": "[REDACTED]", "user": "alice"}',
                "result": '{"session": {"ok": true, "token": "[REDACTED]"}}',
            }
        ]

    def test_empty_sensitive_keys_opts_out(self) -> None:
        """sensitive_keys=() sends the raw values."""
        config = TrajectoryConfig(
            reflection_trace="calls", redact_sensitive=False, sensitive_keys=()
        )

        dumped = json.dumps(self._trace(config))

        assert dumped.count(self.SECRET) == 2
        assert "[REDACTED]" not in dumped

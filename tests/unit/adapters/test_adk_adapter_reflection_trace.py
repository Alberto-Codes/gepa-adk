"""Unit tests for the reflection_trace switch on ADKAdapter trials."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from google.adk.agents import LlmAgent

from gepa_adk.adapters.evolution.adk_adapter import ADKAdapter
from gepa_adk.domain.trajectory import ADKTrajectory, TokenUsage, ToolCallRecord
from gepa_adk.domain.types import TrajectoryConfig

pytestmark = pytest.mark.unit

SECRET = "hunter2-secret"


def _adapter(config: TrajectoryConfig | None = None) -> ADKAdapter:
    agent = MagicMock(spec=LlmAgent)
    agent.instruction = "test instruction"
    agent.name = "test_agent"
    return ADKAdapter(
        agent=agent,
        scorer=MagicMock(),
        executor=MagicMock(),
        proposer=AsyncMock(),
        trajectory_config=config,
    )


def _trajectory(*calls: ToolCallRecord) -> ADKTrajectory:
    return ADKTrajectory(
        tool_calls=calls,
        state_deltas=(),
        token_usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        final_output="done",
        error=None,
    )


def _trial(adapter: ADKAdapter, trajectory: ADKTrajectory) -> dict[str, Any]:
    return adapter._build_trial(
        input_text="in", output="out", score=0.5, trajectory=trajectory
    )


CALLS = (
    ToolCallRecord(
        name="login",
        arguments={"user": "alice", "password": SECRET},
        result={"ok": True},
        timestamp=0.0,
    ),
    ToolCallRecord(name="search", arguments={"q": "x"}, result=None, timestamp=0.1),
)


class TestReflectionTraceThroughAdapter:
    """The adapter's trial trace follows TrajectoryConfig.reflection_trace."""

    def test_default_config_keeps_summary_trace(self) -> None:
        """The default config gives today's summary trace exactly."""
        trial = _trial(_adapter(), _trajectory(*CALLS))

        assert trial["trajectory"]["trace"] == {"tool_calls": 2, "tokens": 15}

    def test_calls_mode_sends_redacted_entries(self) -> None:
        """Calls mode puts redacted entries in the adapter's trial trace."""
        config = TrajectoryConfig(reflection_trace="calls", redact_sensitive=False)

        trial = _trial(_adapter(config), _trajectory(*CALLS))

        assert trial["trajectory"]["trace"] == {
            "tool_calls": [
                {
                    "name": "login",
                    "arguments": '{"password": "[REDACTED]", "user": "alice"}',
                    "result": '{"ok": true}',
                },
                {"name": "search", "arguments": '{"q": "x"}', "result": None},
            ],
            "tokens": 15,
        }
        assert SECRET not in json.dumps(trial)

    @pytest.mark.parametrize(
        "config",
        [TrajectoryConfig(), TrajectoryConfig(reflection_trace="calls")],
        ids=["summary", "calls"],
    )
    def test_no_calls_gives_no_tool_calls_key(self, config: TrajectoryConfig) -> None:
        """A trial with no calls has no tool_calls key in either mode."""
        trial = _trial(_adapter(config), _trajectory())

        assert trial["trajectory"]["trace"] == {"tokens": 15}
        assert "tool_calls" not in trial["trajectory"]["trace"]

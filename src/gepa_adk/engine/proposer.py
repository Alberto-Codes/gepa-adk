"""Async reflective mutation proposer for GEPA evolution.

This module provides the AsyncReflectiveMutationProposer class that generates
text mutations via LLM reflection. It takes a component's current text and
component feedback containing performance data, then uses async LLM calls to
propose improved text.

Terminology:
    - **component**: An evolvable unit with a name and text (like a gear in a machine)
    - **component_text**: The current text content of a component being evolved
    - **trial**: One performance record containing:
        - input: What was given to the system
        - output: What the system produced
        - feedback: Critic evaluation (score, feedback_text, feedback_*)
        - trajectory: Execution record (tool calls, state, events)
    - **trials**: Collection of trial records for reflection
    - **proposed_component_text**: The improved text for the same component

Attributes:
    AsyncReflectiveMutationProposer (class): Main proposer class that generates
        text mutations via LLM reflection.
    ReflectionFn (type alias): Async callable signature for reflection functions:
        ``(component_text, trials, component_name) -> (proposed_text, reasoning)``
        or ``(proposed_text, reasoning, token_usage)``.
    ReflectiveDataset (type alias): Mapping of component names to trial sequences.
    ProposalResult (type alias): Dictionary of proposed mutations or None.
    is_retryable_reflection_error (function): Classify an exception from the
        reflection function as a transient provider failure, including any
        spelling of a rate limit or a dropped, refused or failed provider
        connection.

Examples:
    Basic proposer usage with ADK reflection:

    ```python
    from gepa_adk.engine import (
        AsyncReflectiveMutationProposer,
        create_adk_reflection_fn,
    )

    reflection_fn = create_adk_reflection_fn(reflection_agent, executor)
    proposer = AsyncReflectiveMutationProposer(adk_reflection_fn=reflection_fn)
    result = await proposer.propose(
        candidate={"instruction": "Be helpful"},
        reflective_dataset={"instruction": [trials]},
        components_to_update=["instruction"],
    )
    ```

See Also:
    - [`gepa_adk.ports.proposer`][gepa_adk.ports.proposer]: Proposer protocol definition.
    - [`gepa_adk.engine.async_engine`][gepa_adk.engine.async_engine]: Evolution engine
      that uses proposers.
    - [`gepa_adk.engine.adk_reflection`][gepa_adk.engine.adk_reflection]: ADK-based
      reflection function factory.
    - [`ReflectionError`][gepa_adk.domain.exceptions.ReflectionError]: Wrapper for
      reflection failures; its ``retryable`` flag decides the single retry.

Notes:
    This module requires an ADK reflection function for proposing mutations.
    Use `create_adk_reflection_fn()` from `gepa_adk.engine.adk_reflection` to
    create a reflection function from an ADK LlmAgent. The optional
    ``max_trials`` and ``max_trial_chars`` caps bound the trials handed to
    the reflection function; module-level helpers select and truncate them,
    with the same truncation marker as the reflection tool call entries.
    An empty reflection response is retried once; a second empty response
    raises `EmptyProposalError`. An exception from the reflection function
    is wrapped in `ReflectionError`; a retryable one (quota, availability or
    connection failure) is retried once after a short backoff, and the
    ``proposer.error_retry`` warning logs the cause text cut to 500
    characters. The empty retry and the error retry share the same two
    attempts. Each reflection
    call that returns adds one row to the proposer's ``last_token_usage``
    rollup, unknown when the call reported no usage; each ``propose()``
    starts from a new zero rollup object built by a module helper.
"""

__all__ = [
    "AsyncReflectiveMutationProposer",
    "ProposalResult",
    "ReflectionFn",
    "ReflectiveDataset",
    "is_retryable_reflection_error",
]

import asyncio
import copy
import math
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

import structlog

from gepa_adk.domain.exceptions import (
    EmptyProposalError,
    EvolutionError,
    ReflectionError,
)
from gepa_adk.domain.models import TokenRollup
from gepa_adk.domain.trajectory import TokenUsage
from gepa_adk.utils.tool_call_trace import truncate_with_marker

logger = structlog.get_logger(__name__)

# Type aliases for cleaner signatures
ReflectiveDataset = Mapping[str, Sequence[Mapping[str, Any]]]
ProposalResult = dict[str, str] | None
ReflectionFn = Callable[
    [str, list[dict[str, Any]], str],
    Awaitable[tuple[str, str | None] | tuple[str, str | None, TokenUsage | None]],
]
"""Async callable for reflection.

Signature: (component_text: str, trials: list[dict], component_name: str)
    -> tuple[str, str | None] | tuple[str, str | None, TokenUsage | None]

Takes current component text, trials, and component name. Returns a tuple
of (proposed_component_text, reasoning), optionally followed by the call's
token usage. The reasoning is None when the model does not provide
thought/reasoning output; a missing or None usage means unknown.
"""


def _zero_usage() -> TokenRollup:
    """Build a new zero rollup for a fresh ``propose()`` call.

    Returns:
        A new zero rollup object. A new object on every call lets the engine
        tell a fresh ``last_token_usage`` from one it already consumed.
    """
    return TokenRollup(
        input_tokens=0, output_tokens=0, total_tokens=0, rows_counted=0, rows_unknown=0
    )


_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_RETRYABLE_MESSAGE = re.compile(
    r"\b(?:429|500|502|503|504)\b"
    r"|resource_exhausted|unavailable|deadline_exceeded"
    r"|rate[ _-]?limit|too many requests"
    r"|connection reset|connection aborted"
    r"|connection error|connection refused|cannot connect"
    r"|server disconnected|remote end closed"
    r"|internalservererror|apiconnectionerror",
    re.IGNORECASE,
)
_RETRYABLE_TYPE_NAMES = frozenset({"InternalServerError", "APIConnectionError"})

# Longest cause text logged by ``proposer.error_retry``; longer text is cut.
_ERROR_TEXT_MAX_CHARS = 500


def is_retryable_reflection_error(exc: BaseException) -> bool:
    """Classify an exception from the reflection function as transient.

    Args:
        exc: The exception the reflection function raised.

    Returns:
        True when the exception is a quota, availability or connection
        failure that a retry may clear; False for client, authentication
        and programming errors.

    Examples:
        ```python
        is_retryable_reflection_error(RuntimeError("503 UNAVAILABLE"))  # True
        is_retryable_reflection_error(ValueError("bad template"))  # False
        ```

    Notes:
        A ``ConnectionError`` or ``TimeoutError`` instance is retryable. So
        is an int ``code`` or ``status_code`` attribute of 429, 500, 502,
        503 or 504. Otherwise the message is matched case-insensitively
        for one of those statuses as a whole token, a provider status such
        as ``RESOURCE_EXHAUSTED``, ``UNAVAILABLE`` or ``DEADLINE_EXCEEDED``,
        rate-limit text in any spelling (``rate limit``, ``rate-limited``,
        ``ratelimit``, ``too many requests``), connection reset, aborted,
        refused or disconnected text, ``connection error`` or
        ``cannot connect``. An exception whose type name, or whose message,
        contains the LiteLLM and OpenAI SDK names ``InternalServerError``
        or ``APIConnectionError`` is retryable too, because the executor
        re-raises a wrapped provider error as a plain ``RuntimeError``
        carrying only that text. A 4xx message such as ``Error code: 400``
        stays fatal.
    """
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return True
    if type(exc).__name__ in _RETRYABLE_TYPE_NAMES:
        return True
    for attr in ("code", "status_code"):
        value = getattr(exc, attr, None)
        if (
            isinstance(value, int)
            and not isinstance(value, bool)
            and value in _RETRYABLE_STATUS_CODES
        ):
            return True
    return _RETRYABLE_MESSAGE.search(str(exc)) is not None


def _is_failing(trial: Mapping[str, Any]) -> bool:
    """Return whether a trial counts as failing for the trial cap.

    Args:
        trial: One trial record.

    Returns:
        True when the trial's ``feedback.score`` is below 1.0, or when the
        trial has no feedback mapping or no numeric score.
    """
    feedback = trial.get("feedback")
    if not isinstance(feedback, Mapping):
        return True
    score = feedback.get("score")
    if not isinstance(score, int | float):
        return True
    return score < 1.0


def _select_trials(
    trials: list[dict[str, Any]], max_trials: int
) -> list[dict[str, Any]]:
    """Keep at most ``max_trials`` trials, failing first, then passing.

    Args:
        trials: Trial records in batch order.
        max_trials: Maximum number of trials to keep.

    Returns:
        The kept trials: failing trials first, then passing trials, each in
        batch order. Failing trials take ``ceil(max_trials / 2)`` slots and
        passing trials the rest; when either group runs short the other one
        fills the remaining slots. When ``trials`` fits within the cap it is
        returned unchanged.
    """
    if len(trials) <= max_trials:
        return trials
    failing = [t for t in trials if _is_failing(t)]
    passing = [t for t in trials if not _is_failing(t)]
    n_failing = min(len(failing), math.ceil(max_trials / 2))
    n_passing = min(len(passing), max_trials - n_failing)
    n_failing = min(len(failing), max_trials - n_passing)
    return failing[:n_failing] + passing[:n_passing]


def _truncate_value(value: Any, max_chars: int, stats: list[int]) -> Any:
    """Return ``value`` with every long string cut to ``max_chars``.

    Args:
        value: A string, dict, list or other value from a trial.
        max_chars: Maximum length of any string value.
        stats: Two-item counter ``[truncated_fields, dropped_chars]``,
            updated in place.

    Returns:
        The value with long strings replaced by a prefix plus a
        ``…[truncated, N chars omitted]`` marker from
        ``truncate_with_marker``, shared with the reflection tool call
        entries. Dicts and lists are rebuilt; other values are returned
        as is.
    """
    if isinstance(value, str):
        if len(value) <= max_chars:
            return value
        omitted = len(value) - max_chars
        stats[0] += 1
        stats[1] += omitted
        return truncate_with_marker(value, max_chars)
    if isinstance(value, dict):
        return {k: _truncate_value(v, max_chars, stats) for k, v in value.items()}
    if isinstance(value, list):
        return [_truncate_value(v, max_chars, stats) for v in value]
    return value


def _truncate_trials(
    trials: list[dict[str, Any]], max_chars: int
) -> tuple[list[dict[str, Any]], int, int]:
    """Cut every long string inside each trial, working on deep copies.

    Args:
        trials: Trial records to truncate. They are not mutated.
        max_chars: Maximum length of any string value, at any depth.

    Returns:
        A tuple of the truncated trial copies, the number of truncated
        string fields and the total number of omitted characters.
    """
    stats = [0, 0]
    truncated = [_truncate_value(copy.deepcopy(t), max_chars, stats) for t in trials]
    return truncated, stats[0], stats[1]


class AsyncReflectiveMutationProposer:
    """Generates text mutations via LLM reflection.

    This proposer takes a candidate's current component texts and feedback
    data, then uses an ADK reflection function to generate improved versions.
    It handles empty datasets gracefully by returning None without making
    LLM calls, and retries an empty reflection response once before raising
    EmptyProposalError.

    Terminology:
        - component: Evolvable unit with name + text (the "gear" being tuned)
        - component_text: The text content of a component
        - trial: One record {input, output, feedback, trajectory}
        - trials: Collection of trial records for reflection
        - proposed_component_text: The improved text for the same component

    Attributes:
        adk_reflection_fn (ReflectionFn): ADK reflection function for proposing
            mutations. Created via `create_adk_reflection_fn()`.
        max_trials (int | None): Maximum trials per component handed to the
            reflection function, or None for no limit.
        max_trial_chars (int | None): Maximum length of any string value in
            a trial handed to the reflection function, or None for no limit.
        retry_backoff_seconds (float): Seconds to wait before retrying a
            retryable reflection error.
        last_reasoning (str | None): Most recent non-None reasoning from the
            last ``propose()`` call.
        last_token_usage (TokenRollup): Token usage of the reflection calls
            made by the last ``propose()`` call, one row per call that
            returned; a call that reported no usage is an unknown row and a
            call that raised is no row.

    Examples:
        Standard usage with ADK reflection agent:

        ```python
        from gepa_adk.engine import create_adk_reflection_fn

        reflection_fn = create_adk_reflection_fn(reflection_agent, executor)
        proposer = AsyncReflectiveMutationProposer(adk_reflection_fn=reflection_fn)
        result = await proposer.propose(
            candidate={"instruction": "Be helpful"},
            reflective_dataset={"instruction": [trials]},
            components_to_update=["instruction"],
        )
        ```

    Notes:
        ADK-based reflection via `adk_reflection_fn` is the only supported
        approach. Use `create_adk_reflection_fn()` from
        `gepa_adk.engine.adk_reflection` to create the reflection function.
    """

    def __init__(
        self,
        adk_reflection_fn: ReflectionFn,
        *,
        max_trials: int | None = None,
        max_trial_chars: int | None = None,
        retry_backoff_seconds: float = 2.0,
    ) -> None:
        """Initialize the mutation proposer.

        Args:
            adk_reflection_fn: Async callable for ADK-based reflection.
                Takes (component_text, trials, component_name) and returns
                (proposed_text, reasoning) tuple. Create with
                `create_adk_reflection_fn()` from
                `gepa_adk.engine.adk_reflection`.
            max_trials: Maximum trials per component handed to the
                reflection function. Failing trials take up to half the
                slots (rounded up), passing trials the rest. None sends
                every trial.
            max_trial_chars: Maximum length of any string value inside a
                trial handed to the reflection function. Longer strings are
                cut and marked. None leaves strings intact.
            retry_backoff_seconds: Seconds to wait before retrying a
                retryable reflection error. Zero retries immediately.

        Raises:
            ValueError: If adk_reflection_fn is None, or if
                retry_backoff_seconds is not a non-negative number.

        Examples:
            ```python
            from gepa_adk.engine import create_adk_reflection_fn

            reflection_fn = create_adk_reflection_fn(reflection_agent, executor)
            proposer = AsyncReflectiveMutationProposer(adk_reflection_fn=reflection_fn)
            ```

        Notes:
            Configuration validation happens immediately to fail fast rather
            than waiting until the first propose() call. After each
            ``propose()`` call, ``self.last_reasoning`` holds the most
            recent non-None reasoning string (or None) and
            ``self.last_token_usage`` the rollup of its reflection calls; it
            starts as a new zero rollup object. The backoff is validated
            here too.
        """
        if adk_reflection_fn is None:
            raise ValueError(
                "adk_reflection_fn is required. Use create_adk_reflection_fn() "
                "from gepa_adk.engine.adk_reflection to create one."
            )
        if (
            isinstance(retry_backoff_seconds, bool)
            or not isinstance(retry_backoff_seconds, (int, float))
            or not math.isfinite(retry_backoff_seconds)
            or retry_backoff_seconds < 0
        ):
            raise ValueError(
                "retry_backoff_seconds must be a non-negative number, got "
                f"{retry_backoff_seconds!r}."
            )

        self.adk_reflection_fn = adk_reflection_fn
        self.max_trials = max_trials
        self.max_trial_chars = max_trial_chars
        self.retry_backoff_seconds = retry_backoff_seconds
        self.last_reasoning: str | None = None
        self.last_token_usage: TokenRollup = _zero_usage()

        # Log proposer initialization
        logger.info("proposer_initialized", reflection_method="adk")

    async def propose(
        self,
        candidate: dict[str, str],
        reflective_dataset: ReflectiveDataset,
        components_to_update: list[str],
    ) -> ProposalResult:
        """Propose mutated component text via LLM reflection.

        Args:
            candidate (dict[str, str]): Current candidate component texts.
                Keys are component names, values are component text.
                Example: {"instruction": "Be helpful and concise"}
            reflective_dataset (ReflectiveDataset): Trials per component name.
                Each trial contains input, output, feedback, and optional
                trajectory.
                Example: {"instruction": [{
                    "input": "Hello",
                    "output": "Hi there!",
                    "feedback": {"score": 0.75, "feedback_text": "Could be more formal"},
                    "trajectory": {...}
                }]}
            components_to_update (list[str]): Component names to generate
                proposals for. Components missing from the candidate or the
                reflective dataset (or with empty trials) are silently
                skipped. Example: ["instruction"]

        Returns:
            ProposalResult: Dictionary mapping component names to proposed
                component text, or None if the reflective dataset is empty
                or has no entries for the requested components.

        Raises:
            EmptyProposalError: If ADK reflection returns an empty or
                whitespace-only response twice for the same component.
            ReflectionError: If the reflection function raises. A retryable
                error is raised after the retry fails too (``attempts=2``);
                a non-retryable one is raised at once (``attempts=1``).
            EvolutionError: If ADK reflection returns a non-string response.
                ``EvolutionError`` subclasses the reflection function
                raises, such as ``ReflectionTimeoutError`` and
                ``IncompleteProposalError``, propagate unwrapped and are not
                retried.

        Examples:
            ```python
            result = await proposer.propose(
                candidate={"instruction": "Be helpful"},
                reflective_dataset={
                    "instruction": [
                        {
                            "input": "I am the King",
                            "output": "Hey!",
                            "feedback": {"score": 0.3, "feedback_text": "Too casual"},
                            "trajectory": {...},
                        }
                    ]
                },
                components_to_update=["instruction"],
            )
            # result: {"instruction": "Greet users formally..."}
            ```

        Notes:
            Calls the reflection function directly with
            ``(component_text, trials, component_name)``. The function
            returns ``(proposed_text, reasoning)`` or
            ``(proposed_text, reasoning, token_usage)``; reasoning is stored
            in ``self.last_reasoning`` (last non-None value wins) and each
            call that returned adds one row to ``self.last_token_usage``,
            which is reset to a new zero rollup object at the start of the
            call. When
            ``max_trials`` or ``max_trial_chars`` is set, the trials are
            capped before the call and ``proposer.trials_capped`` is logged
            whenever a trial was dropped or a string truncated. An empty
            response is retried once (logged as ``proposer.empty_retry``);
            a second empty response raises EmptyProposalError, which the
            engine records as a skipped iteration. A retryable exception
            from the reflection function is retried once after
            ``retry_backoff_seconds`` (logged as ``proposer.error_retry``);
            the two retries share the same two attempts. Non-string
            responses raise EvolutionError.
        """
        # Reset reasoning and reflection usage at start of each propose() call
        self.last_reasoning = None
        self.last_token_usage = _zero_usage()

        # Early return for empty dataset (no LLM calls)
        if not reflective_dataset:
            return None

        proposals = {}

        for component in components_to_update:
            # Skip if component not in reflective_dataset or has empty feedback
            if component not in reflective_dataset:
                continue

            trials: list[dict[str, Any]] = [
                dict(t) for t in reflective_dataset[component]
            ]
            if not trials:
                continue

            # Skip component not in candidate
            if component not in candidate:
                continue

            component_text = candidate[component]
            trials = self._cap_trials(component, trials)

            logger.debug(
                "proposer.reflection_path",
                method="adk",
                component=component,
            )

            proposals[component] = await self._reflect_with_retry(
                component_text, trials, component
            )

        # Return None if no valid proposals generated
        if not proposals:
            return None

        return proposals

    def _cap_trials(
        self, component: str, trials: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Apply the trial-count and string-length caps for one component.

        Args:
            component: Component name, used in the log event.
            trials: Trial records in batch order. They are not mutated.

        Returns:
            The trials to hand to the reflection function.
        """
        total = len(trials)
        if self.max_trials is not None:
            trials = _select_trials(trials, self.max_trials)
        truncated_fields = dropped_chars = 0
        if self.max_trial_chars is not None:
            trials, truncated_fields, dropped_chars = _truncate_trials(
                trials, self.max_trial_chars
            )
        dropped_trials = total - len(trials)
        if dropped_trials or truncated_fields:
            logger.info(
                "proposer.trials_capped",
                component=component,
                kept=len(trials),
                dropped_trials=dropped_trials,
                truncated_fields=truncated_fields,
                dropped_chars=dropped_chars,
            )
        return trials

    async def _reflect_with_retry(
        self,
        component_text: str,
        trials: list[dict[str, Any]],
        component: str,
    ) -> str:
        """Call reflection, retrying once on an empty response or a transient error.

        Args:
            component_text (str): Current text of the component.
            trials (list[dict[str, Any]]): Trial records for reflection.
            component (str): Name of the component being evolved.

        Returns:
            The stripped, non-empty proposed component text.

        Raises:
            EmptyProposalError: If the last of the two attempts returns
                empty or whitespace-only text.
            ReflectionError: If the reflection function raises a
                non-retryable error on any attempt, or a retryable error on
                the second attempt.
            EvolutionError: Any other error from ``_reflect_once``
                propagates without a retry, including
                ``ReflectionTimeoutError`` and ``IncompleteProposalError``.

        Notes:
            The empty retry and the error retry share one budget of two
            attempts. A retryable error on the first attempt is logged as
            ``proposer.error_retry`` and followed by
            ``asyncio.sleep(retry_backoff_seconds)``. The logged ``error``
            text is cut to ``_ERROR_TEXT_MAX_CHARS`` characters plus a
            ``…[truncated, N chars omitted]`` marker.
        """
        for attempt in (1, 2):
            try:
                proposed = await self._reflect_once(
                    component_text, trials, component, attempt=attempt
                )
            except ReflectionError as error:
                if attempt == 2 or not error.retryable:  # noqa: PLR2004  # second and last attempt of the two-attempt budget
                    raise
                logger.warning(
                    "proposer.error_retry",
                    component=component,
                    error_type=type(error.cause).__name__,
                    error=_truncate_value(
                        str(error.cause), _ERROR_TEXT_MAX_CHARS, [0, 0]
                    ),
                    attempt=attempt,
                    backoff_seconds=self.retry_backoff_seconds,
                )
                await asyncio.sleep(self.retry_backoff_seconds)
                continue
            if proposed:
                return proposed
            if attempt == 1:
                logger.warning(
                    "proposer.empty_retry",
                    component=component,
                    attempt=attempt,
                )
        raise EmptyProposalError(component)

    async def _reflect_once(
        self,
        component_text: str,
        trials: list[dict[str, Any]],
        component: str,
        *,
        attempt: int = 1,
    ) -> str:
        """Call the reflection function once and validate its output type.

        Args:
            component_text: Current text of the component.
            trials: Trial records for reflection.
            component: Name of the component being evolved.
            attempt: One-based number of this reflection call, recorded on
                a raised ``ReflectionError``.

        Returns:
            The stripped proposed text, which may be empty.

        Raises:
            ReflectionError: If the reflection function raises anything
                other than an ``EvolutionError``; ``retryable`` comes from
                ``is_retryable_reflection_error``.
            EvolutionError: If the response is not a string, or if the
                reflection function raises an ``EvolutionError`` (passed
                through unwrapped), such as ``IncompleteProposalError`` for a
                truncated proposal.

        Notes:
            A call that returned adds one row to ``self.last_token_usage``:
            counted when its third element is a ``TokenUsage``, unknown for
            a 2-tuple or a None usage. A call that raised adds nothing.
        """
        try:
            result = await self.adk_reflection_fn(component_text, trials, component)
        except EvolutionError:
            raise
        except Exception as e:
            raise ReflectionError(
                component,
                cause=e,
                retryable=is_retryable_reflection_error(e),
                attempts=attempt,
            ) from e

        proposed_component_text, reasoning, *rest = result
        usage = rest[0] if rest else None
        self.last_token_usage = self.last_token_usage.combine(_call_usage(usage))

        # Store the last non-None reasoning
        if reasoning is not None:
            self.last_reasoning = reasoning

        if not isinstance(proposed_component_text, str):
            raise EvolutionError(
                "Reflection agent must return a string, got "
                f"{type(proposed_component_text).__name__}."
            )
        return proposed_component_text.strip()


def _call_usage(usage: object) -> TokenRollup:
    """Build the one-row rollup of a reflection call.

    Args:
        usage: The third element of the reflection result, if any.

    Returns:
        A counted row for a ``TokenUsage``, otherwise an unknown row.
    """
    if isinstance(usage, TokenUsage):
        return TokenRollup(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            total_tokens=usage.total_tokens,
            rows_counted=1,
            rows_unknown=0,
        )
    return TokenRollup(
        input_tokens=None,
        output_tokens=None,
        total_tokens=None,
        rows_counted=0,
        rows_unknown=1,
    )

"""Type aliases and configuration types for the domain layer.

This module defines semantic type aliases, configuration dataclasses,
and domain constants used throughout the gepa-adk domain models.
These types provide documentation and clarity without runtime overhead.

Attributes:
    Score (type): Type alias for normalized scores (typically [0.0, 1.0]).
    ComponentName (type): Type alias for component identifiers.
    QualifiedComponentName (type): NewType for dot-separated agent.component names.
    ComponentsMapping (type): Mapping of agent names to component name lists.
    ModelName (type): Type alias for model identifiers.
    ComponentSpec (class): Structured agent.component pair for multi-agent addressing.
    TrajectoryConfig (class): Configuration for trajectory extraction and for
        what the reflection model sees of tool calls.
    SchemaConstraints (class): Constraints for output schema evolution.
    ProposalResult (class): Result of a successful proposal operation.
    FrontierType (Enum): Supported frontier tracking strategies.
    StopReason (Enum): Why an evolution run terminated.
    OnIterationCallback (type): Callback invoked after each iteration record.
    ProposalValidator (type): Check run on each proposed component text.
    DEFAULT_SENSITIVE_KEYS (tuple): Default keys for trajectory redaction.
    REFLECTION_INSTRUCTION (str): Default reflection instruction template.
    MultiAgentCandidate (type): Mapping of qualified component names to their text.
    FrontierKey (type): Key type for frontier mappings across all frontier types.
    MergeAttempt (type): Merged candidate with its parent and ancestor indices, or None.
    AncestorLog (type): Parent and ancestor indices of an attempted merge.
    DEFAULT_COMPONENT_NAME (str): Component evolved when none is named
        (``instruction``).
    COMPONENT_INSTRUCTION (str): Name of the instruction component.
    COMPONENT_OUTPUT_SCHEMA (str): Name of the output schema component.
    COMPONENT_GENERATE_CONFIG (str): Name of the generate_content_config component.
    SESSION_STATE_KEYS (dict): Session state keys the reflection agent reads.

Examples:
    Using type aliases for clarity:

    ```python
    from gepa_adk.domain.types import Score, ComponentName

    score: Score = 0.85
    component: ComponentName = "instruction"
    ```

    Configuring trajectory extraction:

    ```python
    from gepa_adk.domain.types import TrajectoryConfig

    config = TrajectoryConfig(
        include_tool_calls=True,
        redact_sensitive=True,
        max_string_length=5000,
    )
    ```

See Also:
    - [`gepa_adk.domain.models`][gepa_adk.domain.models]: Domain models that use these types.
    - [`gepa_adk.ports.adapter`][gepa_adk.ports.adapter]:
      Protocol that references Score and ComponentName.

Notes:
    Type aliases are lightweight hints that improve code readability
    and IDE support. They do not enforce validation at runtime.
    Configuration types use frozen dataclasses for immutability.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, NewType, TypeAlias

if TYPE_CHECKING:
    from gepa_adk.domain.models import Candidate, IterationRecord

Score: TypeAlias = float  # noqa: UP040  # plain runtime alias; PEP 695 would make it a TypeAliasType
"""Normalized score, typically in [0.0, 1.0]."""

ComponentName: TypeAlias = str  # noqa: UP040  # plain runtime alias; PEP 695 would make it a TypeAliasType
"""Name of a candidate component (e.g., 'instruction', 'output_schema')."""

DEFAULT_COMPONENT_NAME: ComponentName = "instruction"
"""Default component name for single-component evolution.

This constant provides a single source of truth for the default component
name used when evolving a single component (typically an agent's instruction).
Use this constant instead of hardcoding 'instruction' throughout the codebase.
"""

COMPONENT_INSTRUCTION: ComponentName = "instruction"
"""Component name for agent instructions (same as DEFAULT_COMPONENT_NAME)."""

COMPONENT_OUTPUT_SCHEMA: ComponentName = "output_schema"
"""Component name for Pydantic output schema definitions."""

COMPONENT_GENERATE_CONFIG: ComponentName = "generate_content_config"
"""Component name for LLM generation configuration (temperature, top_p, etc.)."""

QualifiedComponentName = NewType("QualifiedComponentName", str)
"""Qualified component name for multi-agent addressing.

A distinct type (via NewType) that represents a dot-separated qualified name
in the format `{agent_name}.{component_name}`. Using NewType enables type
checkers (ty, mypy, pyright) to catch accidental mixing of plain strings
with qualified component names.

See ADR-012 for the design rationale.

Examples:
    ```python
    from gepa_adk.domain.types import QualifiedComponentName

    # Explicit construction (required by type checkers)
    name: QualifiedComponentName = QualifiedComponentName("generator.instruction")

    # Using with ComponentSpec (preferred)
    spec = ComponentSpec(agent="generator", component="instruction")
    name = spec.qualified  # Returns QualifiedComponentName
    ```

Notes:
    At runtime, QualifiedComponentName is just a str. The NewType wrapper
    only affects static type checking, not runtime behavior.
"""

ModelName: TypeAlias = str  # noqa: UP040  # plain runtime alias; PEP 695 would make it a TypeAliasType
"""Model identifier (e.g., 'ollama_chat/gpt-oss:20b', 'gemini-3.8-flash', 'gpt-4o')."""

ComponentsMapping: TypeAlias = dict[str, list[str]]  # noqa: UP040  # plain runtime alias; PEP 695 would make it a TypeAliasType
"""Mapping of agent names to component names for multi-agent evolution.

Maps each agent name to a list of component names that should be evolved
for that agent. This enables per-agent component configuration in multi-agent
evolution runs.

See ADR-012 for the addressing scheme rationale.

Examples:
    Configure different components per agent:

    ```python
    from gepa_adk.domain.types import ComponentsMapping

    components: ComponentsMapping = {
        "generator": ["instruction", "output_schema"],
        "refiner": ["instruction"],
        "critic": ["generate_content_config"],
    }
    ```

    Exclude an agent from evolution:

    ```python
    components: ComponentsMapping = {
        "generator": ["instruction"],
        "validator": [],  # Empty list = no evolution
    }
    ```

Notes:
    All agent names must exist in the agents dict.
    All component names must have registered handlers.
    Empty list excludes the agent from evolution.
"""


DEFAULT_SENSITIVE_KEYS: tuple[str, ...] = (
    "api_key",
    "token",
    "secret",
    "password",
    "credential",
    "authorization",
    "bearer",
)
"""Default keys treated as sensitive during trajectory redaction.

Used by ``TrajectoryConfig.sensitive_keys`` as the default value.
Pass ``sensitive_keys=()`` to disable key-based redaction.
"""


@dataclass(frozen=True, slots=True)
class TrajectoryConfig:
    """Configuration for trajectory extraction behavior.

    Controls which components are extracted from ADK event streams,
    whether sensitive data should be redacted, and whether large
    values should be truncated.

    Notes:
        All configuration fields are immutable after instantiation,
        ensuring consistent extraction behavior throughout evolution.

    Attributes:
        include_tool_calls (bool): Extract tool/function call records.
            Defaults to True.
        include_state_deltas (bool): Extract session state changes.
            Defaults to True.
        include_token_usage (bool): Extract LLM token consumption metrics.
            Defaults to True.
        redact_sensitive (bool): Apply sensitive data redaction during
            extraction. When True, fields matching sensitive_keys are
            replaced with "[REDACTED]" in the extracted trajectory. Defaults
            to True for secure-by-default behavior. When False, raw values
            stay in the trajectory, and ``reflection_trace="calls"`` still
            redacts them before they reach the reflection model.
        sensitive_keys (tuple[str, ...]): Field names to redact via exact
            match. Case-sensitive. Defaults to ``DEFAULT_SENSITIVE_KEYS``.
        max_string_length (int | None): Truncate strings longer than this
            with a marker indicating truncation. None disables truncation.
            Defaults to 10000 characters.
        reflection_trace (Literal["summary", "calls"]): What the reflection
            model sees of each trial's tool calls. ``"summary"`` sends the
            number of calls. ``"calls"`` sends tool arguments and results to
            the reflection model, as a list of ``{name, arguments, result}``
            entries in call order, and always redacts ``sensitive_keys``
            whatever ``redact_sensitive`` says. Defaults to ``"summary"``.

    Examples:
        Default configuration (secure, with truncation):

        ```python
        config = TrajectoryConfig()  # All features enabled, redaction ON
        ```

        Minimal configuration (tool calls only):

        ```python
        config = TrajectoryConfig(
            include_tool_calls=True,
            include_state_deltas=False,
            include_token_usage=False,
            redact_sensitive=False,
        )
        ```

        Custom sensitive keys (extends defaults):

        ```python
        config = TrajectoryConfig(
            sensitive_keys=DEFAULT_SENSITIVE_KEYS + ("ssn",),
            max_string_length=5000,  # Truncate DOM/screenshots earlier
        )
        ```

        Disable truncation (keep full values):

        ```python
        config = TrajectoryConfig(max_string_length=None)
        ```

    Notes:
        Redaction takes precedence over truncation. Sensitive values are
        replaced with "[REDACTED]" first, then truncation applies to the
        remaining (non-sensitive) strings.
    """

    include_tool_calls: bool = True
    include_state_deltas: bool = True
    include_token_usage: bool = True
    redact_sensitive: bool = True
    sensitive_keys: tuple[str, ...] = DEFAULT_SENSITIVE_KEYS
    max_string_length: int | None = 10000
    reflection_trace: Literal["summary", "calls"] = "summary"


@dataclass(frozen=True, slots=True)
class ComponentSpec:
    """Structured representation of an agent.component pair for multi-agent addressing.

    Provides type-safe construction and parsing of qualified component names
    in the format `{agent_name}.{component_name}`. Using a dataclass enables
    IDE autocomplete and type checker validation of field access.

    See ADR-012 for the design rationale.

    Attributes:
        agent (str): The agent name (must be a valid Python identifier).
        component (str): The component name (e.g., 'instruction', 'output_schema').

    Examples:
        Construction and qualified name access:

        ```python
        from gepa_adk.domain.types import ComponentSpec

        spec = ComponentSpec(agent="generator", component="instruction")
        print(spec.qualified)  # "generator.instruction"
        ```

        Parsing from qualified string:

        ```python
        spec = ComponentSpec.parse("critic.output_schema")
        print(spec.agent)  # "critic"
        print(spec.component)  # "output_schema"
        ```

        Using with candidates:

        ```python
        spec = ComponentSpec(agent="generator", component="instruction")
        candidate.components[spec.qualified] = "evolved instruction..."
        ```

    Notes:
        An immutable (frozen) dataclass that provides type-safe qualified name
        construction. The qualified property returns a QualifiedComponentName
        (NewType) for type safety with handlers.
    """

    agent: str
    component: str

    @property
    def qualified(self) -> QualifiedComponentName:
        """Return dot-separated qualified name.

        Returns:
            QualifiedComponentName: The qualified name in format 'agent.component'.

        Examples:
            ```python
            spec = ComponentSpec(agent="gen", component="instruction")
            name = spec.qualified  # QualifiedComponentName("gen.instruction")
            ```

        Notes:
            Output format follows ADR-012 dot-separated convention.
        """
        return QualifiedComponentName(f"{self.agent}.{self.component}")

    @classmethod
    def parse(cls, qualified: QualifiedComponentName | str) -> ComponentSpec:
        """Parse a qualified name into a ComponentSpec.

        Args:
            qualified: A dot-separated qualified name (e.g., 'generator.instruction').

        Returns:
            ComponentSpec: Parsed specification with agent and component fields.

        Raises:
            ValueError: If the qualified name does not contain a dot separator,
                or if agent or component is empty after parsing.

        Examples:
            ```python
            spec = ComponentSpec.parse("critic.output_schema")
            assert spec.agent == "critic"
            assert spec.component == "output_schema"
            ```

        Notes:
            Only the first dot is used as separator, allowing component names
            with dots (though this is not recommended).
        """
        name = str(qualified)
        if "." not in name:
            raise ValueError(
                f"Invalid qualified component name '{name}': "
                "expected format 'agent.component'"
            )
        agent, component = name.split(".", 1)
        if not agent or not component:
            raise ValueError(
                f"Invalid qualified component name '{name}': "
                "both agent and component must be non-empty"
            )
        return cls(agent=agent, component=component)

    def __str__(self) -> str:
        """Return the qualified name as a string."""
        return f"{self.agent}.{self.component}"


class FrontierType(str, Enum):  # noqa: UP042  # StrEnum would change str() of public members
    """Supported frontier tracking strategies for Pareto selection.

    Notes:
        ``INSTANCE`` tracks per-example scores, ``OBJECTIVE`` aggregated
        objective scores, ``HYBRID`` both, and ``CARTESIAN`` per-example
        objective scores. Members are ``str`` values, so they compare equal
        to and serialize as their plain strings (``"instance"`` and so on).

    Examples:
        ```python
        frontier_type = FrontierType.INSTANCE
        ```
    """

    INSTANCE = "instance"
    OBJECTIVE = "objective"
    HYBRID = "hybrid"
    CARTESIAN = "cartesian"


class StopReason(str, Enum):  # noqa: UP042  # StrEnum would change str() of public members
    """Why an evolution run terminated.

    Each value represents a distinct termination condition. The engine sets the
    appropriate value when building the final ``EvolutionResult``. Members are
    ``str`` values, so a serialized result stores them as plain strings.

    The engine sets ``KEYBOARD_INTERRUPT`` or ``CANCELLED`` when a run is
    interrupted or cancelled after the baseline is scored. ``TIMEOUT`` is
    reserved and not set by the engine yet.

    ``MAX_ITERATIONS`` means the iteration cap was reached. ``PATIENCE`` means
    early stopping fired because ``stagnation_counter`` reached ``patience``.

    ``ERROR`` marks the partial result the engine attaches to an
    ``EvolutionError`` in ``partial_result`` when it aborts a run after the
    baseline was scored.

    Examples:
        ```python
        reason = StopReason.MAX_ITERATIONS
        assert reason == "max_iterations"
        ```
    """

    COMPLETED = "completed"
    MAX_ITERATIONS = "max_iterations"
    PATIENCE = "patience"
    STOPPER_TRIGGERED = "stopper_triggered"
    KEYBOARD_INTERRUPT = "keyboard_interrupt"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    ERROR = "error"


# Multi-agent candidate: maps "{agent_name}.{component_name}" -> component value
MultiAgentCandidate: TypeAlias = dict[str, str]  # noqa: UP040  # plain runtime alias; PEP 695 would make it a TypeAliasType
"""Type alias for multi-agent candidate structure.

Maps qualified component names to their values using dot-separated format:
`{agent_name}.{component_name}` as the key.

See ADR-012 for the addressing scheme rationale.

Examples:
    Basic multi-agent candidate:

    ```python
    from gepa_adk.domain.types import MultiAgentCandidate, ComponentSpec

    # Using ComponentSpec for type-safe construction
    gen_inst = ComponentSpec(agent="generator", component="instruction")
    critic_schema = ComponentSpec(agent="critic", component="output_schema")

    candidate: MultiAgentCandidate = {
        gen_inst.qualified: "Generate Python code...",
        critic_schema.qualified: "Review code output schema...",
    }

    # Equivalent direct construction
    candidate: MultiAgentCandidate = {
        "generator.instruction": "Generate Python code...",
        "critic.output_schema": "Review code output schema...",
    }
    ```

Notes:
    This type alias is compatible with GEPA's `Candidate` type
    (dict[str, str]), enabling seamless integration with existing
    mutation proposers and evolution engine components.
"""

FrontierKey: TypeAlias = (  # noqa: UP040  # plain runtime alias; PEP 695 would make it a TypeAliasType
    int | str | tuple[str, int] | tuple[str, str] | tuple[str, int, str]
)
"""Key type for frontier mappings across all frontier types.

Key structure varies by frontier type:
- int: example_idx for INSTANCE
- str: objective_name for OBJECTIVE
- tuple[str, int]: ("val_id", example_idx) for HYBRID instance-level
- tuple[str, str]: ("objective", objective_name) for HYBRID objective-level
- tuple[str, int, str]: ("cartesian", example_idx, objective_name) for CARTESIAN

Examples:
    ```python
    from gepa_adk.domain.types import FrontierKey

    # INSTANCE frontier key
    instance_key: FrontierKey = 0  # example_idx

    # OBJECTIVE frontier key
    objective_key: FrontierKey = "accuracy"  # objective_name

    # HYBRID frontier key
    hybrid_key: FrontierKey = ("val_id", 0)  # (type_tag, example_idx)

    # CARTESIAN frontier key
    cartesian_key: FrontierKey = (
        "cartesian", 0, "accuracy"
    )  # (type_tag, example_idx, objective_name)
    ```
"""

MergeAttempt: TypeAlias = tuple["Candidate", int, int, int] | None  # noqa: UP040  # plain runtime alias; PEP 695 would make it a TypeAliasType
"""Type alias for merge attempt results.

Represents a successful merge attempt with the merged candidate and parent/ancestor indices,
or None if merge was not possible.

    Type:
        tuple[Candidate, int, int, int] | None: (merged_candidate, parent1_idx,
            parent2_idx, ancestor_idx) or None

Examples:
    ```python
    from gepa_adk.domain.types import MergeAttempt
    from gepa_adk.domain.models import Candidate

    # Successful merge
    attempt: MergeAttempt = (
        Candidate(components={"instruction": "..."}),
        5,  # parent1_idx
        8,  # parent2_idx
        2,  # ancestor_idx
    )

    # Failed merge
    failed: MergeAttempt = None
    ```

Notes:
    Type alias reserved for future merge reporting; currently unused but kept for
    parity with the merge-proposer design docs.
"""

AncestorLog: TypeAlias = tuple[int, int, int]  # noqa: UP040  # plain runtime alias; PEP 695 would make it a TypeAliasType
"""Type alias for tracking attempted merges.

Represents a merge attempt triplet that has been tried, preventing duplicate merges.

Type:
    tuple[int, int, int]: (parent1_idx, parent2_idx, ancestor_idx)

Examples:
    ```python
    from gepa_adk.domain.types import AncestorLog

    # Log of attempted merge
    log: AncestorLog = (5, 8, 2)  # (parent1_idx, parent2_idx, ancestor_idx)
    ```

Notes:
    Type alias used by MergeProposer to track which merge combinations have already been attempted,
    preventing redundant merge operations.
"""

OnIterationCallback: TypeAlias = Callable[  # noqa: UP040  # plain runtime alias; PEP 695 would make it a TypeAliasType
    ["IterationRecord", str | None], Awaitable[None] | None
]
"""Callback the engine invokes after each iteration record is appended.

Type:
    Callable[[IterationRecord, str | None], Awaitable[None] | None]: Receives
        the iteration's record and the id of the candidate it concerns
        (``None`` for an ``empty_proposal`` skip). May be sync or async.

Examples:
    ```python
    from gepa_adk.domain.types import OnIterationCallback


    def log_iteration(record, candidate_id):
        print(record.iteration_number, record.score, candidate_id)


    callback: OnIterationCallback = log_iteration
    ```

Notes:
    Set it as ``EvolutionConfig.on_iteration``. An awaitable return value is
    awaited before the loop continues; exceptions propagate out of ``run()``.
"""

ProposalValidator: TypeAlias = Callable[[str, str], str | None]  # noqa: UP040  # plain runtime alias; PEP 695 would make it a TypeAliasType
"""Check the engine runs on each proposed component text before evaluation.

Type:
    Callable[[str, str], str | None]: Receives the component name and the
        proposed text. Returns None to accept the proposal, or a short reason
        string to reject it.

Examples:
    ```python
    from gepa_adk.domain.types import ProposalValidator


    def require_placeholder(component, text):
        if "{question}" not in text:
            return "dropped the {question} placeholder"
        return None


    validator: ProposalValidator = require_placeholder
    ```

Notes:
    Set it as ``EvolutionConfig.proposal_validator``. A rejected proposal is
    recorded with ``skip_reason="proposal_rejected"`` and the reason, costs no
    evaluation and counts toward patience. Exceptions propagate out of
    ``run()``.
"""


@dataclass(frozen=True, slots=True)
class SchemaConstraints:
    """Constraints for output schema evolution.

    Controls which fields must be preserved during schema evolution,
    including field existence and type constraints. Used by the
    OutputSchemaHandler to validate proposed schema mutations.

    Attributes:
        required_fields (tuple[str, ...]): Field names that must exist
            in evolved schemas. Mutations removing these fields are rejected.
        preserve_types (dict[str, type | tuple[type, ...]]): Mapping of
            field names to allowed type(s). Mutations changing a field's
            type to an incompatible type are rejected.

    Examples:
        Preserve required fields only:

        ```python
        from gepa_adk.domain.types import SchemaConstraints

        constraints = SchemaConstraints(
            required_fields=("score", "feedback"),
        )
        ```

        Preserve required fields with type constraints:

        ```python
        constraints = SchemaConstraints(
            required_fields=("score",),
            preserve_types={
                "score": (float, int),  # Allow numeric types
                "order_id": str,  # Must stay string
            },
        )
        ```

    Notes:
        A frozen dataclass ensures immutability during evolution runs.
        Configuration is validated at evolution start.
    """

    required_fields: tuple[str, ...] = ()
    preserve_types: dict[str, type | tuple[type, ...]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ProposalResult:
    """Result of a successful proposal operation.

    Attributes:
        candidate (Candidate): The proposed candidate with components.
        parent_indices (list[int]): Indices of parent candidate(s) in ParetoState.
        tag (str): Type of proposal ("mutation" or "merge").
        metadata (dict[str, Any]): Additional proposal-specific metadata;
            an empty dict unless the proposer supplies one.

    Examples:
        Creating a mutation proposal result:

        ```python
        from gepa_adk.domain.types import ProposalResult
        from gepa_adk.domain.models import Candidate

        result = ProposalResult(
            candidate=Candidate(components={"instruction": "Be helpful"}),
            parent_indices=[5],
            tag="mutation",
        )
        ```

        Creating a merge proposal result:

        ```python
        result = ProposalResult(
            candidate=Candidate(components={"instruction": "..."}),
            parent_indices=[5, 8],
            tag="merge",
            metadata={"ancestor_idx": 2},
        )
        ```

    Notes:
        A frozen dataclass ensures immutability of proposal results.
        Parent indices must be valid indices into the ParetoState.candidates list.
    """

    candidate: Candidate  # Forward reference to avoid circular import
    parent_indices: list[int]
    tag: str
    metadata: dict[str, Any] = field(default_factory=dict)


# Session state schema keys for ADK reflection
SESSION_STATE_KEYS = {"component_text": str, "trials": str}
"""Expected keys and types in ADK session state for reflection.

The reflection agent accesses these keys via `{key}` template syntax
in its instruction. ADK's `inject_session_state()` automatically
substitutes placeholders with session state values.

Keys:
    component_text: The text content being evolved (str).
    trials: JSON-serialized list of trial records (str). Each trial
        contains {input, output, feedback, trajectory}.
"""

# Default reflection instruction with ADK template placeholders
REFLECTION_INSTRUCTION = """## Component Text to Improve
{component_text}

## Trials
{trials}

Propose an improved version of the component text based on the trials above.
Return ONLY the improved component text, nothing else."""
"""Default instruction template for reflection agents.

Uses ADK's native template substitution syntax (`{key}`) to inject
session state values. ADK automatically replaces these placeholders
with values from `session.state[key]` during instruction processing.

The template contains two placeholders:

- `{component_text}`: The current text being evolved (str)
- `{trials}`: JSON-serialized list of trial records (str)

The instruction is processed by ADK's `inject_session_state()` function
before being sent to the LLM.

Examples:
    Use the default instruction with a custom agent:

    ```python
    from google.adk.agents import LlmAgent
    from google.adk.models.lite_llm import LiteLlm
    from gepa_adk.domain.types import REFLECTION_INSTRUCTION

    agent = LlmAgent(
        name="reflector",
        model=LiteLlm(model="ollama_chat/gpt-oss:20b"),
        instruction=REFLECTION_INSTRUCTION,
    )
    ```

Notes:
    This replaces the previous workaround of embedding data in user
    messages via Python f-strings.
"""


__all__ = [  # noqa: RUF022  # grouped by kind under section comments
    # Type aliases
    "Score",
    "ComponentName",
    "QualifiedComponentName",
    "ComponentsMapping",
    "ModelName",
    "MultiAgentCandidate",
    "FrontierType",
    "StopReason",
    "FrontierKey",
    "MergeAttempt",
    "AncestorLog",
    # Dataclasses
    "TrajectoryConfig",
    "ComponentSpec",
    "ProposalResult",
    "SchemaConstraints",
    # Constants
    "DEFAULT_SENSITIVE_KEYS",
    "DEFAULT_COMPONENT_NAME",
    "COMPONENT_INSTRUCTION",
    "COMPONENT_OUTPUT_SCHEMA",
    "COMPONENT_GENERATE_CONFIG",
    "REFLECTION_INSTRUCTION",
    "SESSION_STATE_KEYS",
]

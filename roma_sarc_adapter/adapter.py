"""
ROMA-SARC Adapter — Core Governance Adapter.

Wraps ROMA's RecursiveSolver execution path in SARC's GovernedAgentLoop.
Every module step (Atomizer→Planner→Executor→Aggregator±Verifier) passes
through SARC's four enforcement sites.

Integration points:
  - RomaActionExecutor: Implements SARC's ActionExecutor protocol, maps
    ROMA module invocations to governed actions.
  - RomaGovernedAdapter: High-level wrapper that intercepts ROMA's
    module execution pipeline and routes through SARC governance.

Chain-of-custody (ROMA Issue #92):
  - Each recursive delegation level becomes a TraceTree child node.
  - Parent constraints propagate to child agents via TraceTree.propagate_constraints.
  - Violations are attributed to the specific agent in the delegation chain.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

from sarc import (
    AgentAction,
    AuditChecker,
    ConstraintRegistry,
    ConstraintSpec,
    GovernedAgentLoop,
    StepResult,
    TraceTree,
)
from sarc.agent_loop import ActionExecutor


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

@dataclass
class RomaGovernanceConfig:
    """Configuration for ROMA-SARC governance integration.

    Attributes:
        enable_delegation_constraints: Enforce constraints on agent-to-agent delegation.
        enable_tool_access_control: Enforce tool access governance.
        enable_token_budget: Enforce token budget limits.
        enable_recursion_depth: Enforce recursion depth limits via SARC.
        max_recursion_depth: Maximum allowed recursion depth (hard constraint).
        token_budget_ceiling: Maximum total token budget (hard constraint).
        token_budget_threshold: Per-step soft token threshold.
        allowed_tool_prefixes: Tool name prefixes that are allowed by default.
        delegate_constraints_to_children: Whether parent constraints propagate to child agents.
        audit_on_every_step: Record every step in the audit checker.
        raise_on_block: Raise RuntimeError when an action is blocked (vs. returning None).
    """
    enable_delegation_constraints: bool = True
    enable_tool_access_control: bool = True
    enable_token_budget: bool = True
    enable_recursion_depth: bool = True
    max_recursion_depth: int = 3
    token_budget_ceiling: float = 100_000.0
    token_budget_threshold: float = 5_000.0
    allowed_tool_prefixes: list[str] = field(default_factory=lambda: [
        "ArtifactToolkit", "Calculator", "WebSearch", "FileTool",
    ])
    delegate_constraints_to_children: bool = True
    audit_on_every_step: bool = True
    raise_on_block: bool = False


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------

@dataclass
class RomaGovernanceStats:
    """Governance statistics for a ROMA run."""
    total_module_steps: int = 0
    allowed: int = 0
    blocked: int = 0
    throttled: int = 0
    escalated: int = 0
    delegation_levels: int = 0
    trace_nodes: int = 0
    trace_violations: int = 0
    governance_overhead_ms: float = 0.0
    zero_hard_violations: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_module_steps": self.total_module_steps,
            "allowed": self.allowed,
            "blocked": self.blocked,
            "throttled": self.throttled,
            "escalated": self.escalated,
            "delegation_levels": self.delegation_levels,
            "trace_nodes": self.trace_nodes,
            "trace_violations": self.trace_violations,
            "governance_overhead_ms": round(self.governance_overhead_ms, 2),
            "zero_hard_violations": self.zero_hard_violations,
        }


# ---------------------------------------------------------------------------
# ROMA Action Executor — bridges ROMA module execution to SARC
# ---------------------------------------------------------------------------

class RomaActionExecutor:
    """Implements SARC's ActionExecutor protocol for ROMA module execution.

    Maps ROMA's module pipeline (Atomizer→Planner→Executor→Aggregator→Verifier)
    into SARC-governed actions. Each module step becomes an SARC action that
    passes through all four enforcement sites.

    The executor does NOT actually invoke ROMA modules (that would require
    importing roma_dspy). Instead, it accepts a callback that performs the
    actual module invocation. This makes the adapter testable without
    ROMA installed.

    Usage:
        executor = RomaActionExecutor(module_callback=my_module_fn)
        result = executor("execute_task", {"task": "...", "tools": [...]})
    """

    def __init__(
        self,
        module_callback: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        token_counter: Callable[[], int] | None = None,
    ) -> None:
        """Initialize the executor.

        Args:
            module_callback: Function that executes a ROMA module step.
                Signature: (action: str, params: dict) -> dict
                Returns outcome dict with at least {"status": str}.
            token_counter: Optional function that returns current token usage.
        """
        self._callback = module_callback or self._noop_callback
        self._token_counter = token_counter

    def __call__(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """Execute a ROMA module action through SARC governance.

        Args:
            action: ROMA action type (e.g., "atomize", "plan", "execute",
                "aggregate", "verify", "delegate").
            params: Action parameters (task description, tools, depth, etc.).

        Returns:
            Outcome dict with status and any module-specific results.
        """
        result = self._callback(action, params)

        # Inject token count if counter is available
        if self._token_counter:
            result["_token_count"] = self._token_counter()

        return result

    @staticmethod
    def _noop_callback(action: str, params: dict[str, Any]) -> dict[str, Any]:
        """Default no-op callback for testing without ROMA."""
        return {
            "status": "noop",
            "action": action,
            "result": f"Simulated {action}",
        }


# ---------------------------------------------------------------------------
# ROMA Governed Adapter — the main integration point
# ---------------------------------------------------------------------------

class RomaGovernedAdapter:
    """High-level adapter that integrates SARC governance with ROMA.

    This is the primary integration point. It wraps ROMA's module execution
    pipeline in SARC's GovernedAgentLoop, providing:

    1. **Pre-action gating**: Every module step is checked against constraints
       before execution (e.g., tool access, recursion depth, token budget).
    2. **Action-time monitoring**: Tracks cumulative resource usage during
       execution (token budgets, action counts).
    3. **Post-action auditing**: Validates module outputs against governance
       constraints (result integrity, tool usage compliance).
    4. **Chain-of-custody tracing**: Every delegation in ROMA's recursive
       hierarchy is recorded in SARC's TraceTree with full attribution.

    This directly addresses ROMA Issue #92: governance layer for meta-agent
    orchestration with chain-of-custody tracking when agents delegate to agents.

    Usage:
        # Build constraints and registry
        from roma_sarc_adapter.constraints import build_default_roma_constraints
        config = RomaGovernanceConfig(max_recursion_depth=3)
        registry = build_default_roma_constraints(config)

        # Create adapter
        adapter = RomaGovernedAdapter(
            registry=registry,
            config=config,
            module_callback=roma_module_fn,
        )

        # Govern a module step
        result = adapter.govern_step("execute", {
            "task": "Analyze data",
            "tools": ["WebSearch"],
            "depth": 0,
        })

        # Delegate to a child agent (chain of custody)
        child_result = adapter.delegate(
            parent_action="execute",
            child_agent_id="sub_agent_1",
            child_action="execute",
            child_params={"task": "Search for data", "depth": 1},
        )

        # Get statistics and trace
        stats = adapter.get_stats()
        trace = adapter.get_trace_dict()
    """

    def __init__(
        self,
        registry: ConstraintRegistry,
        config: RomaGovernanceConfig | None = None,
        module_callback: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        token_counter: Callable[[], int] | None = None,
        trace: TraceTree | None = None,
        agent_id: str = "roma_root",
    ) -> None:
        """Initialize the ROMA-SARC governance adapter.

        Args:
            registry: SARC ConstraintRegistry with ROMA-specific constraints.
            config: Governance configuration (uses defaults if None).
            module_callback: Function that executes ROMA module steps.
            token_counter: Optional function returning current token usage.
            trace: Optional shared TraceTree for multi-agent scenarios.
            agent_id: Agent identifier for trace attribution.
        """
        self.config = config or RomaGovernanceConfig()
        self.agent_id = agent_id

        # Build the action executor
        executor = RomaActionExecutor(
            module_callback=module_callback,
            token_counter=token_counter,
        )

        # Create the SARC governed loop
        self.loop = GovernedAgentLoop(
            registry=registry,
            executor=executor,
            agent_id=agent_id,
            trace=trace,
        )

        # Audit checker for collecting statistics
        self._audit = AuditChecker()

        # Timing
        self._governance_time_ns: int = 0

    def govern_step(
        self,
        action: str,
        params: dict[str, Any],
        agent_id: str | None = None,
    ) -> StepResult:
        """Govern a single ROMA module step through SARC.

        This is the core method. Every ROMA module invocation should pass
        through here before actual execution.

        Args:
            action: ROMA module action (atomize, plan, execute, aggregate,
                verify, delegate).
            params: Action parameters.
            agent_id: Override agent ID for this step (useful for delegation).

        Returns:
            StepResult with governance decision, constraint results, and outcome.

        Raises:
            RuntimeError: If the action was blocked and config.raise_on_block=True.
        """
        start = time.perf_counter_ns()

        agent = agent_id or self.agent_id
        roma_action = AgentAction(
            action=action,
            params=params,
            agent_id=agent,
        )

        # Run through the full SARC governance loop
        result = self.loop.step(roma_action)

        # Record in audit
        if self.config.audit_on_every_step:
            self._audit.record(result)

        # Track timing
        elapsed = time.perf_counter_ns() - start
        self._governance_time_ns += elapsed

        # Optionally raise on block
        if self.config.raise_on_block and not result.executed:
            if result.gated.decision.value == "block":
                raise RuntimeError(
                    f"SARC governance blocked action '{action}' for agent "
                    f"'{agent}': {result.gated.reason}"
                )

        return result

    def delegate(
        self,
        parent_action: str,
        child_agent_id: str,
        child_action: str,
        child_params: dict[str, Any],
    ) -> StepResult:
        """Delegate an action to a child agent with chain-of-custody tracking.

        This is the key method for ROMA Issue #92. When a ROMA agent delegates
        to a sub-agent (recursive decomposition), this method:

        1. Records the delegation in the trace tree with parent→child lineage.
        2. Propagates the parent's constraints to the child agent.
        3. Executes the child action through the same governance loop.
        4. Attributes any violations to the specific agent in the chain.

        Args:
            parent_action: The parent agent's action that triggered delegation.
            child_agent_id: Unique identifier for the child agent.
            child_action: The action the child agent will perform.
            child_params: Parameters for the child action.

        Returns:
            StepResult for the child agent's governed action.
        """
        # Propagate parent constraints to child
        if self.config.delegate_constraints_to_children:
            all_constraints = self.loop.registry.all_constraints()
            self.loop.trace.propagate_constraints(
                parent_agent=self.agent_id,
                child_agent=child_agent_id,
                constraints=all_constraints,
            )

        # Add delegation metadata to child params
        child_params["_delegated_from"] = self.agent_id
        child_params["_delegation_action"] = parent_action
        child_params["_delegation_depth"] = child_params.get("depth", 0)

        return self.govern_step(
            action=child_action,
            params=child_params,
            agent_id=child_agent_id,
        )

    def govern_pipeline(
        self,
        pipeline: list[tuple[str, dict[str, Any]]],
    ) -> list[StepResult]:
        """Govern a full ROMA pipeline (Atomizer→Planner→Executor→Aggregator).

        Args:
            pipeline: List of (action, params) tuples representing the
                ROMA module execution order.

        Returns:
            List of StepResults for each pipeline step.
        """
        results = []
        for action, params in pipeline:
            result = self.govern_step(action, params)
            results.append(result)
            if not result.executed:
                # Pipeline stops on block
                break
        return results

    def get_stats(self) -> RomaGovernanceStats:
        """Get governance statistics for this adapter run."""
        loop_stats = self.loop.stats
        audit_stats = self._audit.compute_stats()

        return RomaGovernanceStats(
            total_module_steps=loop_stats["steps"],
            allowed=loop_stats["steps"] - loop_stats["blocked"] - loop_stats["throttled"],
            blocked=loop_stats["blocked"],
            throttled=loop_stats["throttled"],
            escalated=loop_stats["escalated"],
            delegation_levels=len(self.loop.trace._agent_constraints),
            trace_nodes=self.loop.trace.node_count(),
            trace_violations=self.loop.trace.violation_count(),
            governance_overhead_ms=self._governance_time_ns / 1_000_000,
            zero_hard_violations=audit_stats.zero_hard_violations,
        )

    def get_trace_dict(self) -> dict[str, Any]:
        """Serialize the full trace tree for audit/inspection."""
        return self.loop.trace.to_dict()

    def get_violations(self) -> list[dict[str, Any]]:
        """Get all constraint violations with full attribution."""
        return self.loop.trace.get_violations()

    def get_audit_stats(self) -> dict[str, Any]:
        """Get detailed audit statistics."""
        return self._audit.compute_stats().to_dict()

    def reset(self) -> None:
        """Reset governance state for a new execution session."""
        self._audit.clear()
        self._governance_time_ns = 0
        self.loop.monitor.reset()

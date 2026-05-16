"""
ROMA-SARC Constraint Library — ROMA-specific governance constraints.

Provides pre-built constraints for the most common ROMA governance concerns:

1. **RomaRecursionDepthConstraint**: Prevents runaway recursive decomposition.
   Maps ROMA's max_depth to a SARC hard constraint at the pre-action gate.

2. **RomaDelegationConstraint**: Controls which agents can delegate to which
   other agents, and at what depth. Chain-of-custody governance.

3. **RomaToolAccessConstraint**: Governs which tools ROMA modules can access.
   Maps ROMA's toolkit system to SARC enforcement.

4. **RomaTokenBudgetConstraint**: Tracks cumulative token usage against
   budget limits. Prevents cost overruns in recursive decomposition.

These constraints can be combined with custom constraints for complete
governance coverage.
"""

from __future__ import annotations

from typing import Any

from sarc import (
    ConstraintClass,
    ConstraintRegistry,
    ConstraintSource,
    OperatingPoint,
    ResponseProtocol,
    VerificationPoint,
)
from .adapter import RomaGovernanceConfig


# ---------------------------------------------------------------------------
# Recursion Depth Constraint
# ---------------------------------------------------------------------------

def _make_recursion_depth_predicate(max_depth: int):
    """Create predicate for recursion depth enforcement."""
    def predicate(context: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        params = context.get("_action_params", {})
        depth = params.get("depth", 0)
        delegation_depth = params.get("_delegation_depth", 0)
        effective_depth = max(depth, delegation_depth)

        # Also check if this is a delegation action
        action = context.get("_action", "")
        if action == "delegate":
            effective_depth = delegation_depth + 1

        satisfied = effective_depth < max_depth
        return satisfied, {
            "depth": effective_depth,
            "max_depth": max_depth,
            "action": action,
        }
    return predicate


def RomaRecursionDepthConstraint(
    max_depth: int = 3,
) -> dict:
    """Build a SARC ConstraintSpec for ROMA recursion depth.

    Prevents runaway recursive decomposition by capping the number of
    nesting levels. This maps directly to ROMA's max_depth configuration
    but enforces it through SARC's structural guarantee.

    Args:
        max_depth: Maximum allowed recursion depth.

    Returns:
        Dict with 'spec' and 'description' keys.
    """
    return {
        "spec": {
            "name": "roma_recursion_depth",
            "description": (
                f"Prevent recursive decomposition beyond depth {max_depth}. "
                "ROMA's hierarchical agent structure should not recurse deeper "
                "than this limit to maintain governance oversight."
            ),
            "source": ConstraintSource.ORGANIZATIONAL,
            "constraint_class": ConstraintClass.HARD,
            "predicate": _make_recursion_depth_predicate(max_depth),
            "verification_point": VerificationPoint.PRE_ACTION,
            "response_protocol": ResponseProtocol.BLOCK,
        },
        "description": f"Hard constraint: recursion depth < {max_depth}",
    }


# ---------------------------------------------------------------------------
# Delegation Constraint
# ---------------------------------------------------------------------------

def _make_delegation_predicate(
    allowed_delegates: dict[str, list[str]] | None = None,
    max_children: int = 5,
):
    """Create predicate for agent delegation control.

    Args:
        allowed_delegates: Map of parent_agent_id -> list of allowed child types.
            None means all delegations are allowed.
        max_children: Maximum number of children a single parent can spawn.
    """
    def predicate(context: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        action = context.get("_action", "")
        params = context.get("_action_params", {})

        # Only enforce on delegation actions
        if action != "delegate":
            return True, {"action": action, "enforced": False}

        parent = context.get("_agent_id", "unknown")
        child_agent = params.get("_child_agent_type", "unknown")

        # Check delegation whitelist
        if allowed_delegates is not None:
            allowed = allowed_delegates.get(parent, [])
            if allowed and child_agent not in allowed:
                return False, {
                    "parent": parent,
                    "child_agent": child_agent,
                    "allowed": allowed,
                    "reason": "child_agent_type not in allowed list",
                }

        # Check max children
        # Use cumulative tracking from action monitor
        cumulative = context.get("_cumulative", {})
        child_count = cumulative.get("delegation_count", 0)
        if child_count >= max_children:
            return False, {
                "parent": parent,
                "child_count": child_count,
                "max_children": max_children,
                "reason": "max_children exceeded",
            }

        return True, {
            "parent": parent,
            "child_agent": child_agent,
            "child_count": child_count,
            "max_children": max_children,
        }
    return predicate


def RomaDelegationConstraint(
    allowed_delegates: dict[str, list[str]] | None = None,
    max_children: int = 5,
) -> dict:
    """Build a SARC ConstraintSpec for ROMA agent delegation control.

    Controls the chain-of-custody when ROMA agents delegate to sub-agents.
    This directly addresses ROMA Issue #92 by ensuring:
    - Only authorized delegation chains are allowed
    - Maximum fan-out is bounded
    - Every delegation is traceable in the audit log

    Args:
        allowed_delegates: Map of parent -> allowed child agent types.
            None means all delegations allowed (governed by max_children).
        max_children: Maximum sub-agents a parent can spawn.

    Returns:
        Dict with 'spec' and 'description' keys.
    """
    return {
        "spec": {
            "name": "roma_delegation_control",
            "description": (
                "Govern agent-to-agent delegation in ROMA's recursive "
                "decomposition. Ensures authorized delegation chains, "
                "bounded fan-out, and full traceability (Issue #92)."
            ),
            "source": ConstraintSource.ORGANIZATIONAL,
            "constraint_class": ConstraintClass.HARD,
            "predicate": _make_delegation_predicate(
                allowed_delegates, max_children
            ),
            "verification_point": VerificationPoint.PRE_ACTION,
            "response_protocol": ResponseProtocol.BLOCK,
        },
        "description": (
            f"Hard constraint: delegation control "
            f"(max_children={max_children})"
        ),
    }


# ---------------------------------------------------------------------------
# Tool Access Constraint
# ---------------------------------------------------------------------------

def _make_tool_access_predicate(
    allowed_prefixes: list[str],
    blocked_tools: list[str] | None = None,
):
    """Create predicate for tool access governance."""
    blocked = set(blocked_tools or [])

    def predicate(context: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        action = context.get("_action", "")
        params = context.get("_action_params", {})

        # Only enforce on execute actions (where tools are used)
        if action != "execute":
            return True, {"action": action, "enforced": False}

        tools = params.get("tools", [])
        if not tools:
            return True, {"action": action, "tools": [], "enforced": True}

        violations = []
        for tool in tools:
            # Check blocked list
            if tool in blocked:
                violations.append(f"blocked: {tool}")
                continue

            # Check allowed prefixes
            if allowed_prefixes:
                allowed = any(
                    tool.startswith(prefix) for prefix in allowed_prefixes
                )
                if not allowed:
                    violations.append(f"unauthorized: {tool}")

        satisfied = len(violations) == 0
        return satisfied, {
            "tools_requested": tools,
            "violations": violations,
            "allowed_prefixes": allowed_prefixes,
        }
    return predicate


def RomaToolAccessConstraint(
    allowed_prefixes: list[str] | None = None,
    blocked_tools: list[str] | None = None,
) -> dict:
    """Build a SARC ConstraintSpec for ROMA tool access governance.

    Controls which tools ROMA's Executor module can invoke. This maps
    ROMA's ToolkitManager to SARC's pre-action gate.

    Args:
        allowed_prefixes: Tool name prefixes that are allowed.
            Empty/None means all tools allowed.
        blocked_tools: Explicitly blocked tool names.

    Returns:
        Dict with 'spec' and 'description' keys.
    """
    return {
        "spec": {
            "name": "roma_tool_access",
            "description": (
                "Govern which tools ROMA's Executor module can access. "
                "Maps ROMA ToolkitManager permissions to SARC enforcement. "
                "Blocked tools are rejected at pre-action gate."
            ),
            "source": ConstraintSource.OPERATIONAL,
            "constraint_class": ConstraintClass.HARD,
            "predicate": _make_tool_access_predicate(
                allowed_prefixes or [], blocked_tools
            ),
            "verification_point": VerificationPoint.PRE_ACTION,
            "response_protocol": ResponseProtocol.BLOCK,
        },
        "description": (
            f"Hard constraint: tool access control "
            f"(allowed={allowed_prefixes or 'ALL'}, "
            f"blocked={blocked_tools or 'NONE'})"
        ),
    }


# ---------------------------------------------------------------------------
# Token Budget Constraint
# ---------------------------------------------------------------------------

def _make_token_budget_predicate(ceiling: float, threshold: float):
    """Create predicate for token budget enforcement."""
    def predicate(context: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        params = context.get("_action_params", {})
        estimated_tokens = params.get("estimated_tokens", 0)
        cumulative = context.get("_cumulative", {}).get("token_count", 0)

        total_after = cumulative + estimated_tokens
        within_ceiling = total_after <= ceiling
        within_threshold = estimated_tokens <= threshold

        # Hard constraint: must stay within ceiling
        # Soft constraint: should stay within per-step threshold
        return within_ceiling, {
            "estimated_tokens": estimated_tokens,
            "cumulative_tokens": cumulative,
            "total_after": total_after,
            "ceiling": ceiling,
            "threshold": threshold,
            "within_threshold": within_threshold,
        }
    return predicate


def RomaTokenBudgetConstraint(
    ceiling: float = 100_000.0,
    threshold: float = 5_000.0,
) -> dict:
    """Build SARC ConstraintSpecs for ROMA token budget governance.

    Creates two constraints:
    - Hard: Total token budget must not exceed ceiling.
    - Soft: Per-step token usage should stay within threshold.

    This prevents cost overruns in recursive decomposition where each
    level consumes tokens. Particularly important for ROMA's hierarchical
    structure where a single solve() call can trigger many module invocations.

    Args:
        ceiling: Maximum total token budget (hard constraint).
        threshold: Per-step token threshold (soft constraint).

    Returns:
        Dict with 'hard_spec', 'soft_spec', and 'description' keys.
    """
    hard_spec = {
        "name": "roma_token_budget_hard",
        "description": (
            f"Total token budget must not exceed {ceiling:.0f} tokens. "
            "Prevents cost overruns in recursive decomposition."
        ),
        "source": ConstraintSource.ORGANIZATIONAL,
        "constraint_class": ConstraintClass.HARD,
        "predicate": _make_token_budget_predicate(ceiling, threshold),
        "verification_point": VerificationPoint.PRE_ACTION,
        "response_protocol": ResponseProtocol.BLOCK,
    }

    soft_spec = {
        "name": "roma_token_budget_soft",
        "description": (
            f"Per-step token usage should stay within {threshold:.0f} tokens. "
            "Soft guidance for cost efficiency in recursive decomposition."
        ),
        "source": ConstraintSource.ORGANIZATIONAL,
        "constraint_class": ConstraintClass.SOFT,
        "predicate": lambda ctx: (
            ctx.get("_action_params", {}).get("estimated_tokens", 0) <= threshold,
            {
                "estimated_tokens": ctx.get("_action_params", {}).get("estimated_tokens", 0),
                "threshold": threshold,
            },
        ),
        "verification_point": VerificationPoint.PRE_ACTION,
        "response_protocol": ResponseProtocol.THROTTLE,
        "operating_point": OperatingPoint(threshold=threshold),
    }

    return {
        "hard_spec": hard_spec,
        "soft_spec": soft_spec,
        "description": (
            f"Token budget: ceiling={ceiling:.0f}, threshold={threshold:.0f}"
        ),
    }


# ---------------------------------------------------------------------------
# Builder — assemble all constraints for a given config
# ---------------------------------------------------------------------------

def build_default_roma_constraints(
    config: RomaGovernanceConfig | None = None,
) -> ConstraintRegistry:
    """Build a ConstraintRegistry with all default ROMA constraints.

    This is the one-stop shop for getting a fully configured SARC
    ConstraintRegistry for ROMA governance.

    Args:
        config: RomaGovernanceConfig. Uses defaults if None.

    Returns:
        ConstraintRegistry populated with ROMA-specific constraints.
    """
    from sarc import ConstraintSpec

    config = config or RomaGovernanceConfig()
    registry = ConstraintRegistry()

    # 1. Recursion depth
    if config.enable_recursion_depth:
        depth_constraint = RomaRecursionDepthConstraint(
            max_depth=config.max_recursion_depth,
        )
        registry.register(ConstraintSpec(**depth_constraint["spec"]))

    # 2. Delegation control
    if config.enable_delegation_constraints:
        delegation_constraint = RomaDelegationConstraint()
        registry.register(ConstraintSpec(**delegation_constraint["spec"]))

    # 3. Tool access
    if config.enable_tool_access_control:
        tool_constraint = RomaToolAccessConstraint(
            allowed_prefixes=config.allowed_tool_prefixes,
        )
        registry.register(ConstraintSpec(**tool_constraint["spec"]))

    # 4. Token budget (hard + soft)
    if config.enable_token_budget:
        token_constraints = RomaTokenBudgetConstraint(
            ceiling=config.token_budget_ceiling,
            threshold=config.token_budget_threshold,
        )
        registry.register(ConstraintSpec(**token_constraints["hard_spec"]))
        registry.register(ConstraintSpec(**token_constraints["soft_spec"]))

    return registry

"""
ROMA-SARC Trace Bridge — ROMA DAG ↔ SARC TraceTree interop.

Bridges ROMA's TaskDAG execution model with SARC's TraceTree for unified
chain-of-custody tracking. Provides:

1. RomaTraceBridge: Converts ROMA DAG events into SARC trace nodes,
   maintaining the parent-child delegation hierarchy.

2. RomaTraceReporter: Generates human-readable chain-of-custody reports
   from the combined trace, suitable for compliance review.

This enables ROMA Issue #92's requirement for "chain-of-custody tracking
when agents delegate to agents" by unifying ROMA's DAG execution model
with SARC's attribution-preserving trace trees.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from sarc import TraceTree, TraceNode


# ---------------------------------------------------------------------------
# ROMA DAG event model (mirrors ROMA's ExecutionEventType)
# ---------------------------------------------------------------------------

@dataclass
class RomaDAGEvent:
    """A simplified ROMA DAG execution event for trace bridging.

    In production, this would be constructed from ROMA's actual DAG events.
    For adapter testing, these can be constructed manually.
    """
    event_type: str  # "task_created", "task_completed", "task_failed", "module_invoked"
    task_id: str
    agent_id: str = ""
    action: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    parent_task_id: str | None = None
    depth: int = 0
    module_name: str = ""  # atomizer, planner, executor, aggregator, verifier
    timestamp: float = field(default_factory=time.time)


# ---------------------------------------------------------------------------
# Trace Bridge
# ---------------------------------------------------------------------------

class RomaTraceBridge:
    """Bridges ROMA DAG events into SARC TraceTree nodes.

    Maintains a mapping between ROMA task IDs and SARC trace node IDs,
    enabling cross-reference between ROMA's DAG and SARC's trace.

    Usage:
        bridge = RomaTraceBridge(trace=sarc_trace_tree)
        bridge.record_dag_event(RomaDAGEvent(
            event_type="module_invoked",
            task_id="t1",
            agent_id="roma_root",
            module_name="executor",
            action="execute",
        ))
        bridge.record_dag_event(RomaDAGEvent(
            event_type="task_created",
            task_id="t2",
            parent_task_id="t1",
            agent_id="sub_agent",
            depth=1,
        ))
    """

    # Map ROMA event types to SARC trace actions
    _EVENT_ACTION_MAP = {
        "module_invoked": "module_invocation",
        "task_created": "task_delegation",
        "task_completed": "task_completion",
        "task_failed": "task_failure",
    }

    def __init__(self, trace: TraceTree | None = None) -> None:
        """Initialize the bridge.

        Args:
            trace: SARC TraceTree to write trace nodes into.
                Creates a new one if None.
        """
        self.trace = trace or TraceTree(root_agent_id="roma_system")
        self._task_to_node: dict[str, str] = {}  # ROMA task_id -> SARC node_id
        self._events: list[RomaDAGEvent] = []

    def record_dag_event(self, event: RomaDAGEvent) -> TraceNode:
        """Record a ROMA DAG event as a SARC trace node.

        Args:
            event: A RomaDAGEvent from ROMA's DAG execution.

        Returns:
            The created TraceNode.
        """
        self._events.append(event)

        # Determine parent node
        parent_node_id = None
        if event.parent_task_id:
            parent_node_id = self._task_to_node.get(event.parent_task_id)

        # Map to SARC action name
        sarc_action = self._EVENT_ACTION_MAP.get(
            event.event_type, event.event_type
        )

        # Build action params
        action_params = {
            **event.params,
            "_roma_module": event.module_name,
            "_roma_depth": event.depth,
            "_roma_task_id": event.task_id,
        }

        # Create trace node
        node = self.trace.add_node(
            agent_id=event.agent_id,
            action=sarc_action,
            action_params=action_params,
            parent_id=parent_node_id,
        )

        # Record the mapping
        self._task_to_node[event.task_id] = node.node_id

        # Mark execution status
        if event.event_type == "task_completed":
            self.trace.mark_executed(node.node_id)
        elif event.event_type == "task_failed":
            self.trace.mark_blocked(node.node_id, reason=str(event.result))

        return node

    def get_node_for_task(self, task_id: str) -> TraceNode | None:
        """Look up the SARC trace node for a ROMA task ID."""
        node_id = self._task_to_node.get(task_id)
        if node_id:
            return self.trace._index.get(node_id)
        return None

    def get_lineage_for_task(self, task_id: str) -> list[str]:
        """Get the agent lineage (chain of custody) for a task."""
        node = self.get_node_for_task(task_id)
        if node:
            return node.lineage()
        return []

    def event_count(self) -> int:
        return len(self._events)


# ---------------------------------------------------------------------------
# Trace Reporter — human-readable chain-of-custody reports
# ---------------------------------------------------------------------------

class RomaTraceReporter:
    """Generate chain-of-custody reports from SARC trace trees.

    Produces structured reports suitable for:
    - Compliance review (JSON export)
    - Human inspection (text summary)
    - Issue #92 demonstration (delegation chain visualization)

    Usage:
        reporter = RomaTraceReporter(adapter)
        print(reporter.text_summary())
        reporter.export_json("audit/roma_governance_2025-05-15.json")
    """

    def __init__(self, trace: TraceTree, stats: dict[str, Any] | None = None) -> None:
        """Initialize the reporter.

        Args:
            trace: The SARC TraceTree to report on.
            stats: Optional governance stats from RomaGovernedAdapter.
        """
        self.trace = trace
        self.stats = stats

    def text_summary(self) -> str:
        """Generate a human-readable chain-of-custody summary."""
        lines = []
        lines.append("=" * 60)
        lines.append("ROMA-SARC Chain of Custody Report")
        lines.append("=" * 60)
        lines.append("")

        # Overview
        violations = self.trace.get_violations()
        lines.append(f"Trace nodes:   {self.trace.node_count()}")
        lines.append(f"Violations:    {len(violations)}")
        lines.append(f"Agent constraints: {len(self.trace._agent_constraints)}")
        lines.append("")

        if self.stats:
            lines.append("--- Governance Statistics ---")
            for k, v in self.stats.items():
                lines.append(f"  {k}: {v}")
            lines.append("")

        # Violations section
        if violations:
            lines.append("--- Violations ---")
            for v in violations:
                lines.append(
                    f"  [{v['constraint_class'].upper()}] "
                    f"'{v['constraint']}' by agent '{v['agent_id']}'"
                )
                lines.append(f"    Lineage: {' → '.join(v['lineage'])}")
                lines.append(f"    Details: {v['details']}")
            lines.append("")
        else:
            lines.append("✓ No constraint violations detected.")
            lines.append("")

        # Agent constraint bindings
        if self.trace._agent_constraints:
            lines.append("--- Agent Constraint Bindings ---")
            for agent, constraints in self.trace._agent_constraints.items():
                lines.append(f"  {agent}: {', '.join(constraints)}")
            lines.append("")

        # Delegation tree
        lines.append("--- Delegation Tree ---")
        lines.append(self._format_tree(self.trace.root, indent=0))
        lines.append("")

        return "\n".join(lines)

    def delegation_chain(self) -> list[dict[str, Any]]:
        """Extract the delegation chain as a structured list.

        Returns:
            List of delegation events with agent lineage and actions.
        """
        chain = []

        def _walk(node: TraceNode, depth: int):
            chain.append({
                "agent_id": node.agent_id,
                "action": node.action,
                "depth": depth,
                "lineage": node.lineage(),
                "executed": node.executed,
                "blocked": node.blocked,
                "violation_count": sum(
                    1 for cr in node.constraint_results if not cr.satisfied
                ),
            })
            for child in node.children:
                _walk(child, depth + 1)

        _walk(self.trace.root, 0)
        return chain

    def _format_tree(self, node: TraceNode, indent: int) -> str:
        """Recursively format the trace tree as text."""
        prefix = "  " * indent
        status = "✓" if node.executed else ("✗" if node.blocked else "○")
        violations = sum(1 for cr in node.constraint_results if not cr.satisfied)
        v_str = f" [{violations} violations]" if violations else ""

        line = f"{prefix}{status} [{node.agent_id}] {node.action}{v_str}"
        lines = [line]

        for child in node.children:
            lines.append(self._format_tree(child, indent + 1))

        return "\n".join(lines)

    def export_json(self, path: str) -> None:
        """Export the full trace and report as JSON."""
        data = {
            "trace": self.trace.to_dict(),
            "stats": self.stats,
            "delegation_chain": self.delegation_chain(),
            "exported_at": time.time(),
        }
        from pathlib import Path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(data, indent=2))

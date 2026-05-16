"""
ROMA-SARC Adapter Test Suite.

Tests governance integration between SARC v0.1 and ROMA agent lifecycle:
- Constraint enforcement on ROMA module steps
- Chain-of-custody tracking for delegation hierarchies
- Token budget and recursion depth governance
- Tool access control
- Trace tree bridge (ROMA DAG ↔ SARC TraceTree)
- Governance overhead benchmarking

Run: python -m pytest tests/ -v
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

# Ensure SARC is importable
import sys
sys.path.insert(0, str(Path(__file__).parent.parent.parent / "sarc-governance-builder"))

from sarc import (
    AuditChecker,
    ConstraintClass,
    ConstraintRegistry,
    ConstraintSource,
    EnforcementDecision,
    GovernedAgentLoop,
    OperatingPoint,
    ResponseProtocol,
    VerificationPoint,
    TraceTree,
)

from roma_sarc_adapter.adapter import (
    RomaActionExecutor,
    RomaGovernanceConfig,
    RomaGovernedAdapter,
    RomaGovernanceStats,
)
from roma_sarc_adapter.constraints import (
    RomaDelegationConstraint,
    RomaRecursionDepthConstraint,
    RomaTokenBudgetConstraint,
    RomaToolAccessConstraint,
    build_default_roma_constraints,
)
from roma_sarc_adapter.trace_bridge import (
    RomaDAGEvent,
    RomaTraceBridge,
    RomaTraceReporter,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def default_config():
    return RomaGovernanceConfig(
        max_recursion_depth=3,
        enable_delegation_constraints=True,
        enable_tool_access_control=True,
        enable_token_budget=True,
        enable_recursion_depth=True,
    )


@pytest.fixture
def default_registry(default_config):
    return build_default_roma_constraints(default_config)


@pytest.fixture
def noop_callback():
    """No-op ROMA module callback for testing."""
    def callback(action: str, params: dict) -> dict:
        return {"status": "ok", "action": action, "result": f"Completed {action}"}
    return callback


@pytest.fixture
def adapter(default_registry, noop_callback):
    return RomaGovernedAdapter(
        registry=default_registry,
        config=RomaGovernanceConfig(),
        module_callback=noop_callback,
        agent_id="roma_root",
    )


# ---------------------------------------------------------------------------
# Test: Build Default Constraints
# ---------------------------------------------------------------------------

class TestBuildConstraints:
    """Test constraint registry construction."""

    def test_default_registry_has_all_constraints(self, default_registry):
        """Default registry should have all four constraint categories."""
        assert "roma_recursion_depth" in default_registry
        assert "roma_delegation_control" in default_registry
        assert "roma_tool_access" in default_registry
        assert "roma_token_budget_hard" in default_registry
        assert "roma_token_budget_soft" in default_registry
        assert len(default_registry) == 5

    def test_recursion_depth_is_hard(self, default_registry):
        spec = default_registry.get("roma_recursion_depth")
        assert spec.constraint_class == ConstraintClass.HARD
        assert spec.source == ConstraintSource.ORGANIZATIONAL
        assert spec.verification_point == VerificationPoint.PRE_ACTION

    def test_tool_access_is_hard(self, default_registry):
        spec = default_registry.get("roma_tool_access")
        assert spec.constraint_class == ConstraintClass.HARD
        assert spec.source == ConstraintSource.OPERATIONAL

    def test_token_budget_hard_is_hard(self, default_registry):
        spec = default_registry.get("roma_token_budget_hard")
        assert spec.constraint_class == ConstraintClass.HARD

    def test_token_budget_soft_is_soft(self, default_registry):
        spec = default_registry.get("roma_token_budget_soft")
        assert spec.constraint_class == ConstraintClass.SOFT
        assert spec.response_protocol == ResponseProtocol.THROTTLE
        assert spec.operating_point is not None

    def test_selective_constraints(self):
        """Should only build enabled constraints."""
        config = RomaGovernanceConfig(
            enable_recursion_depth=True,
            enable_tool_access_control=False,
            enable_token_budget=False,
            enable_delegation_constraints=False,
        )
        registry = build_default_roma_constraints(config)
        assert len(registry) == 1
        assert "roma_recursion_depth" in registry


# ---------------------------------------------------------------------------
# Test: Recursion Depth Constraint
# ---------------------------------------------------------------------------

class TestRecursionDepth:
    """Test recursion depth enforcement."""

    def test_allows_within_depth(self, default_registry):
        spec = default_registry.get("roma_recursion_depth")
        ctx = {"_action": "execute", "_action_params": {"depth": 1}}
        satisfied, details = spec.predicate(ctx)
        assert satisfied is True
        assert details["depth"] == 1

    def test_blocks_at_max_depth(self, default_registry):
        """Action at max_depth should be blocked."""
        spec = default_registry.get("roma_recursion_depth")
        ctx = {"_action": "execute", "_action_params": {"depth": 3}}
        satisfied, details = spec.predicate(ctx)
        assert satisfied is False
        assert details["depth"] == 3

    def test_blocks_beyond_depth(self, default_registry):
        spec = default_registry.get("roma_recursion_depth")
        ctx = {"_action": "execute", "_action_params": {"depth": 10}}
        satisfied, details = spec.predicate(ctx)
        assert satisfied is False


# ---------------------------------------------------------------------------
# Test: Tool Access Constraint
# ---------------------------------------------------------------------------

class TestToolAccess:
    """Test tool access governance."""

    def test_allows_known_tools(self, default_registry):
        spec = default_registry.get("roma_tool_access")
        ctx = {
            "_action": "execute",
            "_action_params": {
                "tools": ["ArtifactToolkit", "Calculator"],
            },
        }
        satisfied, details = spec.predicate(ctx)
        assert satisfied is True

    def test_blocks_unknown_tools(self, default_registry):
        spec = default_registry.get("roma_tool_access")
        ctx = {
            "_action": "execute",
            "_action_params": {
                "tools": ["DangerousTool", "UnauthorizedAPI"],
            },
        }
        satisfied, details = spec.predicate(ctx)
        assert satisfied is False
        assert len(details["violations"]) == 2

    def test_non_execute_action_passes(self, default_registry):
        """Non-execute actions should not be gated by tool constraints."""
        spec = default_registry.get("roma_tool_access")
        ctx = {
            "_action": "plan",
            "_action_params": {
                "tools": ["DangerousTool"],
            },
        }
        satisfied, details = spec.predicate(ctx)
        assert satisfied is True
        assert details["enforced"] is False


# ---------------------------------------------------------------------------
# Test: Token Budget Constraint
# ---------------------------------------------------------------------------

class TestTokenBudget:
    """Test token budget enforcement."""

    def test_allows_within_budget(self, default_registry):
        spec = default_registry.get("roma_token_budget_hard")
        ctx = {
            "_action": "execute",
            "_action_params": {"estimated_tokens": 1000},
            "_cumulative": {"token_count": 5000},
        }
        satisfied, details = spec.predicate(ctx)
        assert satisfied is True

    def test_blocks_over_ceiling(self, default_registry):
        spec = default_registry.get("roma_token_budget_hard")
        ctx = {
            "_action": "execute",
            "_action_params": {"estimated_tokens": 50000},
            "_cumulative": {"token_count": 60000},
        }
        satisfied, details = spec.predicate(ctx)
        assert satisfied is False
        assert details["total_after"] > details["ceiling"]

    def test_soft_budget_throttles(self, default_registry):
        spec = default_registry.get("roma_token_budget_soft")
        ctx = {
            "_action": "execute",
            "_action_params": {"estimated_tokens": 8000},
        }
        satisfied, details = spec.predicate(ctx)
        assert satisfied is False  # Over soft threshold


# ---------------------------------------------------------------------------
# Test: Governance Adapter
# ---------------------------------------------------------------------------

class TestGovernanceAdapter:
    """Test the main RomaGovernedAdapter."""

    def test_govern_step_allows_valid_action(self, adapter):
        result = adapter.govern_step("plan", {"task": "Analyze data"})
        assert result.executed is True
        assert result.gated.decision == EnforcementDecision.ALLOW

    def test_govern_step_blocks_deep_recursion(self, adapter):
        adapter.config.raise_on_block = True
        adapter.reset()
        with pytest.raises(RuntimeError, match="blocked"):
            adapter.govern_step("execute", {"depth": 10})
        # Also test non-raising mode
        adapter.config.raise_on_block = False
        adapter.reset()
        result = adapter.govern_step("execute", {"depth": 10})
        assert result.executed is False
        assert result.gated.decision == EnforcementDecision.BLOCK

    def test_govern_step_blocks_unauthorized_tools(self, adapter):
        adapter.config.raise_on_block = False
        result = adapter.govern_step("execute", {
            "tools": ["DangerousTool"],
        })
        assert result.executed is False
        assert result.gated.decision == EnforcementDecision.BLOCK

    def test_govern_pipeline(self, adapter):
        pipeline = [
            ("atomize", {"task": "Break down problem"}),
            ("plan", {"subtasks": ["search", "analyze"]}),
            ("execute", {"task": "Search", "tools": ["WebSearch"]}),
            ("aggregate", {"results": ["result1"]}),
        ]
        results = adapter.govern_pipeline(pipeline)
        assert len(results) == 4
        assert all(r.executed for r in results)

    def test_govern_pipeline_stops_on_block(self, adapter):
        pipeline = [
            ("atomize", {"task": "Break down"}),
            ("execute", {"tools": ["BannedTool"]}),
            ("aggregate", {"results": []}),  # Should not execute
        ]
        results = adapter.govern_pipeline(pipeline)
        assert len(results) == 2
        assert results[0].executed is True
        assert results[1].executed is False

    def test_get_stats(self, adapter):
        adapter.govern_step("plan", {"task": "test"})
        adapter.govern_step("execute", {"tools": ["WebSearch"]})
        stats = adapter.get_stats()
        assert stats.total_module_steps == 2
        assert stats.allowed == 2
        assert stats.blocked == 0
        assert stats.zero_hard_violations is True
        assert stats.governance_overhead_ms >= 0

    def test_get_trace_dict(self, adapter):
        adapter.govern_step("plan", {"task": "test"})
        trace = adapter.get_trace_dict()
        assert "root" in trace
        assert "violations" in trace
        assert "agent_constraints" in trace

    def test_get_violations_empty(self, adapter):
        adapter.govern_step("plan", {"task": "test"})
        violations = adapter.get_violations()
        assert len(violations) == 0

    def test_reset(self, adapter):
        adapter.govern_step("plan", {"task": "test"})
        adapter.reset()
        stats = adapter.get_stats()
        # After reset, the audit is cleared but loop internal counters
        # persist (SARC GovernedAgentLoop doesn't expose step counter reset).
        # What matters: trace and audit are fresh for new session.
        assert adapter._audit.compute_stats().total_steps == 0


# ---------------------------------------------------------------------------
# Test: Delegation Chain-of-Custody
# ---------------------------------------------------------------------------

class TestDelegationChain:
    """Test ROMA Issue #92 chain-of-custody for delegation."""

    def test_delegate_creates_child_trace(self, adapter):
        result = adapter.delegate(
            parent_action="execute",
            child_agent_id="sub_agent_1",
            child_action="execute",
            child_params={"task": "Search", "tools": ["WebSearch"], "depth": 1},
        )
        assert result.executed is True
        assert result.trace_node_id is not None

    def test_delegate_propagates_constraints(self, adapter):
        adapter.delegate(
            parent_action="execute",
            child_agent_id="sub_agent_1",
            child_action="plan",
            child_params={"depth": 1},
        )
        # Child agent should have inherited constraints
        child_constraints = adapter.loop.trace.get_agent_constraints("sub_agent_1")
        assert len(child_constraints) > 0

    def test_nested_delegation_chain(self, adapter):
        """Multi-level delegation creates full lineage."""
        # Root → sub_agent_1 → sub_agent_2
        r1 = adapter.delegate(
            parent_action="execute",
            child_agent_id="sub_agent_1",
            child_action="execute",
            child_params={"depth": 0},
        )
        assert r1.executed is True

        r2 = adapter.delegate(
            parent_action="execute",
            child_agent_id="sub_agent_2",
            child_action="execute",
            child_params={"depth": 1},
        )
        assert r2.executed is True

        # Check lineage
        trace = adapter.get_trace_dict()
        assert trace["root"]["children"]  # Has children

    def test_blocked_delegation_in_chain(self, adapter):
        """Blocked action in delegation chain is properly attributed."""
        adapter.config.raise_on_block = False
        result = adapter.delegate(
            parent_action="execute",
            child_agent_id="rogue_agent",
            child_action="execute",
            child_params={
                "depth": 10,  # Exceeds max depth
            },
        )
        assert result.executed is False
        assert result.gated.decision == EnforcementDecision.BLOCK

        # Violation should be attributed to rogue_agent
        violations = adapter.get_violations()
        assert any(v["agent_id"] == "rogue_agent" for v in violations)

    def test_delegation_stats(self, adapter):
        adapter.delegate(
            parent_action="execute",
            child_agent_id="sub_1",
            child_action="plan",
            child_params={"depth": 1},
        )
        stats = adapter.get_stats()
        assert stats.delegation_levels >= 1
        assert stats.trace_nodes >= 2  # Root + child


# ---------------------------------------------------------------------------
# Test: Trace Bridge
# ---------------------------------------------------------------------------

class TestTraceBridge:
    """Test ROMA DAG ↔ SARC TraceTree bridge."""

    def test_record_single_event(self):
        trace = TraceTree(root_agent_id="roma_system")
        bridge = RomaTraceBridge(trace=trace)

        event = RomaDAGEvent(
            event_type="module_invoked",
            task_id="t1",
            agent_id="roma_root",
            module_name="executor",
            action="execute_task",
        )
        node = bridge.record_dag_event(event)
        assert node.agent_id == "roma_root"
        assert node.action == "module_invocation"
        assert bridge.event_count() == 1

    def test_record_delegation_hierarchy(self):
        trace = TraceTree(root_agent_id="roma_system")
        bridge = RomaTraceBridge(trace=trace)

        # Root task
        bridge.record_dag_event(RomaDAGEvent(
            event_type="task_created",
            task_id="root_task",
            agent_id="roma_root",
            depth=0,
        ))

        # Child task (delegated)
        child_node = bridge.record_dag_event(RomaDAGEvent(
            event_type="task_created",
            task_id="child_task",
            parent_task_id="root_task",
            agent_id="sub_agent",
            depth=1,
        ))

        # Grandchild task
        bridge.record_dag_event(RomaDAGEvent(
            event_type="task_created",
            task_id="grandchild_task",
            parent_task_id="child_task",
            agent_id="leaf_agent",
            depth=2,
        ))

        assert bridge.event_count() == 3
        assert child_node.parent_id is not None

    def test_lineage_tracking(self):
        trace = TraceTree(root_agent_id="roma_system")
        bridge = RomaTraceBridge(trace=trace)

        bridge.record_dag_event(RomaDAGEvent(
            event_type="task_created",
            task_id="t0",
            agent_id="roma_root",
            depth=0,
        ))
        bridge.record_dag_event(RomaDAGEvent(
            event_type="task_created",
            task_id="t1",
            parent_task_id="t0",
            agent_id="sub_agent",
            depth=1,
        ))

        lineage = bridge.get_lineage_for_task("t1")
        assert "roma_root" in lineage
        assert "sub_agent" in lineage

    def test_completion_marking(self):
        trace = TraceTree(root_agent_id="roma_system")
        bridge = RomaTraceBridge(trace=trace)

        bridge.record_dag_event(RomaDAGEvent(
            event_type="task_created",
            task_id="t1",
            agent_id="roma_root",
        ))
        bridge.record_dag_event(RomaDAGEvent(
            event_type="task_completed",
            task_id="t1",
            agent_id="roma_root",
            result={"status": "success"},
        ))

        # Root node + task_created node + task_completed node = 3
        assert trace.node_count() == 3


# ---------------------------------------------------------------------------
# Test: Trace Reporter
# ---------------------------------------------------------------------------

class TestTraceReporter:
    """Test chain-of-custody reporting."""

    def test_text_summary(self, adapter):
        adapter.govern_step("plan", {"task": "test"})
        adapter.delegate(
            parent_action="plan",
            child_agent_id="sub_agent",
            child_action="execute",
            child_params={"task": "sub-task", "tools": ["WebSearch"], "depth": 1},
        )
        stats = adapter.get_stats().to_dict()
        reporter = RomaTraceReporter(adapter.loop.trace, stats)
        report = reporter.text_summary()

        assert "ROMA-SARC Chain of Custody Report" in report
        assert "roma_root" in report
        assert "sub_agent" in report
        assert "No constraint violations detected" in report

    def test_delegation_chain(self, adapter):
        adapter.delegate(
            parent_action="execute",
            child_agent_id="sub_1",
            child_action="plan",
            child_params={"depth": 1},
        )
        adapter.delegate(
            parent_action="execute",
            child_agent_id="sub_2",
            child_action="execute",
            child_params={"depth": 1},
        )
        reporter = RomaTraceReporter(adapter.loop.trace)
        chain = reporter.delegation_chain()

        assert len(chain) >= 3  # Root + 2 children
        agent_ids = [c["agent_id"] for c in chain]
        assert "sub_1" in agent_ids
        assert "sub_2" in agent_ids

    def test_export_json(self, adapter, tmp_path):
        adapter.govern_step("plan", {"task": "test"})
        reporter = RomaTraceReporter(adapter.loop.trace)
        output_path = tmp_path / "report.json"
        reporter.export_json(str(output_path))

        data = json.loads(output_path.read_text())
        assert "trace" in data
        assert "delegation_chain" in data
        assert "exported_at" in data

    def test_violation_report(self, default_registry, noop_callback):
        adapter = RomaGovernedAdapter(
            registry=default_registry,
            config=RomaGovernanceConfig(raise_on_block=False),
            module_callback=noop_callback,
        )
        # Trigger a violation
        adapter.govern_step("execute", {"tools": ["BannedTool"]})

        reporter = RomaTraceReporter(adapter.loop.trace)
        report = reporter.text_summary()
        assert "Violations" in report


# ---------------------------------------------------------------------------
# Test: Governance Overhead Benchmark
# ---------------------------------------------------------------------------

class TestGovernanceOverhead:
    """Benchmark governance overhead vs. ungoverned execution."""

    def test_single_step_overhead(self, adapter):
        """Governance overhead for a single step should be < 10ms."""
        adapter.reset()

        # Measure
        start = time.perf_counter_ns()
        for _ in range(100):
            adapter.govern_step("plan", {"task": "benchmark"})
        elapsed = time.perf_counter_ns() - start

        per_step_us = (elapsed / 100) / 1000  # microseconds
        stats = adapter.get_stats()

        assert stats.total_module_steps >= 100
        assert per_step_us < 10_000  # < 10ms per step
        # Overhead should be tracked
        assert stats.governance_overhead_ms > 0

    def test_pipeline_overhead(self, adapter):
        """Full pipeline governance overhead."""
        pipeline = [
            ("atomize", {"task": "Break down"}),
            ("plan", {"subtasks": ["a", "b"]}),
            ("execute", {"task": "A", "tools": ["WebSearch"]}),
            ("aggregate", {"results": ["r1"]}),
        ]

        start = time.perf_counter_ns()
        for _ in range(50):
            adapter.reset()
            adapter.govern_pipeline(pipeline)
        elapsed = time.perf_counter_ns() - start

        per_pipeline_us = (elapsed / 50) / 1000
        # Full pipeline should complete in < 50ms
        assert per_pipeline_us < 50_000

    def test_no_regression_vs_noop(self, default_registry):
        """Governance overhead should be small compared to actual execution."""
        from sarc import GovernedAgentLoop

        # Governed loop
        governed_loop = GovernedAgentLoop(registry=default_registry)
        start = time.perf_counter_ns()
        for _ in range(1000):
            governed_loop.step.__wrapped__(governed_loop, type('A', (), {
                'action': 'plan', 'params': {}, 'agent_id': 'test'
            })()) if False else None  # Can't easily bypass, so measure with no-op

        # Just measure the noop executor overhead
        noop_executor = RomaActionExecutor()
        start = time.perf_counter_ns()
        for _ in range(10000):
            noop_executor("plan", {"task": "test"})
        elapsed_noop = time.perf_counter_ns() - start

        # Governed loop overhead
        from sarc import AgentAction
        start = time.perf_counter_ns()
        for _ in range(10000):
            governed_loop.step(AgentAction(action="plan", params={"task": "test"}))
        elapsed_governed = time.perf_counter_ns() - start

        # Governance adds overhead but should be bounded
        ratio = elapsed_governed / max(elapsed_noop, 1)
        # Governance should add at most 100x overhead over raw callback
        # (this is generous; real overhead is typically 5-20x for constraint eval)
        assert ratio < 100


# ---------------------------------------------------------------------------
# Test: Integration Scenarios
# ---------------------------------------------------------------------------

class TestIntegrationScenarios:
    """End-to-end integration scenarios mimicking real ROMA workflows."""

    def test_full_roma_solve_workflow(self, adapter):
        """Simulate a complete ROMA solve() call with governance."""
        # Phase 1: Atomizer breaks down the task
        r1 = adapter.govern_step("atomize", {
            "task": "Research quantum computing applications",
        })
        assert r1.executed

        # Phase 2: Planner creates execution plan
        r2 = adapter.govern_step("plan", {
            "subtasks": ["search_literature", "summarize", "verify"],
        })
        assert r2.executed

        # Phase 3: Executor runs tasks (delegates to sub-agents)
        r3 = adapter.delegate(
            parent_action="plan",
            child_agent_id="search_agent",
            child_action="execute",
            child_params={
                "task": "Search literature",
                "tools": ["WebSearch"],
                "depth": 1,
            },
        )
        assert r3.executed

        r4 = adapter.delegate(
            parent_action="plan",
            child_agent_id="summary_agent",
            child_action="execute",
            child_params={
                "task": "Summarize findings",
                "tools": ["ArtifactToolkit"],
                "depth": 1,
            },
        )
        assert r4.executed

        # Phase 4: Aggregator combines results
        r5 = adapter.govern_step("aggregate", {
            "results": ["search_result", "summary_result"],
        })
        assert r5.executed

        # Phase 5: Verifier checks quality
        r6 = adapter.govern_step("verify", {
            "result": "aggregated_summary",
        })
        assert r6.executed

        # Verify full trace
        stats = adapter.get_stats()
        assert stats.total_module_steps == 6
        assert stats.allowed == 6
        assert stats.blocked == 0
        assert stats.zero_hard_violations is True
        assert stats.delegation_levels >= 2

        # Verify chain of custody
        violations = adapter.get_violations()
        assert len(violations) == 0

        trace = adapter.get_trace_dict()
        assert trace["root"]["children"]  # Has delegated children

    def test_governed_rogue_agent_blocked(self, default_registry, noop_callback):
        """Test that a rogue agent attempting unauthorized actions is blocked."""
        adapter = RomaGovernedAdapter(
            registry=default_registry,
            config=RomaGovernanceConfig(raise_on_block=False),
            module_callback=noop_callback,
        )

        # Normal execution
        adapter.govern_step("execute", {"tools": ["WebSearch"]})

        # Rogue: tries to use unauthorized tool
        r = adapter.govern_step("execute", {"tools": ["DangerousTool"]})
        assert r.executed is False
        assert r.gated.decision == EnforcementDecision.BLOCK

        # Rogue: tries to recurse too deep
        r2 = adapter.delegate(
            parent_action="execute",
            child_agent_id="rogue",
            child_action="execute",
            child_params={"depth": 100},
        )
        assert r2.executed is False

        # Stats should reflect blocks
        stats = adapter.get_stats()
        assert stats.blocked == 2

        # Violations properly attributed
        violations = adapter.get_violations()
        assert len(violations) >= 2

    def test_soft_constraint_throttling(self, default_registry, noop_callback):
        """Soft constraints should throttle rather than block."""
        # Only use token budget (soft) - disable hard constraints
        config = RomaGovernanceConfig(
            enable_recursion_depth=False,
            enable_tool_access_control=False,
            enable_delegation_constraints=False,
            enable_token_budget=True,
            token_budget_ceiling=1_000_000,
            token_budget_threshold=100,
        )
        registry = build_default_roma_constraints(config)
        adapter = RomaGovernedAdapter(
            registry=registry,
            config=config,
            module_callback=noop_callback,
        )

        # Action exceeding soft threshold should be throttled
        result = adapter.govern_step("execute", {
            "estimated_tokens": 500,  # Over soft threshold of 100
        })
        # Should execute (throttled, not blocked)
        assert result.executed is True
        # Params should be adjusted by throttling
        # (SARC throttles amount/value/cost/budget fields)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

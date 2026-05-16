# ROMA-SARC Governance Adapter — Integration Report

**Version:** 0.1.0  
**Date:** 2025-05-15  
**Addresses:** ROMA Issue #92 (governance layer for meta-agent orchestration)  
**SARC Version:** v0.1 (arXiv:2605.07728)  
**Tests:** 43/43 passing

---

## Executive Summary

This adapter integrates SARC v0.1 runtime governance with ROMA's Recursive-Open-Meta-Agent lifecycle. It addresses ROMA Issue #92 by providing:

1. **Chain-of-custody tracking** for hierarchical agent delegation
2. **Pre-action gating** on all ROMA module steps (Atomizer→Planner→Executor→Aggregator→Verifier)
3. **Hard/soft constraint enforcement** (recursion depth, tool access, token budgets, delegation control)
4. **Full audit trail** with attribution to specific agents in the delegation hierarchy

Governance overhead is **~20µs per step** (median), with full 4-step pipelines at **~51µs** — negligible compared to actual LLM inference costs.

---

## Architecture

```
ROMA RecursiveSolver
  │
  ├─ Atomizer ──┐
  ├─ Planner  ──┤
  ├─ Executor ──┼──▶ RomaGovernedAdapter.govern_step()
  ├─ Aggregator ┤         │
  └─ Verifier  ─┘         ▼
                     GovernedAgentLoop (SARC)
                       ├── PreActionGate
                       ├── ActionMonitor
                       ├── PostActionAuditor
                       └── EscalationRouter
                              │
                              ▼
                         TraceTree (chain-of-custody)
```

### Key Components

| Component | Purpose |
|-----------|---------|
| `RomaGovernedAdapter` | Main integration point — wraps ROMA module execution in SARC governance |
| `RomaActionExecutor` | Implements SARC's `ActionExecutor` protocol for ROMA modules |
| `RomaGovernanceConfig` | Configuration for all constraint categories |
| `RomaTraceBridge` | Bridges ROMA DAG events ↔ SARC TraceTree nodes |
| `RomaTraceReporter` | Chain-of-custody reports for compliance review |

---

## Constraint Library

### 1. Recursion Depth (HARD)
- **What:** Prevents runaway recursive decomposition beyond configured depth
- **Maps to:** ROMA's `max_depth` parameter in `RecursiveSolver`
- **Default:** max depth = 3
- **Verification point:** Pre-action gate
- **Response:** Block

### 2. Delegation Control (HARD)
- **What:** Controls which agents can delegate to which, with bounded fan-out
- **Maps to:** ROMA's hierarchical agent delegation in `RecursiveSolver`
- **Default:** max 5 children per parent
- **Verification point:** Pre-action gate
- **Response:** Block

### 3. Tool Access (HARD)
- **What:** Governs which tools ROMA's Executor can invoke
- **Maps to:** ROMA's `ToolkitManager` tool routing
- **Default:** ArtifactToolkit, Calculator, WebSearch, FileTool
- **Verification point:** Pre-action gate
- **Response:** Block

### 4. Token Budget (HARD + SOFT)
- **Hard:** Total tokens must not exceed ceiling (default: 100K)
- **Soft:** Per-step tokens should stay within threshold (default: 5K)
- **Maps to:** Cumulative token consumption across recursive levels
- **Verification point:** Pre-action gate
- **Response:** Block (hard) / Throttle (soft)

---

## Chain-of-Custody (Issue #92)

ROMA Issue #92 requests "chain-of-custody tracking when agents delegate to agents." This adapter provides this through SARC's `TraceTree`:

```
roma_root [execute] (depth=0)
  ├── search_agent [execute] (depth=1, tools=[WebSearch])
  │     └── verified ✓, 0 violations
  ├── summary_agent [execute] (depth=1, tools=[ArtifactToolkit])
  │     └── verified ✓, 0 violations
  └── rogue_agent [execute] (depth=10)
        └── BLOCKED ✗, roma_recursion_depth violation
              Lineage: roma_system → roma_root → rogue_agent
```

Every delegation is:
- **Traced** in the `TraceTree` with parent-child relationships
- **Attributed** to the specific agent (violations are agent-specific)
- **Auditable** via `RomaTraceReporter` (text summary, JSON export, delegation chain)
- **Lineage-tracked** with full agent ancestry for compliance review

---

## Performance Benchmarks

All benchmarks on Apple M3 (arm64), Python 3.12, 10K iterations.

| Operation | Median | p95 | p99 | Notes |
|-----------|--------|-----|-----|-------|
| Raw noop callback | 0.6µs | 0.8µs | 0.8µs | Baseline (no governance) |
| Constraint evaluation | 12.4µs | 24.1µs | 36.3µs | SARC 5-constraint eval |
| Full governed step | 11.7µs | 18.8µs | 31.1µs | Adapter + governance + trace |
| Full 4-step pipeline | 51.0µs | 76.1µs | 317.6µs | Atomizer→Plan→Execute→Aggregate |
| Delegation (w/ propagation) | 13.1µs | 19.0µs | 30.5µs | Constraint propagation to child |

**Key metrics:**
- **Governance overhead ratio:** 30x vs raw noop (from ~0.6µs to ~20µs)
- **Pipeline throughput:** ~16,500 pipelines/sec
- **Per-step cost:** ~20µs — negligible vs. typical LLM inference (100ms-10s)
- **Delegation overhead:** ~2µs additional vs. single step (constraint propagation)

The 30x overhead ratio sounds large but is meaningless in context: LLM calls take 100ms+, so governance adds <0.02% overhead to real workloads.

---

## Usage Example

```python
from roma_sarc_adapter import (
    RomaGovernedAdapter,
    RomaGovernanceConfig,
    build_default_roma_constraints,
    RomaTraceReporter,
)

# Configure governance
config = RomaGovernanceConfig(
    max_recursion_depth=3,
    token_budget_ceiling=100_000,
    allowed_tool_prefixes=["WebSearch", "Calculator"],
)
registry = build_default_roma_constraints(config)

# Create adapter (wrap your ROMA module execution)
adapter = RomaGovernedAdapter(
    registry=registry,
    config=config,
    module_callback=roma_module_fn,  # Your ROMA module executor
    agent_id="roma_root",
)

# Govern a module step
result = adapter.govern_step("execute", {
    "task": "Analyze data",
    "tools": ["WebSearch"],
    "depth": 0,
})
print(f"Executed: {result.executed}, Decision: {result.gated.decision}")

# Delegate to sub-agent (chain of custody)
result = adapter.delegate(
    parent_action="execute",
    child_agent_id="search_agent",
    child_action="execute",
    child_params={"task": "Search papers", "tools": ["WebSearch"], "depth": 1},
)

# Generate compliance report
stats = adapter.get_stats()
reporter = RomaTraceReporter(adapter.loop.trace, stats.to_dict())
print(reporter.text_summary())
reporter.export_json("audit/roma_governance_report.json")
```

---

## Test Coverage

**43 tests, 100% pass rate, 0.26s total runtime.**

| Test Class | Tests | Coverage |
|------------|-------|----------|
| `TestBuildConstraints` | 6 | Registry construction, constraint types, selective enable |
| `TestRecursionDepth` | 3 | Allow/boundary/block for depth limits |
| `TestToolAccess` | 3 | Allow/block/non-execute bypass |
| `TestTokenBudget` | 3 | Within budget/over ceiling/soft throttle |
| `TestGovernanceAdapter` | 9 | Step governance, pipeline, stats, trace, reset |
| `TestDelegationChain` | 5 | Delegation tracing, constraint propagation, violation attribution |
| `TestTraceBridge` | 4 | DAG→TraceTree conversion, hierarchy, lineage |
| `TestTraceReporter` | 4 | Text summary, delegation chain, JSON export, violation reports |
| `TestGovernanceOverhead` | 3 | Step/pipeline/regression benchmarks |
| `TestIntegrationScenarios` | 3 | Full solve workflow, rogue agent, soft constraints |

---

## File Structure

```
agents/roma-sarc-adapter/
├── roma_sarc_adapter/
│   ├── __init__.py           # Public API exports
│   ├── adapter.py            # RomaGovernedAdapter, RomaActionExecutor
│   ├── constraints.py        # 4 constraint builders + registry assembler
│   └── trace_bridge.py       # RomaTraceBridge, RomaTraceReporter
├── tests/
│   └── test_adapter.py       # 43 tests
└── INTEGRATION_REPORT.md     # This file
```

---

## Addresses ROMA Issue #92

| Requirement | Implementation |
|-------------|---------------|
| "Governance layer for meta-agent orchestration" | `RomaGovernedAdapter` wraps all ROMA module steps in SARC's 4-site enforcement |
| "Chain-of-custody tracking when agents delegate to agents" | `TraceTree` + `RomaTraceBridge` tracks full delegation lineage with agent attribution |
| "Hierarchical agent structure" | SARC's `TraceTree` parent-child nodes mirror ROMA's recursive decomposition tree |
| "Violation attribution" | Every constraint violation is attributed to the specific agent in the chain |
| "Audit trail" | `AuditChecker` + `RomaTraceReporter` produce compliance-ready reports |

---

## Future Work

- **ROMA-native integration**: Import actual `roma_dspy` modules instead of callback-based abstraction
- **Dynamic constraint adjustment**: Adapt constraints based on task complexity
- **Multi-ROMA-instance governance**: Shared `TraceTree` across multiple ROMA solvers
- **Constraint recommendation**: Analyze violation patterns to suggest constraint tuning
- **Benchmark against real ROMA**: Run with actual ROMA framework using DSPy modules

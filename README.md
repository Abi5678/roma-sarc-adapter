# ROMA-SARC Governance Adapter

[![Tests](https://img.shields.io/badge/tests-43%2F43-passing-green)]()
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)]()
[![License](https://img.shields.io/badge/license-MIT-informational)]()

**SARC v0.1 governance for ROMA Recursive-Open-Meta-Agent** — constraint enforcement, chain-of-custody tracking, and audit trails for hierarchical agent delegation.

Addresses [ROMA Issue #92](https://github.com/BibleBlur/roma/issues/92): *"Governance layer for meta-agent orchestration with chain-of-custody tracking when agents delegate to agents."*

## Why This Exists

ROMA's `RecursiveSolver` creates hierarchical agent trees where parent agents delegate to child agents. Without governance, any agent in the tree can:

- Recurse infinitely (exhausting compute resources)
- Access unauthorized tools or APIs
- Exceed token budgets (running up costs)
- Execute arbitrary actions without attribution

This adapter wraps every ROMA module step in SARC's **4-site enforcement loop** (PreActionGate → ActionMonitor → PostActionAuditor → EscalationRouter) with full delegation tracing.

Based on [SARC (arXiv:2605.07728)](https://arxiv.org/abs/2605.07728) — Governance-by-Architecture for Agentic AI.

## Quick Start

```bash
# Install SARC first
pip install sarc-governance

# Install the adapter
pip install roma-sarc-adapter
```

```python
from roma_sarc_adapter import (
    RomaGovernedAdapter,
    RomaGovernanceConfig,
    build_default_roma_constraints,
    RomaTraceReporter,
)

# Configure governance constraints
config = RomaGovernanceConfig(
    max_recursion_depth=3,
    max_children_per_agent=5,
    token_budget_ceiling=100_000,
    token_budget_soft_limit=5_000,
    allowed_tool_prefixes=["WebSearch", "Calculator", "FileTool"],
)
registry = build_default_roma_constraints(config)

# Create adapter wrapping your ROMA module execution
adapter = RomaGovernedAdapter(
    registry=registry,
    config=config,
    module_callback=your_roma_module_fn,
    agent_id="roma_root",
)

# Govern a module step
result = adapter.govern_step("execute", {
    "task": "Analyze dataset",
    "tools": ["WebSearch"],
    "depth": 0,
})
print(f"Decision: {result.gated.decision}")  # Decision: ALLOW

# Delegate to a sub-agent (chain of custody)
result = adapter.delegate(
    parent_action="execute",
    child_agent_id="search_agent",
    child_action="execute",
    child_params={"task": "Search papers", "tools": ["WebSearch"], "depth": 1},
)

# Generate compliance report
reporter = RomaTraceReporter(adapter.loop.trace, adapter.get_stats().to_dict())
print(reporter.text_summary())
```

## Governance Constraints

| Constraint | Type | Default | What It Prevents |
|-----------|------|---------|-----------------|
| **Recursion Depth** | HARD | max 3 | Runaway recursive decomposition |
| **Delegation Control** | HARD | max 5 children | Unbounded agent spawning |
| **Tool Access** | HARD | configurable allowlist | Unauthorized tool/API calls |
| **Token Budget** | HARD + SOFT | 100K hard / 5K soft | Resource exhaustion / cost overruns |

**Hard** constraints block the action entirely. **Soft** constraints throttle (allow but log). All violations are attributed to the specific agent in the delegation chain.

## Architecture

```
ROMA RecursiveSolver
  │
  ├─ Atomizer  ─┐
  ├─ Planner   ─┤
  ├─ Executor  ─┼──▶ RomaGovernedAdapter.govern_step()
  ├─ Aggregator─┤         │
  └─ Verifier  ─┘         ▼
                     GovernedAgentLoop (SARC)
                       ├── PreActionGate     (constraint check)
                       ├── ActionMonitor     (runtime tracking)
                       ├── PostActionAuditor (result validation)
                       └── EscalationRouter  (violation handling)
                              │
                              ▼
                         TraceTree (chain-of-custody)
```

## Chain-of-Custody (ROMA Issue #92)

Every delegation is tracked in SARC's `TraceTree`:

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

Generate audit reports:

```python
reporter = RomaTraceReporter(adapter.loop.trace, stats)
reporter.text_summary()           # Human-readable
reporter.delegation_chain()       # Tree structure
reporter.export_json("audit.json")  # Machine-readable
```

## Performance

Governance overhead is negligible compared to LLM inference:

| Operation | Median | Notes |
|-----------|--------|-------|
| Single governed step | ~12µs | Constraint eval + trace |
| Full 4-step pipeline | ~51µs | Atomizer→Plan→Execute→Aggregate |
| Delegation propagation | ~13µs | Constraint + trace to child |
| **vs LLM inference** | **100ms–10s** | **Governance = <0.02% overhead** |

## Testing

```bash
# Install dev dependencies
pip install -e ".[dev]"

# Run tests
python -m pytest tests/ -v

# With coverage
python -m pytest tests/ -v --cov=roma_sarc_adapter
```

**43 tests, 100% pass rate, ~0.7s runtime.**

Test coverage:
- Constraint building and registry (6 tests)
- Recursion depth enforcement (3 tests)
- Tool access control (3 tests)
- Token budget hard/soft limits (3 tests)
- Full governance adapter (9 tests)
- Delegation chain-of-custody (5 tests)
- Trace bridge (ROMA DAG ↔ TraceTree) (4 tests)
- Audit reporting (4 tests)
- Performance benchmarks (3 tests)
- Integration scenarios (3 tests)

## SARC Integration Mapping

| SARC Component | ROMA Mapping |
|---------------|-------------|
| `GovernedAgentLoop` | Wraps `RecursiveSolver` execution |
| `PreActionGate` | Before each module step (Atomizer/Planner/Executor/etc.) |
| `ActionMonitor` | During ROMA module execution |
| `PostActionAuditor` | After each module step (result validation) |
| `TraceTree` | ROMA's hierarchical agent delegation tree |
| `ConstraintRegistry` | ROMA-specific constraints (depth, tools, tokens, delegation) |
| `AuditChecker` | Compliance reporting via `RomaTraceReporter` |

## Files

```
roma_sarc_adapter/
├── __init__.py           # Public API
├── adapter.py            # RomaGovernedAdapter, RomaActionExecutor
├── constraints.py        # 4 constraint types + registry builder
└── trace_bridge.py       # DAG↔TraceTree bridge, audit reporter
tests/
└── test_adapter.py       # 43 tests
```

## References

- **SARC:** [arXiv:2605.07728](https://arxiv.org/abs/2605.07728) — Governance-by-Architecture for Agentic AI
- **ROMA:** [github.com/BibleBlur/roma](https://github.com/BibleBlur/roma) — Recursive-Open-Meta-Agent
- **ROMA Issue #92:** [Governance layer for meta-agent orchestration](https://github.com/BibleBlur/roma/issues/92)
- **TrinityGuard:** [arXiv:2603.15408](https://arxiv.org/abs/2603.15408) — Comprehensive MAS Risk Taxonomy
- **OWASP ASI 2026:** [Top 10 for Agentic Applications](https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026/)

## License

MIT

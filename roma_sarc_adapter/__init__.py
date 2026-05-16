"""
ROMA-SARC Governance Adapter — Integration Report Artifact

Integrates SARC v0.1 runtime governance with ROMA agent lifecycle,
addressing ROMA Issue #92 (governance layer for meta-agent orchestration).

Architecture:
  ROMA RecursiveSolver
    → RomaGovernedAdapter (implements SARC ActionExecutor)
      → GovernedAgentLoop (SARC 4-site enforcement)
        → TraceTree (chain-of-custody delegation tracking)

Key mappings:
  ROMA Atomizer   → Pre-action gate  (what tasks can the agent propose?)
  ROMA Planner    → Pre-action gate  (what plans can the agent create?)
  ROMA Executor   → Full governance loop (action enforcement)
  ROMA Aggregator → Post-action audit (result validation)
  ROMA Verifier   → Post-action audit (correctness verification)
  ROMA RecursiveSolver depth → SARC TraceTree lineage (delegation chain)

Based on: SARC arXiv:2605.07728 + ROMA Issue #92
"""

__version__ = "0.1.0"

from .adapter import (
    RomaActionExecutor,
    RomaGovernedAdapter,
    RomaGovernanceConfig,
    RomaGovernanceStats,
)
# ActionExecutor is a Protocol from SARC, re-export for convenience
from sarc.agent_loop import ActionExecutor  # noqa: F401
from .constraints import (
    RomaDelegationConstraint,
    RomaRecursionDepthConstraint,
    RomaToolAccessConstraint,
    RomaTokenBudgetConstraint,
    build_default_roma_constraints,
)
from .trace_bridge import RomaTraceBridge, RomaTraceReporter

__all__ = [
    "RomaGovernedAdapter",
    "RomaActionExecutor",
    "RomaGovernanceConfig",
    "RomaGovernanceStats",
    "RomaDelegationConstraint",
    "RomaRecursionDepthConstraint",
    "RomaToolAccessConstraint",
    "RomaTokenBudgetConstraint",
    "build_default_roma_constraints",
    "RomaTraceBridge",
    "RomaTraceReporter",
]

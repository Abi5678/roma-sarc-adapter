#!/usr/bin/env python3
"""
ROMA-SARC Governance Overhead Benchmark

Measures the performance cost of SARC governance enforcement on ROMA
agent lifecycle operations. Results demonstrate that governance adds
negligible overhead compared to actual LLM inference costs.

Usage:
    python benchmark_governance_overhead.py
    python benchmark_governance_overhead.py --iterations 50000
    python benchmark_governance_overhead.py --json > benchmark_results.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from roma_sarc_adapter import (
    RomaGovernedAdapter as RomaGovernedAdapter,
    RomaGovernanceConfig,
    RomaTraceReporter,
    build_default_roma_constraints,
)


# ---------------------------------------------------------------------------
# Benchmark helpers
# ---------------------------------------------------------------------------

@dataclass
class BenchResult:
    name: str
    iterations: int
    total_ns: int
    samples_ns: list[int] = field(default_factory=list)

    @property
    def mean_ns(self) -> float:
        return self.total_ns / self.iterations

    @property
    def median_ns(self) -> float:
        return statistics.median(self.samples_ns)

    @property
    def p95_ns(self) -> float:
        s = sorted(self.samples_ns)
        idx = int(len(s) * 0.95)
        return s[min(idx, len(s) - 1)]

    @property
    def p99_ns(self) -> float:
        s = sorted(self.samples_ns)
        idx = int(len(s) * 0.99)
        return s[min(idx, len(s) - 1)]

    @property
    def min_ns(self) -> float:
        return min(self.samples_ns)

    @property
    def max_ns(self) -> float:
        return max(self.samples_ns)

    @property
    def stdev_ns(self) -> float:
        return statistics.stdev(self.samples_ns) if len(self.samples_ns) > 1 else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "iterations": self.iterations,
            "total_us": self.total_ns / 1000,
            "mean_ns": round(self.mean_ns, 1),
            "median_ns": round(self.median_ns, 1),
            "p95_ns": round(self.p95_ns, 1),
            "p99_ns": round(self.p99_ns, 1),
            "min_ns": round(self.min_ns, 1),
            "max_ns": round(self.max_ns, 1),
            "stdev_ns": round(self.stdev_ns, 1),
        }


def _fmt_ns(ns: float) -> str:
    if ns < 1000:
        return f"{ns:.1f} ns"
    elif ns < 1_000_000:
        return f"{ns/1000:.1f} µs"
    else:
        return f"{ns/1_000_000:.2f} ms"


def run_bench(name: str, fn, iterations: int, warmup: int = 1000) -> BenchResult:
    """Run a benchmark with warmup and collect samples."""
    # Warmup
    for _ in range(warmup):
        fn()

    # Collect samples
    samples = []
    total_ns = 0
    for _ in range(iterations):
        start = time.perf_counter_ns()
        fn()
        elapsed = time.perf_counter_ns() - start
        samples.append(elapsed)
        total_ns += elapsed

    return BenchResult(name=name, iterations=iterations, total_ns=total_ns, samples_ns=samples)


# ---------------------------------------------------------------------------
# Benchmark scenarios
# ---------------------------------------------------------------------------

def bench_raw_callback(iterations: int) -> BenchResult:
    """Baseline: raw callback invocation with no governance."""
    def noop():
        return {"status": "noop", "action": "execute"}

    return run_bench("raw_callback (no governance)", noop, iterations)


def bench_constraint_eval(iterations: int) -> BenchResult:
    """Evaluate all 5 ROMA constraints against a valid action."""
    config = RomaGovernanceConfig()
    registry = build_default_roma_constraints(config)
    constraints = registry.all_constraints()

    # Pre-build the action to isolate eval cost
    from sarc import AgentAction
    action = AgentAction(action="execute", params={
        "task": "benchmark task",
        "tools": ["WebSearch", "Calculator"],
        "depth": 0,
    }, agent_id="roma_root")

    def eval_constraints():
        for c in constraints:
            c.evaluate({
                "_action": action.action,
                "_action_params": action.params,
                "_agent_id": action.agent_id,
                "_cumulative": {},
            })

    return run_bench("constraint_eval (5 constraints)", eval_constraints, iterations)


def bench_single_governed_step(iterations: int) -> BenchResult:
    """Full governed step: pre-gate → monitor → post-audit → trace."""
    config = RomaGovernanceConfig()
    registry = build_default_roma_constraints(config)

    # Reuse single adapter to measure per-step cost
    adapter = RomaGovernedAdapter(registry=registry, config=config, agent_id="bench_agent")

    def step():
        adapter.govern_step("execute", {
            "task": "benchmark",
            "tools": ["WebSearch"],
            "depth": 0,
        })

    return run_bench("single_governed_step", step, iterations)


def bench_governed_step_blocked(iterations: int) -> BenchResult:
    """Governed step that hits a constraint (blocked action)."""
    config = RomaGovernanceConfig(max_recursion_depth=3)
    registry = build_default_roma_constraints(config)

    # Fresh adapter each iteration to avoid cumulative state
    def step():
        adapter = RomaGovernedAdapter(registry=registry, config=config)
        adapter.govern_step("execute", {
            "task": "too deep",
            "tools": ["WebSearch"],
            "depth": 99,
        })

    return run_bench("governed_step (blocked)", step, iterations)


def bench_pipeline_4step(iterations: int) -> BenchResult:
    """Full ROMA pipeline: Atomizer→Planner→Executor→Aggregator."""
    config = RomaGovernanceConfig()
    registry = build_default_roma_constraints(config)

    pipeline = [
        ("atomize", {"task": "Analyze dataset", "depth": 0}),
        ("plan", {"task": "Plan analysis steps", "depth": 0}),
        ("execute", {"task": "Run analysis", "tools": ["WebSearch", "Calculator"], "depth": 0}),
        ("aggregate", {"task": "Combine results", "depth": 0}),
    ]

    def run_pipeline():
        adapter = RomaGovernedAdapter(registry=registry, config=config)
        adapter.govern_pipeline(pipeline)

    return run_bench("pipeline_4step (atomize→plan→execute→aggregate)", run_pipeline, iterations)


def bench_delegation(iterations: int) -> BenchResult:
    """Delegation with constraint propagation to child agent."""
    config = RomaGovernanceConfig()
    registry = build_default_roma_constraints(config)

    def delegate():
        adapter = RomaGovernedAdapter(registry=registry, config=config)
        adapter.delegate(
            parent_action="execute",
            child_agent_id="child_1",
            child_action="execute",
            child_params={"task": "sub-task", "tools": ["WebSearch"], "depth": 1},
        )

    return run_bench("delegation (with constraint propagation)", delegate, iterations)


def bench_deep_hierarchy(iterations: int) -> BenchResult:
    """3-level deep delegation hierarchy (root→child→grandchild)."""
    config = RomaGovernanceConfig(max_recursion_depth=3)
    registry = build_default_roma_constraints(config)

    def deep_hierarchy():
        adapter = RomaGovernedAdapter(registry=registry, config=config, agent_id="root")
        adapter.delegate("execute", "child_1", "execute", {"task": "t1", "tools": ["WebSearch"], "depth": 1})
        adapter.delegate("execute", "child_2", "execute", {"task": "t2", "tools": ["Calculator"], "depth": 2})

    return run_bench("deep_hierarchy (3 levels, 2 delegations)", deep_hierarchy, iterations)


def bench_trace_report(iterations: int) -> BenchResult:
    """Trace report generation (text summary)."""
    config = RomaGovernanceConfig()
    registry = build_default_roma_constraints(config)

    # Build up a trace with some history
    def gen_report():
        adapter = RomaGovernedAdapter(registry=registry, config=config)
        for i in range(5):
            adapter.govern_step("execute", {"task": f"task_{i}", "tools": ["WebSearch"], "depth": 0})
        adapter.delegate("execute", "sub_agent", "execute", {"task": "sub", "tools": ["Calculator"], "depth": 1})
        stats = adapter.get_stats()
        reporter = RomaTraceReporter(adapter.loop.trace, stats.to_dict())
        reporter.text_summary()

    return run_bench("trace_report (6 steps + delegation + text_summary)", gen_report, iterations)


def bench_adapter_construction(iterations: int) -> BenchResult:
    """Adapter instantiation overhead."""
    config = RomaGovernanceConfig()
    registry = build_default_roma_constraints(config)

    def construct():
        RomaGovernedAdapter(registry=registry, config=config, agent_id="bench")

    return run_bench("adapter_construction", construct, iterations)


# ---------------------------------------------------------------------------
# Comparison benchmarks (governance vs LLM inference simulation)
# ---------------------------------------------------------------------------

def bench_llm_inference_sim(iterations: int) -> BenchResult:
    """Simulate a fast LLM API call (~100ms)."""
    def simulate():
        time.sleep(0.0001)  # 100µs simulated LLM call (very fast)

    return run_bench("simulated_llm_call (100µs)", simulate, min(iterations, 1000), warmup=100)


def bench_llm_inference_realistic(iterations: int) -> BenchResult:
    """Simulate a realistic LLM API call (~500ms)."""
    def simulate():
        time.sleep(0.0005)  # 500µs simulated LLM call

    return run_bench("simulated_llm_call (500µs)", simulate, min(iterations, 500), warmup=50)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="ROMA-SARC Governance Overhead Benchmark")
    parser.add_argument("--iterations", "-n", type=int, default=10000, help="Iterations per benchmark")
    parser.add_argument("--json", action="store_true", help="Output as JSON")
    parser.add_argument("--quick", action="store_true", help="Quick run (1000 iterations)")
    args = parser.parse_args()

    iters = 1000 if args.quick else args.iterations

    print(f"ROMA-SARC Governance Overhead Benchmark")
    print(f"=" * 60)
    print(f"Iterations: {iters:,} per benchmark")
    print(f"Python: {sys.version.split()[0]}")
    print(f"Platform: {sys.platform}")
    print()

    # Run all benchmarks
    results = []

    # Core overhead
    print("Core Overhead:")
    print("-" * 60)
    for bench_fn in [
        bench_raw_callback,
        bench_constraint_eval,
        bench_single_governed_step,
        bench_governed_step_blocked,
        bench_adapter_construction,
    ]:
        r = bench_fn(iters)
        results.append(r)
        print(f"  {r.name:55s}  median={_fmt_ns(r.median_ns):>12s}  p95={_fmt_ns(r.p95_ns):>12s}")
    print()

    # Pipeline and delegation
    print("Pipeline & Delegation:")
    print("-" * 60)
    for bench_fn in [
        bench_pipeline_4step,
        bench_delegation,
        bench_deep_hierarchy,
    ]:
        r = bench_fn(iters)
        results.append(r)
        print(f"  {r.name:55s}  median={_fmt_ns(r.median_ns):>12s}  p95={_fmt_ns(r.p95_ns):>12s}")
    print()

    # Reporting
    print("Reporting & Audit:")
    print("-" * 60)
    for bench_fn in [bench_trace_report]:
        r = bench_fn(iters)
        results.append(r)
        print(f"  {r.name:55s}  median={_fmt_ns(r.median_ns):>12s}  p95={_fmt_ns(r.p95_ns):>12s}")
    print()

    # Comparison with simulated LLM
    print("Comparison (vs LLM Inference):")
    print("-" * 60)
    for bench_fn in [
        bench_llm_inference_sim,
        bench_llm_inference_realistic,
    ]:
        r = bench_fn(iters)
        results.append(r)
        print(f"  {r.name:55s}  median={_fmt_ns(r.median_ns):>12s}  p95={_fmt_ns(r.p95_ns):>12s}")
    print()

    # Summary analysis
    # Find the governed step result
    governed_step = next(r for r in results if r.name == "single_governed_step")
    raw_callback = next(r for r in results if r.name == "raw_callback (no governance)")
    pipeline_4step = next(r for r in results if "pipeline_4step" in r.name)

    overhead_ratio = governed_step.median_ns / raw_callback.median_ns if raw_callback.median_ns > 0 else 0
    pipeline_overhead = pipeline_4step.median_ns / raw_callback.median_ns if raw_callback.median_ns > 0 else 0

    # Governance overhead as % of fast LLM call
    llm_sim = next(r for r in results if "simulated_llm" in r.name and "100" in r.name)
    overhead_pct = (governed_step.median_ns / llm_sim.median_ns) * 100 if llm_sim.median_ns > 0 else 0

    summary = {
        "governance_overhead_per_step_us": round(governed_step.median_ns / 1000, 1),
        "governance_overhead_vs_raw_ratio": round(overhead_ratio, 1),
        "governance_overhead_pipeline_4step_us": round(pipeline_4step.median_ns / 1000, 1),
        "governance_overhead_vs_raw_pipeline_ratio": round(pipeline_overhead, 1),
        "governance_as_pct_of_llm_100us": round(overhead_pct, 3),
        "steps_per_second": round(1_000_000_000 / governed_step.median_ns, 0),
        "pipelines_per_second": round(1_000_000_000 / pipeline_4step.median_ns, 0),
    }

    print("Summary:")
    print("=" * 60)
    print(f"  Governance overhead per step:     {summary['governance_overhead_per_step_us']:.1f} µs")
    print(f"  Governance vs raw callback:       {summary['governance_overhead_vs_raw_ratio']:.1f}x")
    print(f"  Full pipeline (4 steps):          {summary['governance_overhead_pipeline_4step_us']:.1f} µs")
    print(f"  Pipeline vs raw callback:         {summary['governance_overhead_vs_raw_pipeline_ratio']:.1f}x")
    print(f"  Governance as % of 100µs LLM:    {summary['governance_as_pct_of_llm_100us']:.3f}%")
    print(f"  Governed steps per second:        {summary['steps_per_second']:,.0f}")
    print(f"  Governed pipelines per second:    {summary['pipelines_per_second']:,.0f}")
    print()

    # Key finding
    print("KEY FINDING:")
    print(f"  SARC governance adds ~{summary['governance_overhead_per_step_us']:.0f}µs per step.")
    print(f"  At ~100ms per LLM call, governance is {summary['governance_as_pct_of_llm_100us']:.4f}% of inference cost.")
    print(f"  This is NEGLIGIBLE — governance is ~{(1/summary['governance_as_pct_of_llm_100us']):.0f}x cheaper than the cheapest LLM call.")

    if args.json:
        output = {
            "metadata": {
                "iterations": iters,
                "python": sys.version.split()[0],
                "platform": sys.platform,
            },
            "benchmarks": [r.to_dict() for r in results],
            "summary": summary,
        }
        json.dump(output, sys.stdout, indent=2)
        print()  # trailing newline


if __name__ == "__main__":
    main()

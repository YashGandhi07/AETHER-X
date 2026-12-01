"""Compares two saved benchmark experiments.

Only like-for-like experiments are compared: the same workload on the same
input size, timed in the same unit. Everything else that differs between the
two (threads, host, compiler build, run settings) is listed next to the
result, because any of it can explain a difference in time.

The observed differences come straight from the engine's statistics. Whether
a difference is statistically supported is decided separately, with a
two-sided Mann-Whitney U test on the timing samples: it makes no assumption
about the shape of the timing distribution, which for benchmarks is usually
skewed by occasional slow samples. The test treats samples as independent;
samples from one run share that run's conditions (thermal state, background
load), so a significant result still says nothing about why the times differ.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal, Optional

from .models import (
    BenchmarkComparisonResponse,
    BenchmarkRunResponse,
    ComparedExperimentModel,
    ComparisonDifferenceModel,
    ComparisonResultModel,
    ComparisonTestModel,
)

ALPHA = 0.05
MIN_SAMPLES = 5          # with fewer per side the test has almost no power
EXACT_TEST_MAX_N = 20    # the exact distribution is cheap up to here
NOISY_CV_PERCENT = 10.0

Verdict = Literal["faster", "slower", "no_significant_difference", "insufficient_samples"]
Category = Literal["configuration", "environment", "engine_build"]


@dataclass(frozen=True)
class TestResult:
    method: Literal["mann_whitney_exact", "mann_whitney_normal"]
    p_value: float
    probability_candidate_faster: float


def compare(baseline: BenchmarkRunResponse, candidate: BenchmarkRunResponse) -> BenchmarkComparisonResponse:
    incompatibilities = _incompatibilities(baseline, candidate)
    differences = _differences(baseline, candidate)
    result = None
    if not incompatibilities:
        base, cand = baseline.result.statistics, candidate.result.statistics
        samples_a, samples_b = baseline.result.samples_ms, candidate.result.samples_ms
        test = mann_whitney(samples_a, samples_b) if min(len(samples_a), len(samples_b)) >= MIN_SAMPLES else None
        result = ComparisonResultModel(
            median_difference_ms=cand.median - base.median,
            median_change_percent=_percent_change(base.median, cand.median),
            mean_difference_ms=cand.mean - base.mean,
            mean_change_percent=_percent_change(base.mean, cand.mean),
            speedup=base.median / cand.median if cand.median > 0 else None,
            test=None if test is None else ComparisonTestModel(
                method=test.method, p_value=test.p_value, alpha=ALPHA,
                probability_candidate_faster=test.probability_candidate_faster),
            verdict=_verdict(test, base.median, cand.median),
        )
    return BenchmarkComparisonResponse(
        baseline=_summary(baseline), candidate=_summary(candidate),
        comparable=not incompatibilities, incompatibilities=incompatibilities, differences=differences,
        result=result, notes=_notes(baseline, candidate, differences, result) if result else [], time_unit="ms",
    )


def coefficient_of_variation_percent(run: BenchmarkRunResponse) -> Optional[float]:
    stats = run.result.statistics
    return None if stats.stddev is None or stats.mean <= 0 else 100 * stats.stddev / stats.mean


def _summary(run: BenchmarkRunResponse) -> ComparedExperimentModel:
    result = run.result
    return ComparedExperimentModel(
        experiment_id=result.experiment_id, run_id=run.run_id, workload=result.workload,
        input_size=result.input_size, thread_count=result.thread_count, timestamp_utc=result.timestamp_utc,
        iterations_per_sample=result.iterations_per_sample, statistics=result.statistics,
        coefficient_of_variation_percent=coefficient_of_variation_percent(run), samples_ms=result.samples_ms,
        cpu_model=run.host.cpu_model, build_type=run.engine_build.build_type,
    )


# ---------- comparability ----------


def _incompatibilities(baseline: BenchmarkRunResponse, candidate: BenchmarkRunResponse) -> list[str]:
    a, b = baseline.result, candidate.result
    problems = []
    if a.experiment_id == b.experiment_id:
        problems.append("Both sides are the same experiment.")
    if a.workload != b.workload:
        problems.append(f"Different workloads ({a.workload} vs {b.workload}) do different work per call.")
    if a.input_size != b.input_size:
        problems.append(f"Different input sizes ({a.input_size:,} vs {b.input_size:,} elements).")
    if baseline.time_unit != candidate.time_unit:
        problems.append(f"Different time units ({baseline.time_unit} vs {candidate.time_unit}).")
    return problems


def _differences(baseline: BenchmarkRunResponse,
                 candidate: BenchmarkRunResponse) -> list[ComparisonDifferenceModel]:
    def fields(run: BenchmarkRunResponse) -> dict[tuple[Category, str], Any]:
        result, host, build = run.result, run.host, run.engine_build
        return {
            ("configuration", "thread_count"): result.thread_count,
            ("configuration", "iterations_per_sample"): result.iterations_per_sample,
            ("configuration", "measured_runs"): result.config.measured_runs,
            ("configuration", "warmup_runs"): result.config.warmup_runs,
            ("configuration", "min_sample_ms"): result.config.min_sample_ms,
            ("environment", "cpu_model"): host.cpu_model,
            ("environment", "architecture"): host.architecture,
            ("environment", "os_version"): host.os_version,
            ("environment", "logical_cpus"): host.logical_cpus,
            ("environment", "memory_bytes"): host.memory_bytes,
            ("environment", "process_translated"): host.process_translated,
            ("engine_build", "compiler"): f"{build.compiler_id} {build.compiler_version}",
            ("engine_build", "build_type"): build.build_type,
            ("engine_build", "cmake_cxx_flags"): build.cmake_cxx_flags,
            ("engine_build", "assertions_enabled"): build.assertions_enabled,
        }

    before, after = fields(baseline), fields(candidate)
    return [ComparisonDifferenceModel(category=category, field=name, baseline=_text(before[category, name]),
                                      candidate=_text(after[category, name]))
            for category, name in before if before[category, name] != after[category, name]]


def _text(value: Any) -> Optional[str]:
    return None if value is None else str(value).lower() if isinstance(value, bool) else str(value)


# ---------- results ----------


def _percent_change(before: float, after: float) -> Optional[float]:
    return None if before <= 0 else 100 * (after - before) / before


def _verdict(test: Optional[TestResult], base_median: float, cand_median: float) -> Verdict:
    if test is None:
        return "insufficient_samples"
    if test.p_value >= ALPHA or cand_median == base_median:
        return "no_significant_difference"
    return "faster" if cand_median < base_median else "slower"


def _notes(baseline: BenchmarkRunResponse, candidate: BenchmarkRunResponse,
           differences: list[ComparisonDifferenceModel], result: ComparisonResultModel) -> list[str]:
    notes = []
    if result.verdict in ("faster", "slower"):
        notes.append("Each side is one run, and samples within a run share its conditions rather than being "
                     "independent, so the p-value understates the uncertainty. Repeat both experiments "
                     "before treating this as a reliable change.")
    for side, run in (("baseline", baseline), ("candidate", candidate)):
        cv = coefficient_of_variation_percent(run)
        if cv is not None and cv > NOISY_CV_PERCENT:
            notes.append(f"The {side} is noisy (coefficient of variation {cv:.1f} %); "
                         "a rerun may change the result.")
        if run.engine_build.build_type != "Release" or run.engine_build.assertions_enabled:
            notes.append(f"The {side} engine was not an optimized Release build without assertions, "
                         "so its times do not reflect optimized code.")
        if run.host.process_translated:
            notes.append(f"The {side} ran under Rosetta 2 translation.")
    changed = {d.category for d in differences}
    if not differences:
        notes.append("No recorded setting differs between the two experiments, so any difference comes from "
                     "conditions during each run (thermal state, background load, scheduling), not from a "
                     "change in code or configuration.")
    if "environment" in changed:
        notes.append("The experiments ran on different hosts or OS versions; that alone can explain a difference.")
    if "engine_build" in changed:
        notes.append("The engine was compiled differently for each experiment.")
    return notes


# ---------- Mann-Whitney U ----------


def mann_whitney(baseline: list[float], candidate: list[float]) -> TestResult:
    """Two-sided test of whether one side's samples tend to be smaller."""
    n1, n2 = len(baseline), len(candidate)
    ranks = _ranks(baseline + candidate)
    u_baseline = sum(ranks[:n1]) - n1 * (n1 + 1) / 2      # pairs where the baseline sample is larger
    faster = sum(1.0 if b < a else 0.5 if b == a else 0.0 for a in baseline for b in candidate) / (n1 * n2)
    ties = len(set(baseline + candidate)) < n1 + n2
    if not ties and max(n1, n2) <= EXACT_TEST_MAX_N:
        p = _exact_two_sided_p(n1, n2, u_baseline)
        method: Literal["mann_whitney_exact", "mann_whitney_normal"] = "mann_whitney_exact"
    else:
        p = _normal_two_sided_p(n1, n2, u_baseline, baseline + candidate)
        method = "mann_whitney_normal"
    return TestResult(method, min(1.0, p), faster)


def _ranks(values: list[float]) -> list[float]:
    """1-based ranks; tied values share the average of their ranks."""
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start
        while end + 1 < len(order) and values[order[end + 1]] == values[order[start]]:
            end += 1
        for position in range(start, end + 1):
            ranks[order[position]] = (start + end) / 2 + 1
        start = end + 1
    return ranks


@lru_cache(maxsize=None)
def _u_counts(n1: int, n2: int) -> tuple[int, ...]:
    """How many arrangements of n1 + n2 distinct values give each U from 0 to n1*n2."""
    if n1 == 0 or n2 == 0:
        return (1,)
    # The largest value belongs to either side: if to side 1, it beats all n2 others.
    with_largest_in_1, with_largest_in_2 = _u_counts(n1 - 1, n2), _u_counts(n1, n2 - 1)
    counts = [0] * (n1 * n2 + 1)
    for u, count in enumerate(with_largest_in_1):
        counts[u + n2] += count
    for u, count in enumerate(with_largest_in_2):
        counts[u] += count
    return tuple(counts)


def _exact_two_sided_p(n1: int, n2: int, u: float) -> float:
    counts = _u_counts(n1, n2)
    total = sum(counts)
    tail = min(u, n1 * n2 - u)                    # the distribution is symmetric
    return 2 * sum(counts[: int(tail) + 1]) / total


def _normal_two_sided_p(n1: int, n2: int, u: float, values: list[float]) -> float:
    n = n1 + n2
    tie_term = sum(t ** 3 - t for t in _tie_sizes(values))
    variance = n1 * n2 / 12 * ((n + 1) - tie_term / (n * (n - 1)))
    if variance <= 0:
        return 1.0                                 # every sample identical
    z = max(0.0, abs(u - n1 * n2 / 2) - 0.5) / math.sqrt(variance)   # continuity correction
    return math.erfc(z / math.sqrt(2))


def _tie_sizes(values: list[float]) -> list[int]:
    counts: dict[float, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return [count for count in counts.values() if count > 1]

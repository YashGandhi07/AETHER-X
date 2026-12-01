"""Benchmark comparison: comparability rules, observed differences and the
Mann-Whitney U test. All samples are SYNTHETIC, chosen to make the expected
outcome obvious; none is a measurement."""

from __future__ import annotations

import itertools
import math

import pytest

from aether_api.benchmarks import to_response
from aether_api.comparison import _exact_two_sided_p, _ranks, compare, mann_whitney
from aether_api.models import BenchmarkRunRequest, BenchmarkRunResponse

from .fixtures import synthetic_profile_run

REQUEST = BenchmarkRunRequest(workload="vector_add", size=4096)
SLOW = [10.0, 10.2, 10.1, 10.3, 9.9, 10.4, 10.05, 10.25]
FAST = [8.0, 8.1, 7.9, 8.2, 8.05, 8.3, 7.8, 8.15]


def _run(samples: list[float], **kwargs: object) -> BenchmarkRunResponse:
    return to_response(REQUEST, synthetic_profile_run(samples, **kwargs))  # type: ignore[arg-type]


# ---------- the statistics ----------


@pytest.mark.parametrize("n1, n2", [(3, 3), (4, 5), (5, 5), (6, 4)])
def test_exact_p_values_match_brute_force_enumeration(n1: int, n2: int) -> None:
    total = n1 + n2
    u_values = []
    for chosen in itertools.combinations(range(total), n1):       # ranks held by side 1
        u_values.append(sum(chosen) + n1 - n1 * (n1 + 1) / 2)
    for u in range(n1 * n2 + 1):
        tail = min(u, n1 * n2 - u)
        expected = 2 * sum(1 for v in u_values if v <= tail) / len(u_values)
        assert math.isclose(min(1.0, _exact_two_sided_p(n1, n2, u)), min(1.0, expected))


def test_ranks_average_ties() -> None:
    assert _ranks([3.0, 1.0, 3.0, 2.0]) == [3.5, 1.0, 3.5, 2.0]


def test_complete_separation_is_significant_and_every_pair_agrees() -> None:
    test = mann_whitney(SLOW, FAST)
    assert test.method == "mann_whitney_exact"
    assert test.p_value == pytest.approx(2 / math.comb(16, 8))
    assert test.probability_candidate_faster == 1.0


def test_ties_and_large_samples_use_the_normal_approximation() -> None:
    assert mann_whitney([1.0, 1.0, 2.0, 3.0, 4.0], [1.0, 2.0, 2.0, 3.0, 5.0]).method == "mann_whitney_normal"
    assert mann_whitney([float(i) for i in range(30)],
                        [i + 0.5 for i in range(30)]).method == "mann_whitney_normal"


def test_identical_samples_show_no_difference() -> None:
    test = mann_whitney([2.0] * 6, [2.0] * 6)
    assert test.p_value == 1.0 and test.probability_candidate_faster == 0.5


# ---------- comparing experiments ----------


def test_a_clearly_faster_candidate() -> None:
    comparison = compare(_run(SLOW), _run(FAST))
    result = comparison.result
    assert comparison.comparable and result is not None and result.verdict == "faster"
    assert result.median_difference_ms == pytest.approx(8.075 - 10.15)
    assert result.median_change_percent == pytest.approx(100 * (8.075 - 10.15) / 10.15)
    assert result.speedup == pytest.approx(10.15 / 8.075)
    assert result.test is not None and result.test.p_value < 0.05


def test_a_clearly_slower_candidate() -> None:
    result = compare(_run(FAST), _run(SLOW)).result
    assert result is not None and result.verdict == "slower" and result.speedup < 1  # type: ignore[operator]


def test_overlapping_samples_are_not_called_a_difference() -> None:
    result = compare(_run([1.0, 3.0, 5.0, 7.0, 9.0, 11.0]), _run([2.0, 4.0, 6.0, 8.0, 10.0, 12.0])).result
    assert result is not None and result.verdict == "no_significant_difference"
    assert result.median_difference_ms == pytest.approx(1.0)       # observed, but not supported


def test_too_few_samples_give_an_observation_without_a_verdict() -> None:
    result = compare(_run([10.0, 10.1, 10.2, 10.3]), _run([8.0, 8.1, 8.2, 8.3])).result
    assert result is not None and result.test is None and result.verdict == "insufficient_samples"
    assert result.median_difference_ms == pytest.approx(-2.0)


@pytest.mark.parametrize("candidate_kwargs, reason", [
    ({"workload": "vector_add_parallel"}, "Different workloads"),
    ({"input_size": 8192}, "Different input sizes"),
])
def test_unlike_experiments_are_not_compared(candidate_kwargs: dict[str, object], reason: str) -> None:
    comparison = compare(_run(SLOW), _run(FAST, **candidate_kwargs))
    assert not comparison.comparable and comparison.result is None and comparison.notes == []
    assert any(reason in problem for problem in comparison.incompatibilities)


def test_an_experiment_is_not_compared_with_itself() -> None:
    run = _run(SLOW)
    comparison = compare(run, run)
    assert not comparison.comparable and "same experiment" in comparison.incompatibilities[0]


def test_setting_differences_are_listed_with_their_caveats() -> None:
    baseline = _run(SLOW)
    candidate = _run(FAST, threads=4, system={"cpu_model": "TEST_FIXTURE other CPU"},
                     build={"build_type": "Debug"})
    comparison = compare(baseline, candidate)
    changed = {(d.category, d.field): (d.baseline, d.candidate) for d in comparison.differences}
    assert changed[("configuration", "thread_count")] == ("1", "4")
    assert changed[("environment", "cpu_model")][1] == "TEST_FIXTURE other CPU"
    assert changed[("engine_build", "build_type")] == ("Release", "Debug")
    notes = " ".join(comparison.notes)
    assert "not an optimized Release build" in notes and "different hosts" in notes
    assert "compiled differently" in notes


def test_a_supported_difference_is_not_presented_as_a_reliable_change() -> None:
    notes = " ".join(compare(_run(SLOW), _run(FAST)).notes)
    assert "understates the uncertainty" in notes and "Repeat both experiments" in notes
    overlapping = compare(_run([1.0, 3.0, 5.0, 7.0, 9.0, 11.0]), _run([2.0, 4.0, 6.0, 8.0, 10.0, 12.0]))
    assert not any("understates" in note for note in overlapping.notes)


def test_identical_settings_attribute_differences_to_run_conditions() -> None:
    comparison = compare(_run(SLOW), _run(FAST))
    assert comparison.differences == []
    assert any("conditions during each run" in note for note in comparison.notes)


def test_noisy_experiments_are_flagged() -> None:
    noisy = [1.0, 3.0, 1.2, 2.8, 1.1, 3.1]
    comparison = compare(_run(noisy), _run(noisy))
    assert comparison.baseline.coefficient_of_variation_percent > 10  # type: ignore[operator]
    assert any("noisy" in note for note in comparison.notes)

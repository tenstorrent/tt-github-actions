# SPDX-FileCopyrightText: (c) 2026 Tenstorrent AI ULC
#
# SPDX-License-Identifier: Apache-2.0
"""A graded tt-armory report (tti_report.json with metadata.armory_version): one benchmark_run per measured test."""

import copy

import pytest
from unittest.mock import MagicMock

import shared
from benchmark import ArmoryBenchmarkDataMapper, ShieldBenchmarkDataMapper, _get_mapper

LOAD_TEST = {
    "test_name": "text-perf/i128-o32-c4",
    "status": "pass",
    "attempts": 2,
    "elapsed_seconds": 10.5,
    "name": "text-perf/i128-o32-c4",
    "completed_requests": 7,
    "failed_requests": 1,
    "ttft.mean": 40.0,
    "ttft.mean_threshold": 50.0,
    "ttft.mean_threshold_check": 2,
    "ttft.p50": 39.0,
    "ttft.p99": 60.0,
    "itl.p95": 4.5,
    "output_throughput": 480.0,
    "total_token_throughput": 2400.0,
    "tput_user": 120.0,
    "a_new_metric.p90": 3.0,
    "requests.failed": 1,
    "requests.failed_threshold": 1,
    "requests.failed_threshold_check": 2,
}
SWEEP_POINT_AT_MAX = {
    "test_name": "text-perf/i256-o64-cmax",
    "status": "pass",
    "attempts": 1,
    "elapsed_seconds": 5.0,
    "name": "text-perf/i256-o64-cmax (concurrency 9)",
    "request_throughput": 2.0,
}
EVAL = {
    "test_name": "gsm8k",
    "status": "fail",
    "attempts": 1,
    "elapsed_seconds": 13.5,
    "reason": "score 0.75 is below 0.9",
    "task_name": "gsm8k/gsm8k",
    "score": 75.0,
    "exact_match": 0.75,
    "exact_match_baseline": 0.9,
    "exact_match_baseline_check": 3,
    "exact_match_baseline_rule": "tolerance",
}
HARBOR = {
    "test_name": "terminal-bench",
    "status": "skip",
    "attempts": 1,
    "elapsed_seconds": 90.0,
    "name": "terminal-bench",
    "mean_reward": 0.5,
    "mean_reward_all_trials": 0.25,
    "n_trials": 4,
}
TRACES = {
    "test_name": "agentx-traces",
    "status": "pass",
    "attempts": 1,
    "elapsed_seconds": 300.0,
    "name": "agentx-traces/full",
    "completed_requests": 20,
    "failed_requests": 2,
    "ttft.p50": 800.0,
    "ttft.p90": 1500.0,
    "output_throughput": 160.0,
    "tput_user.mean": 30.0,
    "isl.mean": 9000.0,
}
SMOKE = {
    "test_name": "endpoint-smoke",
    "status": "pass",
    "attempts": 1,
    "elapsed_seconds": 1.0,
    "name": "endpoint-smoke",
    "models_listed": 1,
    "answers_check": 2,
}
ERROR = {
    "test_name": "ifeval",
    "status": "error",
    "attempts": 3,
    "elapsed_seconds": 2.0,
    "reason": "the harness exited with 1",
    "name": "ifeval",
}
REPORT = {
    "metadata": {
        "report_id": "armory-20260102-030405-abcdef",
        "model_name": "example-model",
        "model_repo": "example-org/example-model",
        "device": "example-device",
        "model_impl": "example-impl",
        "armory_version": "1.2.3",
    },
    "sections": [
        {"kind": "endpoint_smoke", "id": "smoke__models", "data": {"records": [SMOKE]}},
        {"kind": "benchmarks", "id": "text-perf__load", "data": {"records": [LOAD_TEST, SWEEP_POINT_AT_MAX]}},
        {"kind": "evals", "id": "gsm8k__gsm8k", "data": {"evals_summary": [EVAL]}},
        {"kind": "agentic", "id": "terminal-bench__harbor", "data": {"records": [HARBOR]}},
        {"kind": "agentic_traces", "id": "agentx-traces__replay", "data": {"records": [TRACES]}},
        {"kind": "records", "id": "ifeval__armory_errors", "data": {"records": [ERROR]}},
    ],
    "acceptance_criteria": False,
    "acceptance_blockers": {"gsm8k": "score 0.75 is below 0.9", "ifeval": "the harness exited with 1"},
}


@pytest.fixture(autouse=True)
def clean_failure_flag():
    shared.reset_failure()
    yield
    shared.reset_failure()


@pytest.fixture
def runs():
    pipeline = MagicMock(
        project="tt-shield",
        pipeline_start_ts="2026-01-02T03:00:30Z",
        pipeline_end_ts="2026-01-02T03:21:00Z",
        git_commit_hash="a" * 40,
        pipeline_submission_ts="2026-01-02T03:00:00Z",
        git_branch_name="main",
        github_pipeline_id=40000000001,
        github_pipeline_link="https://github.com/tenstorrent/tt-shield/actions/runs/40000000001",
        git_author="An Author",
    )
    pipeline.jobs = [
        MagicMock(
            github_job_id=7,
            job_start_ts="2026-01-02T03:01:00Z",
            job_end_ts="2026-01-02T03:20:00Z",
            docker_image=None,
            host_name="a-runner",
        )
    ]
    mapper = _get_mapper("tt-shield", REPORT)
    return mapper.map_benchmark_data(pipeline, 7, copy.deepcopy(REPORT))


def run_of(runs, dataset_name):
    return next(run for run in runs if run.dataset_name == dataset_name)


def measured(run):
    return {m.name: m.value for m in run.measurements}


def test_only_a_report_of_armory_gets_the_mapper():
    assert type(_get_mapper("tt-shield", REPORT)) is ArmoryBenchmarkDataMapper
    assert type(_get_mapper("tt-shield", {"metadata": {"model_name": "m"}})) is ShieldBenchmarkDataMapper


def test_one_run_per_measured_test_and_the_acceptance_run(runs):
    # Not the smoke check, and not the test that ended in an error: they measured nothing.
    assert [(run.run_type, run.dataset_name) for run in runs] == [
        ("benchmark", "text-perf/i128-o32-c4"),
        ("benchmark", "text-perf/i256-o64-cmax (concurrency 9)"),
        ("eval", "gsm8k/gsm8k"),
        ("eval", "terminal-bench"),
        ("agentic_traces", "agentx-traces/full"),
        ("acceptance_criteria", None),
    ]
    assert {run.ml_model_name for run in runs} == {"example-org/example-model"}
    assert not shared.is_failure()


@pytest.mark.parametrize(
    "dataset_name, expected",
    [
        (
            "text-perf/i128-o32-c4",
            {
                "elapsed_seconds": 10.5,
                "num_successful": 7,
                "failed_requests": 1,
                "num_requests": 8,
                "mean_ttft_ms": 40.0,
                "p50_ttft": 39.0,
                "p99_ttft": 60.0,
                "p95_itl_ms": 4.5,
                "tps_output_throughput": 480.0,
                "tps_total_throughput": 2400.0,
                "tput_user": 120.0,
                "p90_a_new_metric": 3.0,
            },
        ),
        ("gsm8k/gsm8k", {"elapsed_seconds": 13.5, "score": 75.0, "exact_match": 0.75, "accuracy_check": 3}),
        (
            "terminal-bench",
            {
                "elapsed_seconds": 90.0,
                "mean_reward": 0.5,
                "mean_reward_all_trials": 0.25,
                "n_trials": 4,
                "score": 25.0,
                "accuracy_check": 1,
            },
        ),
        (
            "agentx-traces/full",
            {
                "elapsed_seconds": 300.0,
                "completed": 20,
                "error_request_count": 2,
                "median_ttft_ms": 800.0,
                "p90_ttft_ms": 1500.0,
                "output_token_throughput": 160.0,
                "output_token_throughput_per_user": 30.0,
                "mean_isl": 9000.0,
            },
        ),
    ],
)
def test_measurements_have_the_names_the_tables_use(runs, dataset_name, expected):
    assert measured(run_of(runs, dataset_name)) == expected


@pytest.mark.parametrize(
    "dataset_name, expected",
    [
        ("text-perf/i128-o32-c4", (4, 128, 32)),
        ("text-perf/i256-o64-cmax (concurrency 9)", (9, 256, 64)),
        ("agentx-traces/full", (None, None, None)),
    ],
)
def test_the_name_of_a_point_gives_its_load_and_lengths(runs, dataset_name, expected):
    run = run_of(runs, dataset_name)
    assert (run.batch_size, run.input_sequence_length, run.output_sequence_length) == expected


def test_config_params_hold_the_verdict_and_the_limits(runs):
    assert run_of(runs, "gsm8k/gsm8k").config_params == {
        "report_section_kind": "evals",
        "armory_version": "1.2.3",
        "report_id": "armory-20260102-030405-abcdef",
        "model_impl": "example-impl",
        "test_name": "gsm8k",
        "status": "fail",
        "attempts": 1,
        "reason": "score 0.75 is below 0.9",
        "grading": {
            "exact_match_baseline": 0.9,
            "exact_match_baseline_check": 3,
            "exact_match_baseline_rule": "tolerance",
        },
    }

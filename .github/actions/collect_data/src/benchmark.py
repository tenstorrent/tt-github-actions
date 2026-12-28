# SPDX-FileCopyrightText: (c) 2024 Tenstorrent AI ULC
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import math
import os
import pathlib
import json
import re
from loguru import logger
from pydantic import ValidationError
from pydantic_models import BenchmarkMeasurement, CompleteBenchmarkRun
from shared import failure_happened
from abc import ABC, abstractmethod
from typing import List, Dict

"""
Generate benchmark data from perf reports.
"""


def _load_model_spec_json(model_spec_path: pathlib.Path) -> dict | None:
    """
    HINT: Temporary helper method to load model_spec JSON for Shield benchmarks.
    model_spec is not yet integrated into the main report schema.
    Until then, we load it separately from here.
    """
    try:
        with open(model_spec_path) as model_spec_file:
            model_spec_data = json.load(model_spec_file)
            return model_spec_data
    except Exception as e:
        logger.error(f"Failed to load model_spec from {model_spec_path}: {e}")
        return None


def create_json_from_report(pipeline, workflow_outputs_dir) -> List[CompleteBenchmarkRun]:

    results = []
    reports = _get_model_reports(workflow_outputs_dir, pipeline.github_pipeline_id)
    for job_id, report_paths in reports.items():
        # First, find and load model_spec file if it exists
        model_spec_data = None
        model_spec_path = next((path for path in report_paths if "model_spec" in path.name), None)
        if model_spec_path:
            report_paths.remove(model_spec_path)
            model_spec_data = _load_model_spec_json(model_spec_path)
        if model_spec_data:
            logger.info(f"Loaded model_spec for job: {job_id} from {model_spec_path}")

        for report_path in report_paths:
            with open(report_path) as report_file:
                report_data = json.load(report_file)
                benchmark_data = _map_benchmark_data(pipeline, job_id, report_data, model_spec_data)
                if benchmark_data:
                    results.extend(benchmark_data)
                    logger.info(f"Created benchmark data for job: {job_id} from report: {report_path}")
    return results


def get_benchmark_filename(report) -> str:
    ts = report.run_start_ts.strftime("%Y-%m-%dT%H:%M:%S%z")
    return f"benchmark_{report.github_pipeline_id}_{ts}.jsonl"


_REPORT_FILE_PREFIXES = (
    "report_",
    "model_spec_",
    "runtime_model_spec_",
    "benchmark_forge",
    "forge-benchmark",
)


def _get_model_reports(workflow_outputs_dir, workflow_run_id: int) -> Dict[int, List[pathlib.Path]]:
    """
    This function searches for perf reports in the artifacts directory
    and returns a mapping of job IDs to the paths of the perf reports.
    We expect that report filename is in format `<report_name>_<job_id>.json`.
    """
    job_paths_map = {}
    artifacts_dir = f"{workflow_outputs_dir}/{workflow_run_id}/artifacts"

    logger.info(f"Searching for perf reports in {artifacts_dir}")

    for root, _, files in os.walk(artifacts_dir):
        for file in files:
            if file.endswith(".json") and file.startswith(_REPORT_FILE_PREFIXES):
                logger.debug(f"Found perf report {file}")
                file_path = pathlib.Path(root) / file
                filename = file_path.name
                try:
                    job_id = int(filename.split(".")[-2].split("_")[-1])
                except ValueError:
                    logger.warning(f"Could not extract job ID from {filename}")
                    continue
                report_paths = job_paths_map.get(job_id, [])
                report_paths.append(file_path)
                job_paths_map[job_id] = report_paths
    return job_paths_map


class _BenchmarkDataMapper(ABC):
    @abstractmethod
    def map_benchmark_data(self, pipeline, job_id, report_data) -> CompleteBenchmarkRun | None:
        pass

    def _get_job(self, pipeline, job_id):
        """
        Retrieves the job object from the pipeline using the job ID.
        """
        job = next((job for job in pipeline.jobs if job.github_job_id == job_id), None)
        if job is None:
            logger.error(f"No job found with github_job_id: {job_id}")
        return job

    def _create_measurements(self, job, step_name, data, keys):
        """
        Creates BenchmarkMeasurement objects for the specified keys in the data.
        """
        _NON_NUMERIC = frozenset({"N/A", "n/a", "NA", "na", "Undefined", "undefined", ""})
        measurements = []
        for key in keys:
            if (
                key in data
                and data[key] is not None
                and (not isinstance(data[key], str) or data[key] not in _NON_NUMERIC)
            ):
                try:
                    measurement = BenchmarkMeasurement(
                        step_start_ts=job.job_start_ts,
                        step_end_ts=job.job_end_ts,
                        iteration=1,
                        step_name=step_name,
                        step_warm_up_num_iterations=None,
                        name=key,
                        value=data.get(key),
                        target=None,
                        device_power=None,
                        device_temperature=None,
                    )
                    measurements.append(measurement)
                except ValidationError as e:
                    failure_happened()
                    logger.error(
                        f"Validation error while creating BenchmarkMeasurement for key '{key}' "
                        f"with value {data.get(key)!r}: {e}",
                        exc_info=True,
                    )
                except Exception as e:
                    failure_happened()
                    logger.error(
                        f"Unexpected error while creating BenchmarkMeasurement for key '{key}' "
                        f"with value {data.get(key)!r}: {e}",
                        exc_info=True,
                    )
        return measurements

    def _create_complete_benchmark_run(
        self,
        pipeline,
        job,
        data,
        run_type,
        measurements,
        device_info,
        model_name,
        model_type=None,
        input_seq_length=None,
        output_seq_length=None,
        dataset_name=None,
        batch_size=None,
        config_params=None,
        docker_image=None,
    ):
        """
        Creates a CompleteBenchmarkRun object with the provided data and measurements.
        """
        return CompleteBenchmarkRun(
            run_start_ts=pipeline.pipeline_start_ts,
            run_end_ts=pipeline.pipeline_end_ts,
            run_type=run_type,
            git_repo_name=pipeline.project,
            git_commit_hash=pipeline.git_commit_hash,
            git_commit_ts=pipeline.pipeline_submission_ts,
            git_branch_name=pipeline.git_branch_name,
            github_pipeline_id=pipeline.github_pipeline_id,
            github_pipeline_link=pipeline.github_pipeline_link,
            github_job_id=job.github_job_id,
            user_name=pipeline.git_author,
            docker_image=job.docker_image or docker_image,
            device_hostname=job.host_name,
            device_ip=None,
            device_info=(
                device_info if isinstance(device_info, dict) or device_info is None else {"device_name": device_info}
            ),
            ml_model_name=model_name,
            ml_model_type=model_type,
            num_layers=None,
            batch_size=batch_size,
            config_params=config_params,
            precision=None,
            dataset_name=dataset_name,
            profiler_name=None,
            input_sequence_length=input_seq_length,
            output_sequence_length=output_seq_length,
            image_dimension=None,
            perf_analysis=None,
            training=False,
            measurements=measurements,
        )


class ForgeBenchmarkDataMapper(_BenchmarkDataMapper):
    def map_benchmark_data(self, pipeline, job_id, report_data, model_spec_data=None) -> CompleteBenchmarkRun | None:
        job = next((job for job in pipeline.jobs if job.github_job_id == job_id), None)
        if job is None:
            logger.error(f"No job found with github_job_id: {job_id}")
            return None

        try:
            benchmark_run = CompleteBenchmarkRun(
                run_start_ts=pipeline.pipeline_start_ts,
                run_end_ts=pipeline.pipeline_end_ts,
                run_type=report_data.get("run_type"),
                git_repo_name=report_data.get("project", pipeline.project),
                git_commit_hash=pipeline.git_commit_hash,
                git_commit_ts=pipeline.pipeline_submission_ts,
                git_branch_name=pipeline.git_branch_name,
                github_pipeline_id=pipeline.github_pipeline_id,
                github_pipeline_link=pipeline.github_pipeline_link,
                github_job_id=job.github_job_id,
                user_name=pipeline.git_author,
                docker_image=job.docker_image,
                device_hostname=job.host_name,
                device_ip=report_data.get("device_ip", None),
                device_info=report_data.get("device_info"),
                ml_model_name=report_data.get("model"),
                ml_model_type=report_data.get("model_type"),
                num_layers=report_data.get("num_layers"),
                batch_size=report_data.get("batch_size", None),
                config_params=report_data.get("config"),
                precision=report_data.get("precision"),
                dataset_name=report_data.get("dataset_name"),
                profiler_name=report_data.get("profile_name"),
                input_sequence_length=report_data.get("input_sequence_length"),
                output_sequence_length=report_data.get("output_sequence_length"),
                image_dimension=report_data.get("image_dimension"),
                perf_analysis=report_data.get("perf_analysis"),
                training=report_data.get("training", False),
                measurements=[
                    BenchmarkMeasurement(
                        step_start_ts=job.job_start_ts,
                        step_end_ts=job.job_end_ts,
                        iteration=measurement.get("iteration"),
                        step_name=measurement.get("step_name"),
                        step_warm_up_num_iterations=measurement.get("step_warm_up_num_iterations"),
                        name=measurement.get("measurement_name"),
                        value=measurement.get("value"),
                        target=measurement.get("target"),
                        device_power=measurement.get("device_power"),
                        device_temperature=measurement.get("device_temperature"),
                    )
                    for measurement in report_data.get("measurements", [])
                ],
            )
            return [benchmark_run]
        except ValidationError as e:
            failure_happened()
            logger.error(f"Validation error: {e}")
            return None


def _prefer_full_model_name(candidate, model_spec_data=None):
    """Return a full HF ``org/name`` id.

    ``candidate`` if it already carries an ``org/`` prefix; otherwise the spec's
    ``hf_model_repo`` (from *model_spec_data*) when that is full; otherwise
    ``candidate`` unchanged (so genuinely prefix-less ids, e.g. the Forge CNN
    models, stay as-is).
    """
    if candidate and "/" in candidate:
        return candidate
    if model_spec_data:
        # Prefer a flat top-level hf_model_repo (single-host path, and the
        # exabox path once it flattens the spec). Fall back to the nested
        # runtime_model_spec.hf_model_repo so we still recover the full id from
        # an un-flattened runtime_model_spec_*.json (older/other-branch
        # producers, or historical re-ingestion).
        hf_repo = model_spec_data.get("hf_model_repo")
        if not (hf_repo and "/" in hf_repo):
            nested = model_spec_data.get("runtime_model_spec")
            if isinstance(nested, dict):
                hf_repo = nested.get("hf_model_repo")
        if hf_repo and "/" in hf_repo:
            return hf_repo
    return candidate


class ShieldBenchmarkDataMapper(_BenchmarkDataMapper):
    def map_benchmark_data(self, pipeline, job_id, report_data, model_spec_data=None) -> CompleteBenchmarkRun | None:
        """
        Maps benchmark and evaluation data from the report to CompleteBenchmarkRun objects.
        """
        job = self._get_job(pipeline, job_id)
        if job is None:
            return None

        metadata = report_data.get("metadata", {})

        try:
            benchmark_runs = self._process_benchmarks(
                pipeline,
                job,
                report_data,
                metadata,
                model_spec_data,
            )
            benchmark_summary_runs = self._process_benchmarks_summary(
                pipeline,
                job,
                report_data,
                metadata,
                model_spec_data,
            )
            eval_runs = self._process_evals(
                pipeline,
                job,
                report_data,
                metadata,
                model_spec_data,
            )
            acceptance_runs = self._process_acceptance_criteria(
                pipeline,
                job,
                report_data,
                metadata,
                model_spec_data,
            )
            return benchmark_runs + benchmark_summary_runs + eval_runs + acceptance_runs
        except ValidationError as e:
            failure_happened()
            logger.error(f"Validation error: {e}")
            return None

    def _format_model_name(self, data, model_spec_data=None):
        """Resolve the DB identity name (full HF ``org/name``).

        Prefers any full identity carried by ``model_repo``, ``model_name`` or
        ``model`` (in that order), then the spec's ``hf_model_repo``. A bare
        report value is used only when no full identity is available. This is
        only the value stored in ``ml_model_name``; report payload fields retain
        their original meanings.
        """
        candidates = [data.get("model_repo"), data.get("model_name"), data.get("model")]
        full_name = next((name for name in candidates if name and "/" in name), None)
        if full_name:
            return full_name
        return _prefer_full_model_name(next((name for name in candidates if name), None), model_spec_data)

    # Report routing and stored configuration are read statically by tt-shield's
    # drift checker. Keep these declarations literal and use them for ingestion.
    _SECTION_METRIC_STEPS = {
        "vllm": "benchmark",
        "benchmarks": "benchmark",
        "agentic_traces": "benchmark",
        "aiperf_spec_decode": "benchmark",
        "evals": "eval",
    }
    # run_type stored for each section kind; must list every kind above. Agentic
    # replay and spec-decode reuse LLM metric names (mean_ttft_ms, ...) for a
    # different workload, so they get their own run_type instead of "benchmark".
    # Legacy top-level lists carry no section kind and keep "benchmark" / "eval".
    _SECTION_RUN_TYPES = {
        "vllm": "benchmark",
        "benchmarks": "benchmark",
        "agentic_traces": "agentic_traces",
        "aiperf_spec_decode": "aiperf_spec_decode",
        "evals": "eval",
    }
    _CONFIG_FIELDS_BY_STEP = {
        "benchmark": [
            "requested_concurrency",
            "requested_input_sequence_length",
            "requested_output_sequence_length",
            "status",
            "priority",
            "metric_semantics",
            "output_block_size",
            "output_blocks_per_request",
            "primary_throughput_metric",
            "primary_latency_metric",
            "streaming_enabled",
            "preprocessing_enabled",
            "num_clients",
            "date",
            "backend",
            "task_type",
            "trace_source",
            "label",
            "mode",
            "tokenizer_id",
            "scenario",
            "public_dataset",
            "benchmark_duration",
            "warmup_requests_per_lane",
            "warmup_grace_period",
            "num_dataset_entries",
            "slice_duration",
            "max_context_length",
            "random_seed",
            "failed_request_threshold",
            "trajectory_start_min_ratio",
            "trajectory_start_max_ratio",
            "dataset_loader",
            "dataset_hf_name",
            "dataset_num_entries",
            "was_cancelled",
            "submission_valid",
            "submission_status",
            "error_summary",
            "aiperf_version",
            "aiperf_schema_version",
            "benchmark_id",
            "run_started_at",
            "run_ended_at",
            "inferencex_git_ref",
            "task",
            "resident",
            "cache_mode",
            "history_mode",
            "max_tokens",
            "max_tokens_mode",
            "repetition",
            "trace_idle_gap_cap_seconds",
            "output_len",
            "acceptance_source",
            "placeholder_prompts",
            "swo_session_id",
            "swo_source_label",
            "swo_bench_version",
            "metadata",
        ],
        "eval": [
            "subprocess_rc",
            "attempts",
            "samples_per_prompt",
            "frame_sample_count",
            "clip_enabled",
            "category_results",
            "quality_reference",
            "quality_reference_checks",
            "detailed_results",
        ],
    }

    _BENCHMARK_METRICS = [
        # LLM core
        "mean_ttft_ms",
        "std_ttft_ms",
        "mean_tpot_ms",
        "std_tpot_ms",
        "mean_tps",
        "std_tps",
        "mean_e2el_ms",
        "num_requests",
        "num_successful",
        "request_throughput",
        "total_token_throughput",
        "total_input_tokens",
        "total_output_tokens",
        "num_prompts",
        # LLM percentiles
        "p50_ttft",
        "p90_ttft",
        "p95_ttft",
        "p99_ttft",
        "p50_ttft_ms",
        "p90_ttft_ms",
        "p95_ttft_ms",
        "p99_ttft_ms",
        "median_ttft_ms",
        "median_tpot_ms",
        "median_itl_ms",
        "median_e2el_ms",
        "p50_tpot_ms",
        "p90_tpot_ms",
        "p95_tpot_ms",
        "p99_tpot_ms",
        "mean_itl_ms",
        "p50_itl_ms",
        "p90_itl_ms",
        "p95_itl_ms",
        "p99_itl_ms",
        "p50_e2el_ms",
        "p90_e2el_ms",
        "p95_e2el_ms",
        "p99_e2el_ms",
        "std_itl_ms",
        "std_e2el_ms",
        # LLM throughput
        "tps_decode_throughput",
        "tps_prefill_throughput",
        "tps_input_throughput",
        "tps_output_throughput",
        "tps_total_throughput",
        "ttft",
        "tput_user",
        "tput",
        "avg_gen_time",
        "output_blocks_per_second",
        "mean_block_latency_ms",
        "goodput_pct",
        "error_request_count",
        # Agentic trace replay (AIPerf / SwarmOne): preserve producer names and units.
        "min_ttft_ms",
        "max_ttft_ms",
        "mean_ttst_ms",
        "mean_ttfot_ms",
        "mean_effective_latency_ms",
        "median_effective_latency_ms",
        "p99_effective_latency_ms",
        "output_token_throughput",
        "output_token_throughput_per_user",
        "median_output_token_throughput_per_user",
        "e2e_output_token_throughput_per_user",
        "input_token_throughput",
        "effective_prefill_throughput",
        "active_prefill_throughput",
        "effective_decode_throughput",
        "active_decode_throughput",
        "effective_concurrency",
        "effective_prefill_concurrency",
        "effective_decode_concurrency",
        "mean_tokens_in_flight",
        "max_tokens_in_flight",
        "completed",
        "completed_with_errors",
        "error_rate_pct",
        "mean_isl",
        "mean_osl",
        "p95_isl",
        "p95_osl",
        "measured_benchmark_duration",
        "context_overflow_count",
        "osl_mismatch_count",
        "osl_mismatch_diff_pct",
        "theoretical_prefix_cache_hit_pct",
        "credit_drop_count",
        "mean_credit_to_start_latency_ms",
        "connection_reuse_rate",
        "mean_http_req_waiting_ms",
        "p50_adj_ttft_ms",
        "p90_adj_ttft_ms",
        "p50_adj_e2el_ms",
        "p90_adj_e2el_ms",
        "p50_adj_tpot_ms",
        "p90_adj_tpot_ms",
        "p99_adj_ttft_ms",
        "p99_adj_e2el_ms",
        "p99_adj_tpot_ms",
        "mean_e2e_norm_intvty",
        "p75_e2e_norm_intvty",
        "p90_e2e_norm_intvty",
        "p95_e2e_norm_intvty",
        "branch_children_spawned",
        "branch_children_completed",
        "branch_children_errored",
        "branch_children_truncated",
        "branch_children_delayed",
        "branch_parents_suspended",
        "branch_parents_resumed",
        "branch_parents_failed_due_to_child_error",
        "branch_joins_suppressed",
        "measured_prefix_cache_hit_pct",
        "prefix_cache_hit_tokens_measured",
        "prefix_cache_prompt_tokens_measured",
        "prefix_cache_computed_tokens_measured",
        "prefix_cache_local_hit_tokens_measured",
        "prefix_cache_external_hit_tokens_measured",
        "error_rate",
        "min_e2el_ms",
        "max_e2el_ms",
        "p90_output_token_throughput_per_user",
        "min_output_token_throughput_per_user",
        "prefill_tok_per_sec_mean",
        "prefill_tok_per_sec_p50",
        "prefill_tok_per_sec_p90",
        "active_throughput_tok_per_s",
        "concurrency_peak",
        "concurrency_mean",
        "ready_starved_events",
        "pace_idle_ms",
        "tool_idle_ms",
        # Speculative decoding (AIPerf spec-decode sweep)
        "output_throughput",
        "acceptance_rate",
        "mean_accepted_length",
        # Image / video / diffusion
        "ttft_ms",
        "mean_latency_ms",
        "p50_latency_ms",
        "p90_latency_ms",
        "p95_latency_ms",
        "throughput_rps",
        "inference_steps_per_second",
        "num_inference_steps",
        "performance_check",
        "latency",
        # Audio (Whisper / speecht5)
        "t/s/u",
        "ttft_p50",
        "ttft_p90",
        "ttft_p95",
        "rtr",
        "wer",
        "latency_p90",
        "latency_p95",
        # Embedding
        "embedding_dimension",
        "e2el_ms",
        "e2el",
        "tput_prefill",
        "req_tput",
        "successful_requests",
        "failed_requests",
    ]

    _TARGET_CHECK_METRICS = [
        # LLM
        "ttft",
        "ttft_ratio",
        "ttft_check",
        # Media / image (ttft reported in ms)
        "ttft_ms",
        "ttft_ms_ratio",
        "ttft_ms_check",
        "tput_user",
        "tput_user_ratio",
        "tput_user_check",
        "tput",
        "tput_ratio",
        "tput_check",
        "tpot",
        "tpot_ratio",
        "tpot_check",
        "e2el",
        "e2el_ratio",
        "e2el_check",
        "tput_total",
        "tput_total_ratio",
        "tput_total_check",
        "tput_input",
        "tput_input_ratio",
        "tput_input_check",
        "goodput",
        "goodput_ratio",
        "goodput_check",
        "avg_gen_time",
        "avg_gen_time_ratio",
        "avg_gen_time_check",
        # Media / image / video / whisper
        "latency",
        "latency_ratio",
        "latency_check",
        # Embedding
        "e2el_ms",
        "e2el_ms_ratio",
        "e2el_ms_check",
        "tput_prefill",
        "tput_prefill_ratio",
        "tput_prefill_check",
        # Audio (speecht5_tts)
        "rtr",
        "rtr_ratio",
        "rtr_check",
    ]

    _DIMENSION_KEYS = {
        "isl",
        "osl",
        "max_concurrency",
        "concurrency",
        "num_concurrent_requests",
        "input_sequence_length",
        "output_sequence_length",
        "requested_concurrency",
        "requested_input_sequence_length",
        "requested_output_sequence_length",
        "output_block_size",
        "observed_concurrency",
        "observed_input_sequence_length",
        "observed_output_sequence_length",
        "output_blocks_per_request",
        "target_check",
        "report_blocks",
    }

    def _process_benchmarks(self, pipeline, job, report_data, metadata=None, model_spec_data=None):
        """
        Processes benchmark entries and creates CompleteBenchmarkRun objects for each entry.
        Handles declared benchmark section kinds and legacy benchmarks lists.
        """
        meta = metadata or {}
        benchmarks = list(report_data.get("benchmarks", []))

        for block in report_data.get("sections") or []:
            if not isinstance(block, dict):
                continue
            kind = block.get("kind")
            if self._SECTION_METRIC_STEPS.get(kind) != "benchmark":
                continue
            data = block.get("data")
            if not isinstance(data, dict):
                data = {}
            if kind != "vllm":
                payload = data.get("Benchmarks", data)
                if not isinstance(payload, dict):
                    payload = data
            else:
                payload = data
            records = payload.get("records") if kind != "vllm" else None
            if isinstance(records, list):
                # Whisper's section-level checks grade only the 60s sweep.
                # Keep them once on the section, never copy them to each row.
                section_payload = {key: value for key, value in payload.items() if key != "records"}
                payloads = [section_payload] if section_payload else []
                payloads.extend(record for record in records if isinstance(record, dict))
            else:
                payloads = [payload]
            for row in payloads:
                entry = {
                    "model": meta.get("model_name"),
                    "model_name": meta.get("model_name"),
                    "model_repo": meta.get("model_repo"),
                    "device": meta.get("device"),
                    **row,
                    "_section_kind": kind,
                }
                if kind != "vllm":
                    entry["task_type"] = block.get("task_type") or row.get("task_type")
                    targets = block.get("targets")
                    entry["benchmark_tool"] = (targets.get("tool") if isinstance(targets, dict) else None) or row.get(
                        "backend"
                    )
                    entry["_from_sections"] = True
                benchmarks.append(entry)

        results = []
        for benchmark in benchmarks:
            from_sections = benchmark.pop("_from_sections", False)
            section_kind = benchmark.pop("_section_kind", None)
            if metadata:
                logger.debug(f"Processing benchmark with metadata included...")
                benchmark = {**benchmark, **metadata}  # metadata values take precedence
            measurements = self._create_measurements(
                job,
                "benchmark",
                benchmark,
                self._BENCHMARK_METRICS,
            )

            if from_sections:
                target_checks = benchmark.get("target_checks") or {}
                if not isinstance(target_checks, dict):
                    target_checks = {}
                for target_name, target_data in target_checks.items():
                    if not isinstance(target_data, dict):
                        continue
                    target_measurements = self._create_measurements(
                        job,
                        f"benchmark_summary_{target_name}",
                        target_data,
                        self._TARGET_CHECK_METRICS,
                    )
                    measurements.extend(target_measurements)

            model_name = self._format_model_name(benchmark, model_spec_data)

            if from_sections:
                config_params = dict(model_spec_data) if model_spec_data else {}
                benchmark_tool = benchmark.get("benchmark_tool")
                if benchmark_tool:
                    config_params["benchmark_tool"] = benchmark_tool
                config_params["report_section_kind"] = section_kind
                for key in self._CONFIG_FIELDS_BY_STEP["benchmark"]:
                    if benchmark.get(key) is not None:
                        # Keep report metadata separate from the model spec's metadata.
                        dest = "report_metadata" if key == "metadata" else key
                        config_params[dest] = benchmark[key]

                for key in ("concurrency", "input_sequence_length", "output_sequence_length"):
                    observed = benchmark.get(f"observed_{key}", benchmark.get(key))
                    if observed is not None:
                        config_params[f"observed_{key}"] = observed

                _known_benchmark_keys = (
                    set(self._BENCHMARK_METRICS) | self._DIMENSION_KEYS | set(self._CONFIG_FIELDS_BY_STEP["benchmark"])
                )
                unmapped_benchmark = {
                    k
                    for k, v in benchmark.items()
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and k not in _known_benchmark_keys
                }
                _target_metric_set = set(self._TARGET_CHECK_METRICS)
                unmapped_target = set()
                for _tc_name, _tc_data in target_checks.items():
                    if not isinstance(_tc_data, dict):
                        continue
                    unmapped_target |= {
                        k
                        for k, v in _tc_data.items()
                        if isinstance(v, (int, float)) and not isinstance(v, bool) and k not in _target_metric_set
                    }
                unmapped = unmapped_benchmark | unmapped_target

                if not measurements and unmapped:
                    failure_happened()
                    logger.error(
                        f"Benchmark for job {job.github_job_id} contains numeric "
                        f"results but no mapped measurements; unmapped keys: {sorted(unmapped)}"
                    )
                elif unmapped:
                    logger.warning(
                        f"Benchmark for job {job.github_job_id} has unmapped numeric "
                        f"keys (possible metric drift): {sorted(unmapped)}"
                    )

                input_seq = (
                    benchmark.get("isl") if benchmark.get("isl") is not None else benchmark.get("input_sequence_length")
                )
                output_seq = (
                    benchmark.get("osl")
                    if benchmark.get("osl") is not None
                    else benchmark.get("output_sequence_length")
                )
                batch = (
                    benchmark.get("max_concurrency")
                    if benchmark.get("max_concurrency") is not None
                    else benchmark.get("concurrency")
                )
                if batch is None:
                    batch = benchmark.get("num_concurrent_requests")
                device = benchmark.get("device", "unknown")
            else:
                config_params = model_spec_data
                input_seq = benchmark.get("input_sequence_length")
                output_seq = benchmark.get("output_sequence_length")
                batch = benchmark.get("max_con") or benchmark.get("concurrency")
                device = benchmark.get("device")

            results.append(
                self._create_complete_benchmark_run(
                    pipeline=pipeline,
                    job=job,
                    data=benchmark,
                    run_type=self._SECTION_RUN_TYPES[section_kind] if section_kind else "benchmark",
                    measurements=measurements,
                    device_info=device,
                    model_name=model_name,
                    model_type=(model_spec_data.get("model_type") if model_spec_data else None),
                    input_seq_length=input_seq,
                    output_seq_length=output_seq,
                    dataset_name=(
                        (
                            benchmark.get("name")
                            or benchmark.get("label")
                            or benchmark.get("scenario")
                            or benchmark.get("public_dataset")
                            or model_name
                        )
                        if from_sections
                        else benchmark.get("model_id")
                    ),
                    batch_size=batch,
                    config_params=config_params if not from_sections else (config_params or None),
                    docker_image=(model_spec_data or {}).get("docker_image") or job.docker_image,
                )
            )
        return results

    def _process_benchmarks_summary(self, pipeline, job, report_data, metadata=None, model_spec_data=None):
        """
        Processes legacy benchmarks_summary list entries only.
        Sections with kind:"benchmarks" are now handled by _process_benchmarks.
        """
        benchmarks_summary = list(report_data.get("benchmarks_summary", []))

        results = []
        for benchmark in benchmarks_summary:
            if metadata:
                logger.debug(f"Processing benchmark summary with metadata included...")
                benchmark = {**benchmark, **metadata}  # metadata values take precedence
            measurements = self._create_measurements(
                job,
                "benchmark_summary",
                benchmark,
                [
                    # LLM
                    "ttft",
                    "tput_user",
                    "tput",
                    "avg_gen_time",
                    "num_requests",
                    # Image / video
                    "latency",
                    "inference_steps_per_second",
                    "num_inference_steps",
                    # Embedding
                    "e2el_ms",
                    "tput_prefill",
                    # Audio
                    "latency_p90",
                    "latency_p95",
                    "rtr",
                ],
            )

            target_checks = benchmark.get("target_checks") or {}
            if not isinstance(target_checks, dict):
                target_checks = {}
            for target_name, target_data in target_checks.items():
                if not isinstance(target_data, dict):
                    continue
                target_measurements = self._create_measurements(
                    job,
                    f"benchmark_summary_{target_name}",
                    target_data,
                    [
                        # LLM
                        "ttft",
                        "ttft_ratio",
                        "ttft_check",
                        # Media / image (ttft reported in ms)
                        "ttft_ms",
                        "ttft_ms_ratio",
                        "ttft_ms_check",
                        "tput_user",
                        "tput_user_ratio",
                        "tput_user_check",
                        "tput",
                        "tput_ratio",
                        "tput_check",
                        "avg_gen_time",
                        "avg_gen_time_ratio",
                        "avg_gen_time_check",
                        # Media / image / video / whisper
                        "latency",
                        "latency_ratio",
                        "latency_check",
                        # Embedding
                        "e2el_ms",
                        "e2el_ms_ratio",
                        "e2el_ms_check",
                        "tput_prefill",
                        "tput_prefill_ratio",
                        "tput_prefill_check",
                        # Audio (speecht5_tts)
                        "rtr_check",
                    ],
                )
                measurements.extend(target_measurements)

            model_name = self._format_model_name(benchmark, model_spec_data)

            # Extract device (should now be included in benchmarks_summary)
            device = benchmark.get("device", "unknown")

            results.append(
                self._create_complete_benchmark_run(
                    pipeline=pipeline,
                    job=job,
                    data=benchmark,
                    run_type="benchmark_summary",
                    measurements=measurements,
                    device_info=device,
                    model_name=model_name,
                    model_type=(model_spec_data.get("model_type") if model_spec_data else None),
                    input_seq_length=benchmark.get("isl"),
                    output_seq_length=benchmark.get("osl"),
                    dataset_name=model_name,
                    batch_size=benchmark.get("max_concurrency"),
                    config_params=model_spec_data,
                    docker_image=(model_spec_data or {}).get("docker_image") or job.docker_image,
                )
            )
        return results

    def _process_acceptance_criteria(self, pipeline, job, report_data, metadata=None, model_spec_data=None):
        """
        Processes acceptance criteria and creates CompleteBenchmarkRun object for it.
        """
        _ACCEPTANCE_CRITERIA_FIELDS = (
            "acceptance_blockers",
            "acceptance_criteria_metadata",
            "acceptance_summary_markdown",
        )

        acceptance_pass = report_data.get("acceptance_criteria")
        encoded_measurements: Dict[str, float] = {}

        if isinstance(acceptance_pass, bool):
            encoded_measurements["passed"] = 1.0 if acceptance_pass else 0.0

        if not encoded_measurements:
            return []

        measurements = self._create_measurements(
            job,
            "acceptance_criteria",
            encoded_measurements,
            list(encoded_measurements.keys()),
        )
        if not measurements:
            return []

        config_params = dict(model_spec_data) if model_spec_data else {}
        for field in _ACCEPTANCE_CRITERIA_FIELDS:
            value = report_data.get(field)
            if value is not None:
                config_params[field] = value

        return [
            self._create_complete_benchmark_run(
                pipeline=pipeline,
                job=job,
                data=report_data,
                run_type="acceptance_criteria",
                measurements=measurements,
                device_info=metadata.get("device"),
                model_name=self._format_model_name(metadata, model_spec_data),
                model_type=(model_spec_data.get("model_type") if model_spec_data else None),
                config_params=config_params or None,
                docker_image=(model_spec_data or {}).get("docker_image") or job.docker_image,
            )
        ]

    def _process_evals(self, pipeline, job, report_data, metadata=None, model_spec_data=None):
        """
        Processes evaluation entries and creates CompleteBenchmarkRun objects for each entry.
        """
        meta = metadata or {}
        evals = list(report_data.get("evals", []))
        for block in report_data.get("sections") or []:
            if not isinstance(block, dict) or self._SECTION_METRIC_STEPS.get(block.get("kind")) != "eval":
                continue
            data = block.get("data")
            if not isinstance(data, dict):
                data = {}
            payload = data.get("evals_summary") or data
            entries = payload if isinstance(payload, list) else [payload]
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                evals.append(
                    {
                        "model": meta.get("model_name"),
                        "model_repo": meta.get("model_repo"),
                        "device": meta.get("device"),
                        "task_type": block.get("task_type"),
                        **entry,
                        "task_name": entry.get("task_name") or data.get("task_name") or block.get("title"),
                        "_section_kind": block.get("kind"),
                    }
                )

        results = []
        for eval_entry in evals:
            section_kind = eval_entry.pop("_section_kind", None)
            if metadata:
                logger.debug(f"Processing evals with metadata included...")
                eval_entry = {
                    **eval_entry,
                    **metadata,
                }  # metadata values take precedence
            # Video quality evals nest run-level counts under `summary`; keep the
            # prefix so names match the report path the drift checker reports.
            measured_entry = dict(eval_entry)
            if isinstance(eval_entry.get("summary"), dict):
                measured_entry.update({f"summary.{k}": v for k, v in eval_entry["summary"].items()})
            measurements = self._create_measurements(
                job,
                "eval",
                measured_entry,
                [
                    # General eval scores
                    "score",
                    "mean_seconds_per_task",
                    "num_generated",
                    "wer",
                    "published_score",
                    "gpu_reference_score",
                    "accuracy_check",
                    "ratio_to_reference",
                    "ratio_to_published",
                    "performance_check",
                    "tolerance",
                    "num_inference_steps",
                    "num_prompts",
                    # LLM accuracy noise tolerance and sharded-eval sample counts
                    "noise_n",
                    "noise_se",
                    "noise_z",
                    "inference_error_samples",
                    "samples_logged",
                    # Image quality (existing)
                    "average_clip",
                    "deviation_clip",
                    "deviation_clip_score",
                    "fid_score",
                    "clip_accuracy_check_valid",
                    "fid_accuracy_check_valid",
                    "clip_accuracy_check_approx",
                    "fid_accuracy_check_approx",
                    "delta_clip",
                    "delta_fid",
                    # Image / video quality (new)
                    "max_clip",
                    "min_clip",
                    "clip_standard_deviation",
                    "fvd",
                    "fvmd",
                    "mean_concept_score",
                    "min_concept_score",
                    # Audio
                    "latency_p50",
                    "latency_p90",
                    "latency_p95",
                    "rtr",
                    "throughput_rps",
                    "tput_user",
                    # Classification
                    "correct",
                    "total",
                    "mismatches_count",
                    # Embedding (sentence similarity)
                    "cosine_pearson",
                    "cosine_spearman",
                    "euclidean_pearson",
                    "euclidean_spearman",
                    "manhattan_pearson",
                    "manhattan_spearman",
                    "pearson",
                    "spearman",
                    "main_score",
                    # Video quality (structural checks over generated videos)
                    "elapsed_seconds",
                    "summary.requested_count",
                    "summary.generation_success_count",
                    "summary.generation_success_ratio",
                    "summary.analyzed_video_count",
                    "summary.valid_video_count",
                    "summary.invalid_video_count",
                    "summary.frozen_video_count",
                    "summary.black_video_count",
                    "summary.flat_video_count",
                    "summary.average_motion",
                    "summary.average_clip",
                    "summary.minimum_clip",
                    "summary.average_progression_margin",
                ],
            )
            config_params = dict(model_spec_data or {})
            for key in self._CONFIG_FIELDS_BY_STEP["eval"]:
                if eval_entry.get(key) is not None:
                    config_params[key] = eval_entry[key]
            results.append(
                self._create_complete_benchmark_run(
                    pipeline=pipeline,
                    job=job,
                    data=eval_entry,
                    run_type=self._SECTION_RUN_TYPES[section_kind] if section_kind else "eval",
                    measurements=measurements,
                    device_info=eval_entry.get("device"),
                    model_name=self._format_model_name(eval_entry, model_spec_data),
                    model_type=(model_spec_data.get("model_type") if model_spec_data else None),
                    input_seq_length=None,
                    output_seq_length=None,
                    dataset_name=eval_entry.get("task_name"),
                    batch_size=None,
                    config_params=config_params or None,
                    docker_image=(model_spec_data or {}).get("docker_image") or job.docker_image,
                )
            )
        return results


class VllmBenchmarkDataMapper(_BenchmarkDataMapper):
    """Maps flat vLLM bench serve JSON output to CompleteBenchmarkRun objects."""

    MEASUREMENT_KEYS = [
        "mean_ttft_ms",
        "median_ttft_ms",
        "std_ttft_ms",
        "p99_ttft_ms",
        "mean_tpot_ms",
        "median_tpot_ms",
        "std_tpot_ms",
        "p99_tpot_ms",
        "mean_itl_ms",
        "median_itl_ms",
        "std_itl_ms",
        "p99_itl_ms",
        "request_throughput",
        "output_throughput",
        "total_token_throughput",
        "max_output_tokens_per_s",
        "total_input_tokens",
        "total_output_tokens",
        "completed",
        "failed",
        "num_prompts",
        "duration",
    ]

    def map_benchmark_data(
        self, pipeline, job_id, report_data, model_spec_data=None
    ) -> List[CompleteBenchmarkRun] | None:
        job = self._get_job(pipeline, job_id)
        if job is None:
            return None

        try:
            model_id = report_data.get("model_id", "unknown")
            model_name = _prefer_full_model_name(model_id)

            measurements = self._create_measurements(job, "vllm_bench_serve", report_data, self.MEASUREMENT_KEYS)

            config_params = {
                "model_id": model_id,
                "tokenizer_id": report_data.get("tokenizer_id"),
                "num_prompts": report_data.get("num_prompts"),
                "max_concurrency": report_data.get("max_concurrency"),
            }

            return [
                self._create_complete_benchmark_run(
                    pipeline=pipeline,
                    job=job,
                    data=report_data,
                    run_type="vllm_benchmark",
                    measurements=measurements,
                    device_info=None,
                    model_name=model_name,
                    batch_size=report_data.get("max_concurrency"),
                    config_params=config_params,
                    input_seq_length=report_data.get("input_seq_len"),
                    output_seq_length=report_data.get("output_seq_len"),
                    docker_image=(model_spec_data or {}).get("docker_image") or job.docker_image,
                )
            ]
        except ValidationError as e:
            failure_happened()
            logger.error(f"Validation error: {e}")
            return None


class GuideLLMBenchmarkDataMapper(_BenchmarkDataMapper):
    @staticmethod
    def _safe_get(obj, path):
        cur = obj
        for k in path.split("."):
            if not isinstance(cur, dict):
                return None
            cur = cur.get(k)
        return cur

    @staticmethod
    def _flatten_numeric(obj, prefix=""):
        out = {}
        if isinstance(obj, dict):
            for k, v in obj.items():
                new_key = f"{prefix}_{k}" if prefix else str(k)
                out.update(GuideLLMBenchmarkDataMapper._flatten_numeric(v, new_key))
        if isinstance(obj, (int, float)) and math.isfinite(obj):
            out[prefix] = obj
        return out

    @staticmethod
    def _parse_data_spec(s):
        if not isinstance(s, str):
            return {}
        out = {}
        for tok in s.split(","):
            if "=" in tok:
                k, v = tok.split("=", 1)
                out[k.strip()] = v.strip()
        return out

    @staticmethod
    def _redact_api_key(d):
        if not isinstance(d, dict):
            return d
        copy = dict(d)
        if "api_key" in copy:
            copy["api_key"] = "***REDACTED***"
        return copy

    def map_benchmark_data(
        self, pipeline, job_id, report_data, model_spec_data=None
    ) -> List[CompleteBenchmarkRun] | None:
        job = self._get_job(pipeline, job_id)
        if job is None:
            return None

        try:
            top_args = report_data.get("args") or {}
            metadata = report_data.get("metadata") or {}

            args_data = top_args.get("data") or []
            data_spec_str = args_data[0] if args_data and isinstance(args_data[0], str) else None
            data_spec = self._parse_data_spec(data_spec_str)

            try:
                prompt_tokens = int(data_spec["prompt_tokens"]) if "prompt_tokens" in data_spec else None
                output_tokens = int(data_spec["output_tokens"]) if "output_tokens" in data_spec else None
            except ValueError:
                logger.warning(f"Could not parse prompt_tokens or output_tokens as int in data_spec: {data_spec}")
                prompt_tokens, output_tokens = None, None

            top_args_redacted = dict(top_args)
            if "backend_kwargs" in top_args_redacted:
                top_args_redacted["backend_kwargs"] = self._redact_api_key(top_args_redacted.get("backend_kwargs"))

            dataset_name = top_args.get("processor", None)

            results = []
            for benchmark in report_data.get("benchmarks") or []:
                model_id = self._safe_get(benchmark, "config.backend.model") or ""
                model_name = _prefer_full_model_name(model_id)

                flat_metrics = {}
                flat_metrics.update(self._flatten_numeric(benchmark.get("metrics") or {}, "metrics"))
                flat_metrics.update(self._flatten_numeric(benchmark.get("scheduler_state") or {}, "scheduler_state"))
                flat_metrics.update(
                    self._flatten_numeric(benchmark.get("scheduler_metrics") or {}, "scheduler_metrics")
                )
                start = self._safe_get(benchmark, "scheduler_state.start_time")
                end = self._safe_get(benchmark, "scheduler_state.end_time")
                if isinstance(start, (int, float)) and isinstance(end, (int, float)):
                    flat_metrics["duration"] = end - start

                measurements = self._create_measurements(
                    job, "guidellm_benchmark", flat_metrics, list(flat_metrics.keys())
                )

                bench_config = dict(self._safe_get(benchmark, "config") or {})
                if "backend" in bench_config:
                    bench_config["backend"] = self._redact_api_key(bench_config["backend"])

                config_params = {
                    "metadata": metadata,
                    "args": top_args_redacted,
                    "benchmark_id": benchmark.get("id_"),
                    "run_id": benchmark.get("run_id"),
                    "run_index": benchmark.get("run_index"),
                    "type_": benchmark.get("type_"),
                    "config": bench_config,
                    "scheduler_state_timestamps": {
                        k: self._safe_get(benchmark, f"scheduler_state.{k}")
                        for k in (
                            "start_time",
                            "end_time",
                            "start_requests_time",
                            "end_requests_time",
                            "end_queuing_time",
                            "end_processing_time",
                        )
                    },
                    "scheduler_metrics_timestamps": {
                        k: self._safe_get(benchmark, f"scheduler_metrics.{k}")
                        for k in (
                            "start_time",
                            "request_start_time",
                            "measure_start_time",
                            "measure_end_time",
                            "request_end_time",
                            "end_time",
                        )
                    },
                    "data_spec": data_spec_str,
                }

                results.append(
                    self._create_complete_benchmark_run(
                        pipeline=pipeline,
                        job=job,
                        data=benchmark,
                        run_type="guidellm_benchmark",
                        measurements=measurements,
                        device_info=None,
                        model_name=model_name,
                        batch_size=self._safe_get(benchmark, "config.strategy.max_concurrency"),
                        config_params=config_params,
                        input_seq_length=prompt_tokens,
                        output_seq_length=output_tokens,
                        dataset_name=dataset_name,
                        docker_image=(model_spec_data or {}).get("docker_image") or job.docker_image,
                    )
                )
            return results
        except ValidationError as e:
            failure_happened()
            logger.error(f"Validation error: {e}")
            return None


class BlazeReleaseDataMapper(_BenchmarkDataMapper):
    """Maps a published Blaze release to one CompleteBenchmarkRun per released leaf.

    tt-shield's "Blaze release published" workflow writes report_blaze-release_<job_id>.json from the release's
    blaze_release.json (`blaze_release.py db-report`, schema tt-shield/blaze-release-db/1). A run is the leaf: its
    HF id (a bare name, for a model without an HF org, as given), run_type blaze_release, dated by the publication and the release commit (so a later re-collect or
    backfill records the same release), with the release and the leaf (version, package, images, deployments,
    test_job_ids) in config_params. Its measurements count the leaf's deployments and test jobs.
    """

    SCHEMA = "tt-shield/blaze-release-db/1"
    RUN_TYPE = "blaze_release"
    DEVICE_NAME = "SUPER_CLUSTER"

    @staticmethod
    def _is_model_name(model) -> bool:
        """An HF id (org/name), or a bare name for a model without an HF org, which is stored as given."""
        return isinstance(model, str) and bool(model) and all(model.split("/")) and model.count("/") <= 1

    def map_benchmark_data(
        self, pipeline, job_id, report_data, model_spec_data=None
    ) -> List[CompleteBenchmarkRun] | None:
        job = self._get_job(pipeline, job_id)
        if job is None:
            return None

        release = report_data.get("release")
        leaves = report_data.get("leaves")
        problem = None
        if report_data.get("schema") != self.SCHEMA:
            problem = f"schema {report_data.get('schema')!r} is not {self.SCHEMA!r}"
        elif not isinstance(release, dict):
            problem = "release is not an object"
        elif not release.get("published_at"):
            problem = "release.published_at is missing"
        elif not isinstance(leaves, list) or not leaves:
            problem = "the report has no leaves list"
        if problem:
            failure_happened()
            logger.error(f"Blaze release report of job {job_id}: {problem}")
            return []

        runs = []
        for index, leaf in enumerate(leaves):
            if not isinstance(leaf, dict):
                failure_happened()
                logger.error(f"Blaze release report of job {job_id}: leaves[{index}] is not an object: {leaf!r}")
                continue
            model = leaf.get("model")
            if not self._is_model_name(model):
                failure_happened()
                logger.error(
                    f"Blaze release leaf {leaf.get('leaf')!r}: model {model!r} is neither an HF id (org/name) "
                    "nor a bare name"
                )
                continue
            counts = {
                name: len(value) if isinstance(value, list) else 0
                for name, value in (("deployments", leaf.get("deployments")), ("test_jobs", leaf.get("test_job_ids")))
            }
            try:
                run = self._create_complete_benchmark_run(
                    pipeline=pipeline,
                    job=job,
                    data=report_data,
                    run_type=self.RUN_TYPE,
                    measurements=self._create_measurements(job, self.RUN_TYPE, counts, list(counts)),
                    device_info={"device_name": self.DEVICE_NAME, "roles": leaf.get("device")},
                    model_name=model,
                    model_type="LLM",
                    config_params={"release": release, **{k: v for k, v in leaf.items() if k != "model"}},
                )
                runs.append(
                    CompleteBenchmarkRun.model_validate(
                        {
                            **run.model_dump(),
                            "run_start_ts": release["published_at"],
                            "run_end_ts": release["published_at"],
                            "git_commit_hash": release.get("commit") or pipeline.git_commit_hash,
                        }
                    )
                )
            except ValidationError as e:
                failure_happened()
                logger.error(f"Validation error for Blaze release leaf {leaf.get('leaf')!r}: {e}")
        return runs


class ArmoryBenchmarkDataMapper(ShieldBenchmarkDataMapper):
    """Maps tt-armory's tti_report.json, a graded report with tt-inference-server's fields and armory's metric names.

    One run per test record, and the acceptance run of any Shield report. Every number a test measured is stored, so a
    new armory metric needs no change here. A speed metric that the tables already hold under tt-inference-server's name
    is stored under that name; any other keeps armory's, with a statistic in front: `isl.p95` is `p95_isl`. The limits a
    metric was graded against are not measurements: they go into config_params.
    """

    # A section of another kind is stored as "benchmark". A Harbor benchmark is an eval: its score is a success rate.
    _RUN_TYPES = {"evals": "eval", "agentic": "eval", "agentic_traces": "agentic_traces"}
    # Functional checks. The acceptance run has their verdict.
    _CHECK_KINDS = {"endpoint_smoke", "conformance"}

    _STORED_NAMES = {
        "benchmark": {
            "ttft.p50": "p50_ttft",
            "ttft.p99": "p99_ttft",
            "input_throughput": "tps_input_throughput",
            "output_throughput": "tps_output_throughput",
            "total_token_throughput": "tps_total_throughput",
            "completed_requests": "num_successful",
        },
        "agentic_traces": {
            "ttft.p50": "median_ttft_ms",
            "tpot.p50": "median_tpot_ms",
            "e2el.p50": "median_e2el_ms",
            "input_throughput": "input_token_throughput",
            "output_throughput": "output_token_throughput",
            "tput_user.mean": "output_token_throughput_per_user",
            "tput_user.p50": "median_output_token_throughput_per_user",
            "e2e_tput_user.mean": "e2e_output_token_throughput_per_user",
            "completed_requests": "completed",
            "failed_requests": "error_request_count",
            "context_overflow_requests": "context_overflow_count",
            "prefix_cache_hit_pct": "measured_prefix_cache_hit_pct",
        },
    }
    _LATENCIES = ("ttft", "tpot", "itl", "e2el")  # all in ms
    _STATISTIC = re.compile(r"(.+)\.(mean|std|min|max|p\d+)")
    # `<metric>_baseline`, `<metric>_threshold_check`, `<check id>_check`: what grading wrote next to a metric.
    _GRADING_KEY = re.compile(r".+_(baseline|threshold)(_.+)?|.+_(check|waiver)(_\d+)?")
    _RECORD_KEYS = {"test_name", "name", "task_name", "status", "attempts", "reason"}
    # What armory counts itself for a limit. The test's own failed_requests says the same.
    _CORE_COUNTS = ("requests.", "checks.")
    # The name of a point says its lengths and load: `text-perf/i128-o32-c1`, `.../i128-o32-cmax (concurrency 9)`.
    _POINT = re.compile(r"\bi(\d+)-o(\d+)-c(\d+|max)\b(?:.*\(concurrency (\d+)\))?")
    # The status is after waivers. The numbers are tt-inference-server's: 1 not graded, 2 passed, 3 failed.
    _ACCURACY_CHECK = {"pass": 2, "fail": 3, "error": 3, "skip": 1}

    def map_benchmark_data(
        self, pipeline, job_id, report_data, model_spec_data=None
    ) -> List[CompleteBenchmarkRun] | None:
        job = self._get_job(pipeline, job_id)
        if job is None:
            return None
        metadata = report_data["metadata"]
        try:
            runs = [
                self._map_record(pipeline, job, metadata, section["kind"], record, model_spec_data or {})
                for section in report_data.get("sections") or []
                if section["kind"] not in self._CHECK_KINDS
                for record in section["data"].get("evals_summary") or section["data"].get("records") or []
            ]
            # A test that measured nothing, such as one that ended in an error, is in the acceptance run only.
            runs = [run for run in runs if any(m.name != "elapsed_seconds" for m in run.measurements)]
            return runs + self._process_acceptance_criteria(pipeline, job, report_data, metadata, model_spec_data)
        except ValidationError as e:
            failure_happened()
            logger.error(f"Validation error: {e}")
            return None

    def _map_record(self, pipeline, job, metadata, kind, record, model_spec_data):
        run_type = self._RUN_TYPES.get(kind, "benchmark")
        measured, grading = {}, {}
        for key, value in record.items():
            if self._GRADING_KEY.fullmatch(key):
                grading[key] = value
            elif key in self._RECORD_KEYS or key.startswith(self._CORE_COUNTS):
                continue
            elif isinstance(value, (int, float)):
                measured[self._stored_name(run_type, key)] = value

        if run_type == "eval":
            if kind == "agentic" and "score" not in measured:
                # In percent, as every eval's score. A trial that got no reward counts as 0.
                share = record.get("accuracy", record.get("mean_reward_all_trials"))
                measured["score"] = None if share is None else share * 100
            if measured.get("score") is not None:
                measured["accuracy_check"] = self._ACCURACY_CHECK.get(record.get("status"), 1)
        elif run_type == "benchmark" and "num_successful" in measured:
            measured["num_requests"] = measured["num_successful"] + measured.get("failed_requests", 0)

        name = record.get("task_name") or record.get("name") or record.get("test_name")
        point = self._POINT.search(name or "")
        input_length, output_length, load, max_load = point.groups() if point else (None,) * 4
        config_params = {
            **model_spec_data,
            "report_section_kind": kind,
            "armory_version": metadata["armory_version"],
            "report_id": metadata.get("report_id"),
            "model_impl": metadata.get("model_impl"),
            **{key: record.get(key) for key in ("test_name", "status", "attempts", "reason")},
            "grading": grading or None,
        }
        return self._create_complete_benchmark_run(
            pipeline=pipeline,
            job=job,
            data=record,
            run_type=run_type,
            measurements=self._create_measurements(
                job, "eval" if run_type == "eval" else "benchmark", measured, list(measured)
            ),
            device_info=metadata.get("device"),
            model_name=self._format_model_name(metadata, model_spec_data),
            model_type=model_spec_data.get("model_type"),
            docker_image=model_spec_data.get("docker_image"),
            dataset_name=name,
            input_seq_length=input_length,
            output_seq_length=output_length,
            batch_size=max_load if load == "max" else load,
            config_params={key: value for key, value in config_params.items() if value is not None},
        )

    def _stored_name(self, run_type, key) -> str:
        stored = self._STORED_NAMES.get(run_type, {}).get(key)
        if stored:
            return stored
        statistic = self._STATISTIC.fullmatch(key)
        if not statistic:
            return key
        metric, word = statistic.groups()
        return f"{word}_{metric}_ms" if metric in self._LATENCIES else f"{word}_{metric}"


_REPORT_TYPE_MAPPERS = {
    ("tt-shield", "blaze_release"): BlazeReleaseDataMapper,
    ("tt-shield", "vllm_bench_serve"): VllmBenchmarkDataMapper,
    ("tt-inference-server", "vllm_bench_serve"): VllmBenchmarkDataMapper,
    ("tt-shield", "guidellm_benchmark"): GuideLLMBenchmarkDataMapper,
    ("tt-inference-server", "guidellm_benchmark"): GuideLLMBenchmarkDataMapper,
    ("tt-shield", "armory"): ArmoryBenchmarkDataMapper,
}


_PROJECT_MAPPERS = {
    "tt-forge-onnx": ForgeBenchmarkDataMapper,
    "tt-xla": ForgeBenchmarkDataMapper,
    "tt-forge": ForgeBenchmarkDataMapper,
    "tt-mlir": ForgeBenchmarkDataMapper,
    # agentic-models writes Forge-shaped reports: run_type, model, config and a measurements list.
    "agentic-models": ForgeBenchmarkDataMapper,
    "tt-shield": ShieldBenchmarkDataMapper,
}


def _get_report_type(report_data):
    # tt-armory's tti_report.json names no type: only its metadata tells it from tt-inference-server's report.
    if (report_data.get("metadata") or {}).get("armory_version"):
        return "armory"
    return report_data.get("report_type")


def _get_mapper(pipeline_project, report_data):
    mapper_cls = _REPORT_TYPE_MAPPERS.get((pipeline_project, _get_report_type(report_data)))
    if mapper_cls:
        return mapper_cls()
    mapper_cls = _PROJECT_MAPPERS.get(pipeline_project)
    if mapper_cls:
        return mapper_cls()
    raise ValueError(f"No mapper found for project {pipeline_project}!")


def _map_benchmark_data(pipeline, job_id, report_data, model_spec_data=None):
    mapper = _get_mapper(pipeline.project, report_data)
    return mapper.map_benchmark_data(pipeline, job_id, report_data, model_spec_data)

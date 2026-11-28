#!/usr/bin/env python3
"""Verify and time the frozen Furnace-X3 packet workload on the leased V100."""

import argparse
import hashlib
import json
import math
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
from reference import CASES, ORDER_FILE, fields, load_publication, packet, sha256


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path("tests/benchmark.json")
SOURCE = Path("tests/bench_gpu.cu")
NVCC = Path("/usr/local/cuda-12.8/bin/nvcc")
GPU_UUID = "GPU-72785cc7-7de4-f849-e712-a03528e46823"
TIMEOUT_S = 1800
PHASES = ("staging", "compute", "output", "end_to_end")


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Budget:
    def __init__(self):
        bounds = [TIMEOUT_S]
        if "VULCAN_EXECUTION_DEADLINE" in os.environ:
            bounds.append(float(os.environ["VULCAN_EXECUTION_DEADLINE"]) - time.time())
        if "VULCAN_PATROL_CHECK_TIMEOUT_S" in os.environ:
            bounds.append(float(os.environ["VULCAN_PATROL_CHECK_TIMEOUT_S"]))
        require(all(math.isfinite(seconds) and seconds > 0 for seconds in bounds),
                "Invalid or expired Runtime deadline")
        # Reserve half of the shortest bound for retirement and evidence collection.
        self.deadline = time.monotonic() + min(bounds) / 2

    def remaining(self):
        seconds = self.deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("Matched GPU work budget expired")
        return seconds


def command(argv, scratch, budget):
    result = subprocess.run(argv, cwd=scratch, env={**os.environ, "TMPDIR": str(scratch)},
                            timeout=budget.remaining(), capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"{argv!r} exited {result.returncode}:\n{result.stderr[-6000:]}")
    if result.stderr:
        print(result.stderr, file=sys.stderr, end="")
    return result.stdout


def read_manifest(raw):
    manifest = json.loads(raw)
    require(manifest["schema"] == "furnace-x3-matched-packet-baseline/v1" and
            manifest["case_order"] == list(CASES) and manifest["case_inputs"] == CASES and
            manifest["clock_hz"] == 100_000_000 and manifest["descriptor_counts"] == [1, 64] and
            manifest["warmup"] == 8 and manifest["repetitions"] == 31 and
            manifest["queue_config"] == {"ring_depth": 64, "quantum_bytes": 256, "burst_bytes": 256,
                                         "rate_q16_16": 0x01000000},
            "Manifest does not describe the admitted matched workload")
    return manifest


def summarize(observed, manifest, rows):
    gpu = observed["gpu"]
    require(gpu["uuid"] == GPU_UUID and gpu["ordinal"] == 0 and gpu["name"] and
            gpu["compute_capability"] == "7.0" and
            all(type(gpu[key]) is int and gpu[key] > 0
                for key in ("cuda_runtime_version", "cuda_driver_api_version")),
            "Missing or unexpected CUDA runtime/device identity")
    measurements = observed["measurements"]
    expected = [(case_id, count) for case_id in manifest["case_order"] for count in manifest["descriptor_counts"]]
    require([(result["id"], result["descriptors"]) for result in measurements] == expected,
            "GPU result set differs from the admitted workload")
    for result in measurements:
        name, count = result["id"], result["descriptors"]
        warmup, repetitions = manifest["warmup"], manifest["repetitions"]
        counts = result["comparison_counts"]
        require(counts == {"preflight": count, "warmup": count * warmup, "measured": count * repetitions},
                f"Incomplete GPU result comparisons for {name} batch={count}")
        raw = result["samples_ns"]
        require(len(raw) == repetitions and all(
            len(sample) == len(PHASES) and all(type(value) is int and value > 0 for value in sample) and
            sum(sample[:-1]) == sample[-1] for sample in raw),
            f"Missing or inconsistent GPU timing boundaries for {name} batch={count}")
        stats = {}
        for label, series in zip(PHASES, zip(*raw), strict=True):
            ordered = sorted(series)
            stats[label] = {"min": ordered[0], "median": statistics.median(ordered),
                            "p95": ordered[math.ceil(0.95 * len(ordered)) - 1], "max": ordered[-1]}
        result["spread_ns"] = stats
        completion = fields(rows[name])
        successful = completion["cpl_status"] == 0
        total = sum(counts.values())
        result["validation"] = {"row_bytes_compared": total * len(rows[name]),
                                "payload_bytes_compared": total * completion["cpl_bytes"],
                                "successful_payloads": total if successful else 0,
                                "absent_payloads": 0 if successful else total}
        if count == 1:
            result["descriptor_latency_ns"] = stats["end_to_end"]
        else:
            credited = count * completion["cpl_bytes"] if successful else 0
            duration = stats["end_to_end"]["median"]
            result["batch"] = {"descriptors": count, "credited_bytes": credited,
                               "denominator_median_ns": duration, "descriptors_per_second": count * 1e9 / duration,
                               "bytes_per_second": credited * 1e9 / duration}


def matched_gpu(scratch, budget, rows):
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    require(visible, "Runtime did not bind CUDA_VISIBLE_DEVICES for matched_gpu")
    manifest_raw = (ROOT / MANIFEST).read_bytes()
    manifest = read_manifest(manifest_raw)
    require(NVCC.is_file() and os.access(NVCC, os.X_OK), f"Pinned CUDA compiler is unavailable: {NVCC}")
    with NVCC.open("rb") as file:
        compiler_hash = hashlib.file_digest(file, "sha256").hexdigest()
    version = command([str(NVCC), "--version"], scratch, budget).strip()
    require(re.search(r"\brelease 12\.8,", version), f"Unexpected compiler version from {NVCC}: {version}")

    fixture = scratch / "bench.txt"
    fixture.write_text("".join(
        f"{name} {case['queue']} {case['cookie']} {case['declared_count']} {case['split']} "
        f"{packet(case).hex()} {rows[name].hex()}\n"
        for name, case in CASES.items()
    ), encoding="ascii")
    executable = scratch / "bench_gpu"
    compile_argv = [str(NVCC), "-O3", "-std=c++17", "-arch=sm_70", str(ROOT / SOURCE), "-o", str(executable)]
    command(compile_argv, scratch, budget)
    run_argv = [str(executable), str(fixture), str(manifest["warmup"]), str(manifest["repetitions"])]
    observed = json.loads(command(run_argv, scratch, budget))
    summarize(observed, manifest, rows)
    return {
        **observed,
        "cuda_visible_devices": visible,
        "compiler": {"path": str(NVCC), "resolved_path": str(NVCC.resolve(strict=True)), "sha256": compiler_hash,
                     "version": version},
        "compile_argv": compile_argv,
        "run_argv": run_argv,
        "manifest": manifest,
        "manifest_binding": {"path": str(MANIFEST), "sha256": sha256(manifest_raw)},
        "source": {"path": str(SOURCE), "sha256": sha256((ROOT / SOURCE).read_bytes())},
        "fixture_sha256": sha256(fixture.read_bytes()),
        "sample_columns": PHASES,
        "timing_clock": "host steady clock (ns); compute includes launch and synchronization, not kernel-only time",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--golden", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    options = parser.parse_args(argv)
    try:
        budget = Budget()
        rows, publication = load_publication(options.golden)
        with tempfile.TemporaryDirectory(prefix="furnace-x3-gpu-", dir="/tmp") as directory:
            result = matched_gpu(Path(directory), budget, rows)
        report = {"schema": "furnace-x3-native-verification/v1", "suite": "matched_gpu",
                  "publication": {**publication, "golden_path": str(options.golden),
                                  "case_order_path": str(options.golden.with_name(ORDER_FILE))},
                  "case_ids": list(CASES), "result": result,
                  "physical_execution": True, "fpga_hardware_access": False, "engineering_acceptance": False}
        payload = json.dumps(report, indent=2, allow_nan=False) + "\n"
        budget.remaining()
        options.report.parent.mkdir(parents=True, exist_ok=True)
        with options.report.open("x", encoding="utf-8") as file:
            file.write(payload)
        print(f"matched_gpu: verified and wrote {options.report}")
        return 0
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"matched_gpu: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Verify and time matched single-thread CPU and reserved CUDA packet workloads."""

import argparse
import json
import os
from pathlib import Path
import shutil
import statistics
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from reference import ROOT, archived_logs, attempt_logs, generated, hashes, require, result, sha, write_report


NVCC = "/usr/local/cuda-12.8/bin/nvcc"
LENGTHS = (0, 1, 7, 9, 31, 32, 63, 64, 65, 257, 4096, 8193)
PACKETS = 1536
WARMUP = 2
REPEATS = 9


BASELINE_H = r"""
#pragma once
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <stdexcept>
#include <vector>

struct Job { uint32_t offset, size, enable, e32; uint64_t e64; };
struct Answer { uint64_t crc64; uint32_t crc32, flags; };
static_assert(sizeof(Job) == 24 && sizeof(Answer) == 16, "Unexpected native ABI");

template <typename T> std::vector<T> load(const char* path) {
    std::ifstream in(path, std::ios::binary | std::ios::ate);
    if (!in) throw std::runtime_error(path);
    const auto size = in.tellg();
    if (size <= 0 || size % sizeof(T)) throw std::runtime_error("Invalid fixture size");
    std::vector<T> data(static_cast<size_t>(size) / sizeof(T));
    in.seekg(0);
    if (!in.read(reinterpret_cast<char*>(data.data()), size)) throw std::runtime_error(path);
    return data;
}

struct Workload {
    std::vector<uint8_t> in, payload;
    std::vector<Job> jobs;
    std::vector<Answer> expected, actual;
    int warmup, repeats;

    Workload(int argc, char** argv) {
        if (argc != 6) throw std::runtime_error("Expected jobs, payload, oracle, warmup and repeats");
        jobs = load<Job>(argv[1]);
        in = load<uint8_t>(argv[2]);
        expected = load<Answer>(argv[3]);
        warmup = std::stoi(argv[4]);
        repeats = std::stoi(argv[5]);
        size_t bytes = 0;
        for (auto j : jobs) {
            if (j.offset != bytes || j.enable > 3) throw std::runtime_error("Invalid job fields");
            bytes += j.size;
        }
        if (jobs.size() != expected.size() || bytes != in.size() || warmup < 1 || repeats < 1)
            throw std::runtime_error("Unexpected dimensions");
        actual.resize(jobs.size());
        payload.resize(in.size());
    }

    void verify(int n, double compute, double inclusive) const {
        for (size_t j = 0; j < jobs.size(); j++) {
            const auto& job = jobs[j];
            if (std::memcmp(&actual[j], &expected[j], sizeof(Answer)) != 0 ||
                std::memcmp(payload.data() + job.offset, in.data() + job.offset, job.size) != 0) {
                std::fprintf(stderr, "Mismatch repeat=%d job=%zu length=%u\n", n, j, job.size);
                throw std::runtime_error("Native result differs from independent oracle");
            }
        }
        std::printf("SAMPLE %d %.12g %.12g %zu %zu\n", n, compute, inclusive, jobs.size(), in.size());
    }

    void poison() {
        for (size_t i = 0; i < in.size(); ++i) payload[i] = in[i] ^ 255;
        for (size_t i = 0; i < expected.size(); ++i) {
            const auto row = expected[i];
            actual[i] = Answer{~row.crc64, ~row.crc32, ~row.flags};
        }
    }
};

inline double seconds(std::chrono::steady_clock::time_point start) {
    return std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
}

inline void tables(uint32_t* t32, uint64_t* t64) {
    for (unsigned i = 0; i < 256; i++) {
        uint32_t a = i;
        uint64_t b = i;
        for (unsigned j = 0; j < 8; j++) {
            a = (a >> 1) ^ ((a & 1) ? 0x82f63b78u : 0u);
            b = (b >> 1) ^ ((b & 1) ? 0x9a6c9329ac4bc9b5ull : 0ull);
        }
        t32[i] = a;
        t64[i] = b;
    }
}
"""


def fixture(directory, count):
    remaining = set(LENGTHS)
    with ((directory / "jobs.bin").open("xb") as jobs,
          (directory / "payload.bin").open("xb") as payload,
          (directory / "answers.bin").open("xb") as answers):
        offset = 0
        sizes = {}
        for i in range(count):
            length = LENGTHS[(i * 7 + i // len(LENGTHS)) % len(LENGTHS)]
            data = generated(length, i + 17)
            crc32, crc64, _, _ = result(data, 0, 0, 0)
            enable = (i // 3) & 3
            e32, e64 = crc32 ^ ((i >> 2) & 1), crc64 ^ ((i >> 4) & 1)
            flags = enable & (int(e32 != crc32) | (int(e64 != crc64) << 1))
            jobs.write(struct.pack("<IIIIQ", offset, length, enable, e32, e64))
            payload.write(data)
            answers.write(struct.pack("<QII", crc64, crc32, flags))
            offset += length
            sizes[length] = sizes.get(length, 0) + 1
            remaining.discard(length)
    require(not remaining, f"Missing matched packet sizes: {remaining}")
    return offset, sizes


def cpulist(spec):
    found = set()
    for item in spec.split(","):
        start, sep, end = item.partition("-")
        found.update(range(int(start), int(end) + 1) if sep else (int(start),))
    return found


def choose_cpu():
    affinity = os.sched_getaffinity(0)
    mems = next(line.split(":", 1)[1].strip() for line in Path("/proc/self/status").read_text().splitlines()
                if line.startswith("Mems_allowed_list:"))
    allowed_nodes = cpulist(mems)
    for node in sorted(allowed_nodes):
        path = Path(f"/sys/devices/system/node/node{node}/cpulist")
        if path.is_file() and (local := cpulist(path.read_text().strip()) & affinity):
            return min(local), node
    raise ValueError(f"No allowed CPU local to allowed NUMA nodes {sorted(allowed_nodes)}")


def run_logged(argv, directory, name, timeout):
    proc = subprocess.run(argv, capture_output=True, timeout=timeout)
    (directory / f"{name}.stdout.log").write_bytes(proc.stdout)
    (directory / f"{name}.stderr.log").write_bytes(proc.stderr)
    require(proc.returncode == 0, f"{name} exited {proc.returncode}; see {directory}")
    return proc.stdout.decode("utf-8")


def compile_backend(backend, compiler, scratch, logdir):
    (scratch / "baseline.h").write_text(BASELINE_H, encoding="ascii")
    source = "tests/cpu_baseline.cpp" if backend == "cpu" else "tests/gpu_baseline.cu"
    flags = (["-O3", "-std=c++17", "-Wall", "-Wextra"] if backend == "cpu"
             else ["-O3", "-std=c++17", "-arch=compute_70"])
    cmd = [compiler, *flags, "-I", str(scratch), str(ROOT / source), "-o", str(scratch / "baseline")]
    version = run_logged([compiler, "--version"], logdir, "compiler", 20).strip()
    run_logged(cmd, logdir, "compile", 180)
    return cmd, {"path": compiler, "sha256": sha(compiler), "version": version}, source


def samples(stdout, packets, nbytes):
    rows = []
    for line in stdout.splitlines():
        if not line.startswith("SAMPLE "):
            continue
        _, index, compute, inclusive, count, called_bytes = line.split()
        require(int(index) == len(rows) - WARMUP and int(count) == packets and int(called_bytes) == nbytes,
                f"Sample dimensions differ: {line}")
        values = (float(compute), float(inclusive))
        require(all(0 < value < 3600 for value in values), f"Invalid native timing: {line}")
        rows.append(values)
    require(len(rows) == WARMUP + REPEATS, "Missing independently checked repeats")
    return rows


def distribution(values, byte_count):
    return {"seconds": values, "median": statistics.median(values), "min": min(values), "max": max(values),
            "p10": statistics.quantiles(values, n=10, method="inclusive")[0],
            "p90": statistics.quantiles(values, n=10, method="inclusive")[-1],
            "logical_bytes_per_second": [byte_count / x for x in values]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--backend", choices=("cpu", "gpu"), required=True)
    parser.add_argument("--nvcc")
    parser.add_argument("--gpu-uuid")
    args = parser.parse_args()
    out = ROOT / f"evidence/furnace-matched-{args.backend}.json"
    require(not out.exists(), f"Report already exists: {out}")
    if args.backend == "gpu":
        visible = os.environ.get("CUDA_VISIBLE_DEVICES")
        require(args.nvcc == NVCC and args.gpu_uuid and visible and len(visible.split(",")) == 1,
                "GPU run requires pinned nvcc and the managed single-device reservation")
        compiler = args.nvcc
    else:
        require(args.nvcc is None and args.gpu_uuid is None, "GPU flags are invalid for CPU baseline")
        compiler = shutil.which("c++")
        require(compiler is not None, "Native C++ compiler is missing")

    logdir = attempt_logs(out)
    with TemporaryDirectory(prefix="furnace-baseline-", dir="/tmp") as tmp:
        scratch = Path(tmp)
        compile_cmd, tool, source = compile_backend(args.backend, compiler, scratch, logdir)
        if args.backend == "cpu":
            cpu, node = choose_cpu()
            os.sched_setaffinity(0, {cpu})
            require(os.sched_getaffinity(0) == {cpu}, "Could not pin NUMA-local CPU thread")
            hardware = {"logical_cpu": cpu, "numa_node": node, "threads": 1,
                        "allocation": "native host buffers first-touched after CPU pinning",
                        "lscpu": json.loads(run_logged(["lscpu", "--json"], logdir, "lscpu", 20))}
        else:
            inventory = run_logged(["nvidia-smi", "-i", args.gpu_uuid,
                                    "--query-gpu=uuid,name,driver_version,pci.bus_id",
                                    "--format=csv,noheader"], logdir, "gpu", 20).strip().split(", ")
            require(len(inventory) == 4 and inventory[0] == args.gpu_uuid, "Reserved GPU identity missing")
            hardware = dict(zip(("uuid", "name", "driver_version", "pci_bus_id"), inventory, strict=True))
            hardware["cuda_visible_devices"] = visible
        nbytes, sizes = fixture(scratch, PACKETS)
        fixtures = ("jobs.bin", "payload.bin", "answers.bin")
        inputs = {name: sha(scratch / name) for name in fixtures}
        cmd = [str(scratch / "baseline"), *(str(scratch / name) for name in fixtures), str(WARMUP), str(REPEATS)]
        stdout = run_logged(cmd, logdir, "native", 300)
        if args.backend == "gpu":
            identity = [line.split() for line in stdout.splitlines() if line.startswith("CUDA_DEVICE ")]
            require(len(identity) == 1 and len(identity[0]) == 4 and identity[0][1].lower() == args.gpu_uuid.lower(),
                    "The CUDA executable did not use the exact reserved physical GPU")
            hardware.update(cuda_runtime=int(identity[0][2]), cuda_driver_api=int(identity[0][3]))
        require(inputs == {name: sha(scratch / name) for name in fixtures}, "Baseline fixture changed")
        checked = samples(stdout, PACKETS, nbytes)
        compute, inclusive = zip(*checked[WARMUP:], strict=True)
        write_report(out, {
            "schema": "furnace-matched-baseline/v1", "status": "passed", "backend": args.backend,
            "compiler": tool, "hardware": hardware, "commands": {"compile": compile_cmd, "run": cmd},
            "log_directory": str(logdir), "raw_logs": archived_logs(logdir),
            "sources": hashes([source, "tests/matched_baselines.py", "tests/reference.py"]),
            "fixture_sha256": inputs, "generated_abi_sha256": sha(scratch / "baseline.h"),
            "packet_sizes": sizes, "packets": PACKETS, "logical_payload_bytes": nbytes,
            "warmup": [{"compute_s": x, "inclusive_s": y} for x, y in checked[:WARMUP]],
            "repeats": REPEATS, "checked_packet_results": PACKETS * len(checked), "mismatch_count": 0,
            "compute_scope": "both CRCs, expectation checks and full logical payload forwarding",
            "inclusive_scope": "host input to host output, including CUDA copies and synchronization when used",
            "compute": distribution(compute, nbytes), "transfer_inclusive": distribution(inclusive, nbytes),
        })
    print(f"{args.backend}: {PACKETS} matched packets x {REPEATS} measured repeats; {out}")


if __name__ == "__main__":
    main()

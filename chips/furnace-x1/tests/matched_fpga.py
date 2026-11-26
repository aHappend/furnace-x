"""Replay the retained CPU/CUDA fixture at the 512-bit RTL streaming boundary."""

import argparse
import os
from pathlib import Path
import statistics
import struct
import sys
from tempfile import TemporaryDirectory
import time

sys.dont_write_bytecode = True
from matched_baselines import PACKETS, REPEATS, WARMUP, fixture
from reference import (ROOT, SOURCES, attempt_logs, hashes, packet_beats, phase_text,
                       require, rtl_sources, sha, simulate, write_report)


TB = "tests/matched_fpga_tb.sv"
CLOCK_HZ = 100_000_000
PAYLOAD_BYTES = 1_640_704
# E055 and E057, run-0002 attempts 7 and 8.
FIXTURE_SHA256 = {
    "jobs.bin": "43efc05143ea584308a4dcb664984013eadfc8a98e034b345984cca591d281df",
    "payload.bin": "90c0d962007b16a4f1a4751adb0c3d19b024ab236899e3e6a6ccb28953979c6e",
    "answers.bin": "69210df8c9d05fb6eae75df039f24f0614ec82fb705b54c601b7ceeccf3caf4a",
}


def stream_vectors(directory, packets, nbytes):
    jobs = list(struct.iter_unpack("<IIIIQ", (directory / "jobs.bin").read_bytes()))
    answers = list(struct.iter_unpack("<QII", (directory / "answers.bin").read_bytes()))
    payload = (directory / "payload.bin").read_bytes()
    require(len(jobs) == len(answers) == packets and len(payload) == nbytes, "Fixture dimensions differ")
    beats, results = [], []
    end = 0
    for packet, ((offset, length, enable, e32, e64), (crc64, crc32, flags)) in enumerate(
            zip(jobs, answers, strict=True)):
        require(offset == end and offset + length <= nbytes and enable <= 3 and flags <= 3,
                f"Invalid fixture job {packet}")
        end = offset + length
        for data, keep, last in packet_beats(payload[offset:end], 64, salt=packet + 19):
            word = int.from_bytes(data, byteorder="little")
            beats.append(f"{word:0128x} {keep:016x} {int(last):x} {enable:x} {e32:08x} {e64:016x}\n")
        results.append(f"{len(beats)} {length} {crc32:08x} {crc64:016x} {flags:x}\n")
    require(end == nbytes, "Fixture did not consume the full logical payload")
    return {"matched_beats.txt": "".join(beats), "matched_results.txt": "".join(results)}, len(beats)


def read_samples(stdout, beats, packets, nbytes):
    rows = []
    for line in stdout.splitlines():
        if not line.startswith("MATCHED_FPGA_SAMPLE "):
            continue
        _, *fields = line.split()
        (index, first, final_input, final_payload, final_result,
         input_beats, payload_beats, payload_packets, crc_packets, payload_bytes) = map(int, fields)
        require(index == len(rows) - WARMUP
                and (input_beats, payload_beats, payload_packets, crc_packets, payload_bytes)
                == (beats, beats, packets, packets, nbytes), f"Invalid sample dimensions: {line}")
        require(0 <= first <= final_input < min(final_payload, final_result), f"Invalid edge order: {line}")
        cycles = max(final_payload, final_result) - first
        rows.append({
            "index": index, "first_input_edge": first, "last_input_edge": final_input,
            "last_payload_edge": final_payload, "last_crc_edge": final_result, "cycles": cycles,
            "seconds_at_100_mhz": cycles / CLOCK_HZ,
            "logical_bytes_per_second_at_100_mhz": nbytes * CLOCK_HZ / cycles,
            "checked_payload_beats": payload_beats, "checked_payload_packets": payload_packets,
            "checked_crc_packets": crc_packets, "checked_logical_payload_bytes": payload_bytes,
        })
    require(len(rows) == WARMUP + REPEATS and "MATCHED_FPGA_PASS" in stdout.splitlines(),
            "Missing a fully checked warmup or measured sample")
    return rows


def distribution(values):
    deciles = statistics.quantiles(values, n=10, method="inclusive")
    return {"samples": values, "min": min(values), "max": max(values),
            "median": statistics.median(values), "p10": deciles[0], "p90": deciles[-1]}


def simulation_timeout(start):
    check_limit = float(os.environ.get("VULCAN_PATROL_CHECK_TIMEOUT_S", "1800"))
    deadline = min(start + check_limit, float(os.environ.get("VULCAN_EXECUTION_DEADLINE", "inf")))
    # Leave half the remaining managed budget for staging, log capture and retirement.
    timeout = int((deadline - time.time()) / 2)
    require(timeout >= 1, "Managed simulation deadline exhausted")
    return timeout


def main():
    start = time.time()
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    require(not args.report.exists(), f"Report already exists: {args.report}")
    sources = [SOURCES, *rtl_sources(constraints=True), TB]
    dependencies = ["tests/matched_fpga.py", "tests/matched_baselines.py", "tests/reference.py", *sources]
    source_hashes = hashes(dependencies)
    with TemporaryDirectory(prefix="furnace-matched-fixture-", dir="/tmp") as tmp:
        directory = Path(tmp)
        nbytes, sizes = fixture(directory, PACKETS)
        fixture_hashes = {name: sha(directory / name) for name in FIXTURE_SHA256}
        require(nbytes == PAYLOAD_BYTES and fixture_hashes == FIXTURE_SHA256,
                f"Fixture differs from retained CPU/CUDA evidence: bytes={nbytes}, sha256={fixture_hashes}")
        vectors, beats = stream_vectors(directory, PACKETS, nbytes)

    sim = simulate("matched_fpga_tb", sources, vectors, attempt_logs(args.report) / "rtl",
                   defines=(f"NUM_BEATS={beats}", f"NUM_PACKETS={PACKETS}", f"NUM_BYTES={nbytes}",
                            f"NUM_WARMUP={WARMUP}", f"NUM_REPEATS={REPEATS}"),
                   timeout=simulation_timeout(start))
    stdout = phase_text(sim, "run")
    if sim["runner_exit"] != 0:
        witness = next((line for line in stdout.splitlines() if "MATCHED_FPGA_ASSERT" in line), "")
        raise ValueError(f"FPGA replay failed; logs: {sim['log_directory']}\n{witness}")
    samples = read_samples(stdout, beats, PACKETS, nbytes)
    require(hashes(dependencies) == source_hashes, "Matched FPGA check inputs changed during replay")
    measured = samples[WARMUP:]
    write_report(args.report, {
        "schema": "furnace-matched-fpga/v1", "status": "passed",
        "hardware": {"target_device": "10AX115N3F40E2SG", "data_width_bits": 512,
                     "physical_execution": False, "reference_clock_hz": CLOCK_HZ},
        "scope": "Verilator streaming-core RTL only; continuous input, payload and CRC sinks always ready",
        "timing_boundary": "Elapsed cycles = later final payload or CRC handshake edge minus first input handshake edge",
        "excluded": ["reset and inter-batch idle", "host/simulator wall time", "PCIe and DDR transfers",
                     "physical SoftReg latency"],
        "baseline_evidence": {"matched_cpu": "run-0002/attempt-0007 (E055)",
                              "matched_gpu": "run-0002/attempt-0008 (E057)"},
        "fixture_sha256": fixture_hashes, "sources": source_hashes, "simulation": sim,
        "packet_sizes": sizes, "packets": PACKETS, "logical_payload_bytes": nbytes, "beats": beats,
        "warmup": samples[:WARMUP], "repeats": REPEATS, "measured": measured,
        "distributions": {key: distribution([row[key] for row in measured])
                          for key in ("cycles", "seconds_at_100_mhz", "logical_bytes_per_second_at_100_mhz")},
        "checked_packet_results": PACKETS * len(samples), "mismatch_count": 0,
    })
    print(f"FPGA core: {PACKETS} matched packets x {REPEATS} measured repeats; {args.report}")


if __name__ == "__main__":
    main()

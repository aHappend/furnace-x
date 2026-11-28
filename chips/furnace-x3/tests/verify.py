#!/usr/bin/env python3
"""Isolated native verification for the admitted Furnace-X3 contracts."""

import argparse
import concurrent.futures
import json
import math
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from reference import (CASES, RSS_KEY, VLAN_TCP6, completion_error, fields,
                       load_publication, packet, sha256, successful)


ROOT = Path(__file__).resolve().parents[1]
TARGET = "bedrock-longspeak-arria10"
MATRIX = [(width, size, sg) for width in (64, 512) for size, sg in ((1, 1), (65, 3), (9216, 16))]
SEEDS = (17, 43, 89)
SHELL = ["fpga/longspeak/Types/ShellTypes.sv", "fpga/longspeak/longspeak_dma_cdc.sv",
         "fpga/longspeak/SoftShell.sv"]
HIL_CASES = tuple(CASES)[:3]
HIL_API = "platform-inputs/netsys17/host-board-reference.json"
HIL_PROJECTION = "tests/run-0002/furnace_x3_hil_oracle_v2.json"
MAGIC = "0x4655524e41434558"
CAPS = {"behavior": 7200, "softshell_integration": 3600, "negative_control": 7200,
        "matched_cpu": 2400, "board_binding": 900}


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Budget:
    def __init__(self, check):
        bounds = [CAPS[check]]
        if "VULCAN_EXECUTION_DEADLINE" in os.environ:
            bounds.append(float(os.environ["VULCAN_EXECUTION_DEADLINE"]) - time.time())
        if "VULCAN_PATROL_CHECK_TIMEOUT_S" in os.environ:
            bounds.append(float(os.environ["VULCAN_PATROL_CHECK_TIMEOUT_S"]))
        require(all(math.isfinite(x) and x > 0 for x in bounds), "Invalid or expired Runtime deadline")
        # Leave time for independent parallel jobs to drain and for Runtime to collect evidence.
        self.deadline = time.monotonic() + min(bounds) / 1.5

    def remaining(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 1:
            raise TimeoutError("Insufficient Runtime deadline after verification headroom")
        return remaining


def read_json(path):
    return json.loads(Path(path).read_bytes())


def named_binding(path):
    return {"path": path, "sha256": sha256((ROOT / path).read_bytes())}


def board_binding(rows, publication):
    from vulcan_agent.board_campaign import workload_payload, workload_protocol, workload_vectors

    api = read_json(ROOT / HIL_API)
    board = read_json(ROOT / "fpga/board_hil.json")
    config = api["platform_config_template"]
    require(read_json(ROOT / "tests/platform_config.json") == config, "NETSYS17 config differs from reference")
    require(board.keys() == {"expected_magic_hex", "runs", "native_collector", "experiment_plan"} and
            board["expected_magic_hex"] == MAGIC and board["runs"] == 3, "Invalid board scope or repeat count")
    require((ROOT / "tests/collector.py").read_text() == api["collector_entrypoint"]["exact_python_source"],
            "Collector is not the reference managed entrypoint")
    require(named_binding(config["prior_campaign"])["sha256"] == config["prior_campaign_sha256"] and
            named_binding(config["prior_campaign_result"])["sha256"] == config["prior_campaign_result_sha256"] and
            named_binding(config["prior_image"])["sha256"] == api["prior_image_sha256"],
            "Prior App1 restoration bindings disagree")
    native = board["native_collector"]
    template = api["board_hil_json_contract"]["required_top_level_fields"]["native_collector"]
    require(native == {**template, "configuration": named_binding("tests/platform_config.json"),
                       "api_sources": [named_binding(HIL_API)],
                       "workload_sources": {"business_script": named_binding("tests/business-test.ps1"),
                                            "companion": named_binding("tests/Workload.cs")}},
            "Native collector command, ownership or source binding mismatch")
    experiment = board["experiment_plan"]
    protocol = workload_protocol(board)
    require(experiment.keys() == {"protocol", "workload_protocol", "vectors"} and
            experiment["protocol"] == "reviewed-native-v1" and protocol == "softreg-readback/v1" and
            [v["id"] for v in experiment["vectors"]] == list(HIL_CASES), "Invalid managed vector order")
    projection = read_json(ROOT / HIL_PROJECTION)
    require(projection == {"schema": "furnace-x3-hil-oracle-projection/v1", "publication": publication,
                           "cases": {name: {"inputs": CASES[name], "outputs": fields(rows[name]),
                                            "output_hex": rows[name].hex()} for name in HIL_CASES}},
            "Projection does not encode the complete frozen unsigned rows")
    projection_binding = named_binding(HIL_PROJECTION)
    for vector in experiment["vectors"]:
        name = vector["id"]
        stimulus, expected = f"tests/hil_{name}_input.json", f"tests/hil_{name}_expected.bin"
        require(vector == {"id": name, "input": named_binding(stimulus), "expected": named_binding(expected),
                           "oracle_source": projection_binding, "comparison": {"format": "bytes"}},
                f"Invalid staged hash binding for {name}")
        require(read_json(ROOT / stimulus) == {"inputs": CASES[name]} and
                (ROOT / expected).read_bytes() == rows[name], f"Staging or expected bytes differ for {name}")
    staged = workload_payload(board, protocol, workload_vectors(ROOT, board, protocol))
    expected_vectors = [{"id": name, "inputs": CASES[name]} for name in HIL_CASES]
    require(staged == {"schema": 1, "workload_protocol": "softreg-readback/v1",
                       "runs": [{"vectors": expected_vectors} for _ in range(3)]},
            "Runtime staging does not match the full independent input objects")
    return {"projection": projection_binding, "vector_count": len(HIL_CASES), "physical_runs_planned": 3,
            "runtime_staging_payload_sha256": sha256(json.dumps(staged, sort_keys=True).encode()),
            "hardware_access": False, "bindings": board}


def observed_command(command, budget, cwd=ROOT, **kwargs):
    return subprocess.run(command, cwd=cwd, text=True, capture_output=True,
                          timeout=budget.remaining(), **kwargs)


def succeeded(result):
    if result.returncode:
        raise RuntimeError(f"Command {result.args} exited {result.returncode}:\n{result.stderr[-5000:]}"
                           f"\n{result.stdout[-3000:]}")
    return result.stdout


def matched_cpu(rows, scratch, budget):
    name = "tests/benchmark.json"
    manifest = read_json(ROOT / name)
    require(manifest["case_order"] == list(CASES) and manifest["descriptor_counts"] == [1, 64] and
            manifest["case_inputs"] == CASES and manifest["queue_config"] == {
                "ring_depth": 64, "quantum_bytes": 256, "burst_bytes": 256, "rate_q16_16": 16777216} and
            manifest["clock_hz"] == 100_000_000 and manifest["warmup"] > 0 and manifest["repetitions"] > 1,
            "Invalid matched workload manifest")
    fixture = scratch / "bench.txt"
    fixture.write_text("".join(
        f"{case_id} {case['queue']} {case['cookie']} {case['declared_count']} {case['split']} "
        f"{packet(case).hex()} {rows[case_id].hex()}\n"
        for case_id, case in CASES.items()
    ), encoding="ascii")
    exe = scratch / "cpu"
    compiler = shutil.which("g++")
    require(compiler, "g++ unavailable")
    cmd = [compiler, "-O3", "-std=c++17", "-Wall", "-Wextra", "-Werror", str(ROOT / "tests/bench_cpu.cpp"),
           "-o", str(exe)]
    succeeded(observed_command(cmd, budget))
    cpu_id = min(os.sched_getaffinity(0))
    invocation = [str(exe), str(fixture), str(manifest["warmup"]), str(manifest["repetitions"])]
    samples = json.loads(succeeded(observed_command(
        invocation, budget, preexec_fn=lambda: os.sched_setaffinity(0, {cpu_id}))))
    expected = [(case_id, count) for case_id in CASES for count in (1, 64)]
    require([(r["id"], r["descriptors"]) for r in samples] == expected, "CPU result set is incomplete")
    for result in samples:
        raw = result["samples_ns"]
        require(len(raw) == manifest["repetitions"] and all(
            len(row) == 4 and all(type(value) is int and value > 0 for value in row) and
            sum(row[:3]) == row[-1] for row in raw), "Missing or inconsistent CPU timing boundaries")
        result["spread_ns"] = {}
        for label, series in zip(("staging", "compute", "output", "end_to_end"), zip(*raw), strict=True):
            ordered = sorted(series)
            result["spread_ns"][label] = {"min": ordered[0], "median": statistics.median(ordered),
                                          "p95": ordered[math.ceil(0.95 * len(ordered)) - 1], "max": ordered[-1]}
        if result["descriptors"] == 64:
            credited = 64 * fields(rows[result["id"]])["cpl_bytes"]
            duration = result["spread_ns"]["end_to_end"]["median"]
            result["batch"] = {"denominator_median_ns": duration, "descriptors": 64,
                               "credited_bytes": credited, "descriptors_per_second": 64e9 / duration,
                               "bytes_per_second": credited * 1e9 / duration}
    cpu_info = Path("/proc/cpuinfo").read_text().split("\n\n")
    model = next((re.search(r"^model name\s*:\s*(.+)", block, flags=re.M).group(1) for block in cpu_info
                  if re.search(rf"^processor\s*:\s*{cpu_id}$", block, flags=re.M)
                  and re.search(r"^model name\s*:\s*(.+)", block, flags=re.M)), None)
    require(model, "Pinned CPU model unavailable")
    return {"manifest": manifest, "manifest_binding": named_binding(name),
            "fixture_sha256": sha256(fixture.read_bytes()),
            "source": named_binding("tests/bench_cpu.cpp"), "compile_argv": cmd, "run_argv": invocation,
            "compiler": succeeded(observed_command([compiler, "--version"], budget)).splitlines()[0],
            "cpu": {"model": model, "logical_cpu": cpu_id, "threads": 1}, "measurements": samples}


def synth_packet(rng, count):
    data = rng.randbytes(count)
    return data if count < 14 else data[:12] + b"\x88\xb5" + data[14:]


def expected_tokens(raw, data, header=None, rule=0, action=0):
    value = fields(raw)
    return (f"{value['crc32c']:08x} {value['crc64_nvme']:016x} {value['rss_hash']:08x} "
            f"{value['meta_flags']:02x} {header or 0:0128x} {rule} {action:08x} {value['cpl_cookie']:08x} "
            + " ".join(f"{byte:02x}" for byte in data))


def dma_line(queue, slot, seq, cookie, data, sizes, declared=None, fault=0, status=0,
             cancel=0, frozen=None):
    if status:
        row, header = completion_error(queue, status, 0 if fault == 2 else cookie), 0
    else:
        row, header = successful(data, queue, cookie)
    if frozen is not None:
        require(row == frozen, f"Native fixture disagrees with frozen case cookie={cookie}")
        row = frozen
    return (f"2 {queue} {slot} {seq:08x} {cookie:08x} {declared if declared is not None else len(data)} "
            f"{len(data)} {len(sizes)} {status} {fault} {cancel} {queue} "
            f"{expected_tokens(row, data, header)} " + " ".join(map(str, sizes)))


def legacy_line(data, index, rule=0, action=0, malformed=False, key=RSS_KEY):
    row, header = successful(data, 0, 0, key)
    if rule:
        row = row[:20] + bytes([row[20] | 8]) + row[21:]
    mismatch = 0 if malformed else index % 4
    return f"3 {len(data)} {int(index == 0)} {mismatch} {int(malformed)} {expected_tokens(row, data, header, rule, action)}"


def ring_line(queue, depth, *, quantum=9216, rate=0xFFFF0000, burst=9216, code=0,
              enabled=1, address_delta=0):
    return f"1 {queue} {depth} {quantum} {rate:x} {burst} {code} {enabled} {address_delta}"


def oracle_lines(rows):
    lines = []
    for name, case in CASES.items():
        q = case["queue"]
        split = case["split"]
        sizes = [case["count"]] if not split else [split, case["count"] - split]
        lines += ["0 1", ring_line(q, 1),
                  dma_line(q, 0, 1, case["cookie"], packet(case), sizes, declared=case["declared_count"],
                           status=fields(rows[name])["cpl_status"], frozen=rows[name])]
    return lines


def matrix_lines(size, max_sg, seed):
    rng = random.Random(seed)
    depths = [1, 3, 3, 3, 1, 3, 8 if size == 9216 else 3, 256 if size == 9216 else 3]
    lines = ["0 1", ring_line(0, 0, code=1), ring_line(0, 257, code=1),
             ring_line(0, 1, address_delta=1, code=1), ring_line(0, 1, quantum=0, code=1),
             "5 0 1 2", "6"]
    lines += [ring_line(q, depth) for q, depth in enumerate(depths)]
    lines += ["5 0 2 2", "5 1 ffffffff 2", "5 0 0 0"]
    for seq in range(8):
        for q, depth in enumerate(depths):
            length = min(size, rng.randint(1, 72))
            if seq == 7 and q == 7:
                length = size
                nseg = max_sg
            else:
                nseg = rng.randint(1, min(length, max_sg))
            cuts = [0] + sorted(rng.sample(range(1, length), nseg - 1)) + [length]
            sizes = [b - a for a, b in zip(cuts, cuts[1:])]
            lines.append(dma_line(q, seq % depth, seq + 1, 0x20000 + seq * 8 + q,
                                  synth_packet(rng, length), sizes, cancel=6 if seq == q == 0 else 0))
    for seq, (status, fault) in enumerate(((1, 3), (3, 1), (4, 2), (2, 4)), 9):
        lines.append(dma_line(0, 0, seq, 0xf000 + seq, b"\x9a", [1], fault=fault, status=status))
    if size == 9216:
        # Exercise slot 255 and its actual successor; depth alone would not test wrap.
        for seq in range(9, 258):
            lines.append(dma_line(7, (seq - 1) % 256, seq, 0x40000 + seq, b"\xd6", [1]))
    for phase in range(1, 6):
        lines += ["0 1", ring_line(0, 1), dma_line(0, 0, 1, 0xff00 + phase, b"\x61", [1], cancel=phase),
                  ring_line(0, 1), dma_line(0, 0, 1, 0xab00 + phase, b"\x63", [1])]
    lines += ["0 0"]
    for index in range(16):
        data = (packet(CASES["udp_cross_beat"]) if index == 1 else synth_packet(rng, 1 + (index * 27) % 128))
        lines.append(legacy_line(data, index))
    base = packet(CASES["udp_cross_beat"])
    _, header = successful(base, 0, 0)
    mask = (0xFFFF << 329) | (0xFFFF << 256)
    lines += [f"4 0 {i} {header:0128x} {mask:0128x} {action:08x} 1 0"
              for i, action in ((23, 0x23a), (5, 0x51), (2, 0x21))]
    lines.append(legacy_line(base, 2, rule=2, action=0x21))
    lines += ["4 2 0 0 0 0 0 0", "4 3 0 0 0 a01 0 0", legacy_line(base, 3, action=0xa01)]
    lines.append(legacy_line(b"\x31\x40", 3, action=0xa01, malformed=True))
    changed_key = bytes(range(len(RSS_KEY)))
    lines += [legacy_line(VLAN_TCP6, 2, action=0xa01),
              f"4 1 0 0 0 0 0 {changed_key.hex()}",
              legacy_line(VLAN_TCP6, 2, action=0xa01, key=changed_key)]
    return lines


def rollover_lines():
    return ["0 1", ring_line(0, 3), "5 0 fffffffb 2", "5 0 0 2"] + [
        dma_line(0, i % 3, seq, 0x1350 + i, bytes([10 + i]), [1])
        for i, seq in enumerate((0xfffffffd, 0xfffffffe, 0xffffffff, 0, 1))
    ]


def write_fixture(path, lines):
    path.write_text("0\n" + "\n".join(lines) + "\n", encoding="ascii")
    return path


def shell_fixture(path, publication_rows):
    rows = []
    for label, case in CASES.items():
        rows.append((case, packet(case), publication_rows[label]))
    data = synth_packet(random.Random(513), 513)
    rows.append((dict(queue=6, count=513, declared_count=513, split=0, cookie=0x513),
                 data, successful(data, 6, 0x513)[0]))
    lines = []
    for case, data, raw in rows:
        row = fields(raw)
        lines.append(f"{case['queue']} {case['count']} {case['declared_count']} {case['split']} "
                     f"{case['cookie']:x} {row['cpl_status']} {row['crc32c']:08x} {row['crc64_nvme']:016x} "
                     f"{row['rss_hash']:08x} {row['meta_flags']:02x} " + " ".join(f"{byte:02x}" for byte in data))
    path.write_text(f"{len(lines)}\n" + "\n".join(lines) + "\n", encoding="ascii")
    return path


MUTANTS = {
    "crc": ("furnace_crc_output_stage.sv", "in_crc32c ^ 32'hffffffff",
            "in_crc32c ^ 32'hfffffffe", "CHECK:CRC_VALUE", "core", "oracle"),
    "rss": ("furnace_rss_toeplitz.sv", "eligible ? accumulator : 32'b0",
            "eligible ? (accumulator ^ 32'd1) : 32'b0", "CHECK:RSS_VALUE", "core", "oracle"),
    "classifier": ("furnace_classifier64.sv", "!found && enable_q && equal_q",
                   "enable_q && equal_q", "CHECK:CLASSIFIER_PRIORITY", "core", "classifier"),
    "drr_debit": ("furnace_drr_scheduler.sv", "deficit[evt_queue]<=deficit[evt_queue]-evt_bytes;",
                  "deficit[evt_queue]<=deficit[evt_queue];", "CHECK:DRR_VISIT_OR_DEBIT", "credit", None),
    "token_refund": ("furnace_token_bucket8.sv", "wire refund_here = refund_fire",
                     "wire refund_here = 1'b0 && refund_fire", "CHECK:TOKEN_ACCOUNTING", "credit", None),
    "sg_assembly": ("furnace_sg_dma.sv", "assembly[lane*8 +:8]<=ram_q;",
                    "assembly[lane*8 +:8]<=ram_q ^ 8'd1;", "CHECK:SG_ASSEMBLY_BYTE", "core", "oracle"),
    "non_power_two_wrap": (
        "furnace_descriptor_rings.sv",
        "if (physical_index[evt_queue]==entries[evt_queue]-1'b1)\n"
        "                    physical_index[evt_queue]<=0;\n"
        "                else physical_index[evt_queue]<=physical_index[evt_queue]+1'b1;",
        "physical_index[evt_queue]<=(physical_index[evt_queue]+1'b1) & (entries[evt_queue]-1'b1);",
        "CHECK:RING_ADDRESS", "core", "matrix"),
    "completion_on_abort": ("furnace_pcie_chunk.sv", "assign cpl_ready = 1'b1;",
                            "assign cpl_ready = !abort;", "CHECK:ABORT_COMPLETION_DRAIN", "shell", None),
}

ROLLOVER = ("furnace_descriptor_rings.sv", "producer[q_cfg_id]<=0; consumer[q_cfg_id]<=0;",
            "producer[q_cfg_id]<=32'hfffffffc; consumer[q_cfg_id]<=32'hfffffffc;")
TOP = {"core": "tb_furnace_x3", "credit": "tb_furnace_credit", "shell": "tb_softshell"}


def sim_snapshot(scratch, label, kind, edit=None):
    root = scratch / label
    root.mkdir()
    manifest = read_json(ROOT / "rtl/longspeak_sources.json")
    require(manifest["schema"] == "vulcan-longspeak-sources/v1", "Invalid role source manifest")
    rtl = [file for file in manifest["sources"] if file.endswith(".sv")]
    require(len(rtl) == len(set(rtl)) and all(Path(name).parent == Path("rtl") for name in rtl),
            "Invalid source path in ordered role manifest")
    if kind == "credit":
        paths = ["rtl/furnace_drr_scheduler.sv", "rtl/furnace_token_bucket8.sv"]
    else:
        paths = (SHELL if kind == "shell" else []) + rtl
    paths += ["tests/tb_softshell.sv" if kind == "shell" else "tests/tb_furnace_x3.sv"]
    changed = {}
    for path in paths:
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        source = (ROOT / path).read_bytes()
        if edit is not None and path == f"rtl/{edit[0]}":
            before, after = edit[1].encode(), edit[2].encode()
            require(source.count(before) == 1, f"Disposable edit does not match exactly once in {path}")
            staged = source.replace(before, after)
            changed = {"path": path, "before_sha256": sha256(source), "after_sha256": sha256(staged),
                       "replaced": edit[1], "replacement": edit[2]}
        else:
            staged = source
        target.write_bytes(staged)
    require(edit is None or changed, f"Disposable edit missing from {kind} dependency closure")
    return root, paths, changed


def sim_args(kind, mode, fixture, seed):
    if kind == "credit":
        return []
    args = [f"+fixture={fixture}"]
    if kind == "core":
        args += [f"+mode={mode}", f"+seed={seed}"]
    return args


def native_sim(scratch, budget, label, kind, fixture, mode=None, seed=17, config=(64, 9216, 16),
               jobs=2, edit=None, expected_failure=None):
    root, paths, changed = sim_snapshot(scratch, label, kind, edit)
    args = sim_args(kind, mode, fixture, seed)
    command = [sys.executable, "-m", "vulcan_agent.vulcan_kit.simulation", "--project", str(root),
               "--top", TOP[kind], "--target", TARGET, "--vendor-lib", "altera_mf.v",
               "--timeout-s", str(budget.remaining()), "--jobs", str(jobs)]
    if kind == "core":
        for key, value in zip(("TB_WIDTH", "TB_MAX_BYTES", "TB_MAX_SG"), config, strict=True):
            command += ["--define", f"{key}={value}"]
    for path in paths:
        command += ["--input", path]
    for arg in args:
        command += ["--plusarg", arg]
    invocation = observed_command(command, budget)
    if not invocation.stdout:
        succeeded(invocation)
        raise ValueError(f"{label}: no Runtime simulation receipt")
    native = json.loads(invocation.stdout)
    phases = native["phases"]
    require(native["inputs_current"] is True, f"{label}: native simulation inputs changed")
    build = phases["build"]
    if build["result"]["status"] != "passed" or not build["result"]["process_scope_settled"]:
        diagnostics = Path(build["stderr"]).read_text()
        errors = "\n".join(line for line in diagnostics.splitlines() if line.startswith("%Error") or "fatal error:" in line)
        raise RuntimeError(f"{label}: build did not finish normally:\n{errors[:3500]}\n{diagnostics[-3500:]}")
    run = phases["run"]
    stdout, stderr = (Path(run[stream]).read_text() for stream in ("stdout", "stderr"))
    require(run["result"]["process_scope_settled"] is True, f"{label}: simulator process did not settle")
    if expected_failure:
        require(invocation.returncode == 1 and run["result"]["status"] == "failed" and
                expected_failure in (stdout + stderr) and "PASS " not in stdout,
                f"{label}: expected functional failure {expected_failure}; observed:\n{stdout}\n{stderr}")
    else:
        require(invocation.returncode == 0 and native["status"] == "passed" and "PASS " in stdout,
                f"{label}: native simulator did not pass:\n{stdout}\n{stderr}")
    return (Path(native["workspace"]) / "obj/sim",
            {"label": label, "target": TARGET, "tool": native["tool"],
             "input_sha256": native["input_sha256"], "native_argv": build["argv"],
             "mutation_or_initialization": changed or None, "build_duration_s": build["result"].get("duration_s"),
             "runs": [{"argv": run["argv"], "stdout": stdout, "stderr": stderr,
                       "fixture_sha256": sha256(fixture.read_bytes()) if fixture else None,
                       "duration_s": run["result"].get("duration_s"),
                       "intended_functional_failure": expected_failure}]})


def reuse_sim(binary, budget, kind, fixture, mode, seed):
    command = [str(binary), *sim_args(kind, mode, fixture, seed)]
    start = time.monotonic()
    result = observed_command(command, budget, cwd=binary.parent)
    stdout = succeeded(result)
    require("PASS " in stdout, f"Reused native simulator did not exercise {mode}")
    return {"argv": command, "stdout": stdout, "stderr": result.stderr,
            "duration_s": time.monotonic() - start, "fixture_sha256": sha256(fixture.read_bytes())}


def compare_observed_oracle(stdout, rows):
    seen = re.findall(r"^OBSERVED_ORACLE ([0-9a-f]{62}) payload=([0-9a-f]*) reads=(\d+)$",
                      stdout, flags=re.M)
    require(len(seen) == len(CASES), "Verifier did not retain all observed oracle outputs")
    for (name, case), (row, payload, requests) in zip(CASES.items(), seen, strict=True):
        returned = case["count"] == case["declared_count"]
        segments = 2 if case["split"] else 1
        require(bytes.fromhex(row) == rows[name] and
                bytes.fromhex(payload) == (packet(case) if returned else b"") and
                int(requests) == 1 + segments * (2 if returned else 1),
                f"Native oracle row, payload or read set disagrees for {name}")


def resources(work_items):
    cpus = len(os.sched_getaffinity(0))
    workers = min(work_items, 8, max(1, cpus // 2))
    return workers, min(4, max(1, cpus // workers))


def run_ordered(work, threads, operation):
    with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
        return list(pool.map(operation, work))


def behavior(rows, scratch, budget):
    oracle = write_fixture(scratch / "oracle.txt", oracle_lines(rows))
    matrix = {(size, sg, seed): write_fixture(scratch / f"matrix-{size}-{seed}.txt",
                                             matrix_lines(size, sg, seed))
              for size, sg in sorted({(size, sg) for _, size, sg in MATRIX}) for seed in SEEDS}
    rollover = write_fixture(scratch / "rollover.txt", rollover_lines())
    work = MATRIX + ["credit", "rollover64", "rollover512"]
    workers, jobs = resources(len(work))

    def run(config):
        if config == "credit":
            return native_sim(scratch, budget, "credit", "credit", None, jobs=jobs)[1]
        if isinstance(config, str):
            return native_sim(scratch, budget, config, "core", rollover, "rollover",
                              config=(int(config.removeprefix("rollover")), 9216, 16),
                              jobs=jobs, edit=ROLLOVER)[1]
        width, size, sg = config
        label = f"w{width}-{size}-{sg}"
        binary, report = native_sim(scratch, budget, label, "core", matrix[size, sg, SEEDS[0]],
                                    "matrix", SEEDS[0], config=config, jobs=jobs)
        more = [(matrix[size, sg, seed], "matrix", seed) for seed in SEEDS[1:]]
        if size == 9216:
            more.append((oracle, "oracle", SEEDS[0]))
        repeated = run_ordered(more, min(len(more), jobs),
                               lambda spec: reuse_sim(binary, budget, "core", *spec))
        if size == 9216:
            compare_observed_oracle(repeated[-1]["stdout"], rows)
        report["runs"].extend(repeated)
        return report

    return {"matrix": MATRIX, "seeds": SEEDS, "simulations": run_ordered(work, workers, run)}


def negative_control(rows, scratch, budget):
    oracle = write_fixture(scratch / "oracle.txt", oracle_lines(rows))
    matrix = write_fixture(scratch / "matrix.txt", matrix_lines(65, 3, 17))
    shell = shell_fixture(scratch / "shell.txt", rows)
    cfg = (64, 65, 3)
    # Keep every selected control sensitive to a named assertion, not a simulator exception.
    cases = {"oracle": (oracle, "oracle"), "classifier": (matrix, "matrix"), "matrix": (matrix, "matrix")}
    workers, jobs = resources(len(MUTANTS))

    def baseline(kind):
        if kind == "core":
            exe, report = native_sim(scratch, budget, "baseline-core", "core", oracle, "oracle",
                                     config=cfg, jobs=jobs)
            compare_observed_oracle(report["runs"][0]["stdout"], rows)
            report["runs"].append(reuse_sim(exe, budget, "core", matrix, "matrix", 17))
            return report
        return native_sim(scratch, budget, f"baseline-{kind}", kind, shell if kind == "shell" else None,
                          jobs=jobs)[1]

    baselines = run_ordered(("core", "credit", "shell"), min(3, workers), baseline)

    def mutate(name):
        path, before, after, failure, kind, case = MUTANTS[name]
        fixture, mode = cases[case] if case else (shell if kind == "shell" else None, None)
        return native_sim(scratch, budget, name, kind, fixture, mode, config=cfg, jobs=jobs,
                          edit=(path, before, after), expected_failure=failure)[1]

    return {"baselines": baselines, "functional_kills": run_ordered(MUTANTS, workers, mutate)}


def run_suite(suite, rows, publication, scratch, budget):
    if suite == "board_binding":
        return board_binding(rows, publication)
    if suite == "matched_cpu":
        return matched_cpu(rows, scratch, budget)
    if suite == "behavior":
        return behavior(rows, scratch, budget)
    if suite == "softshell_integration":
        fixture = shell_fixture(scratch / "shell.txt", rows)
        simulation = native_sim(scratch, budget, "shell", "shell", fixture, jobs=resources(1)[1])[1]
        stdout = simulation["runs"][0]["stdout"]
        counts = re.findall(r"^MATCHED_FPGA_SIM cookie=([0-9a-f]{8}) descriptors=(\d+) "
                            r"credited_bytes=(\d+) command_cycles=(\d+)$", stdout, flags=re.M)
        expected = [(case["cookie"], 64, 64 * fields(rows[name])["cpl_bytes"]) for name, case in CASES.items()]
        observed = [(int(cookie, 16), int(size), int(credited)) for cookie, size, credited, _ in counts]
        require(observed == expected and all(int(cycles) > 0 for *_, cycles in counts),
                "Missing matched 64-descriptor FPGA simulation observations")
        return {"simulation": simulation, "matched_batch": [
            {"id": name, "descriptors": n, "credited_bytes": credited, "simulated_role_cycles": int(raw[-1])}
            for name, (_, n, credited), raw in zip(CASES, observed, counts, strict=True)
        ], "matched_batch_scope": "Simulated role command cycles, including result ACK and excluding staging; "
                                  "not on-board throughput or simulator wall-clock speed"}
    if suite == "negative_control":
        return negative_control(rows, scratch, budget)
    raise ValueError(f"Unknown suite: {suite}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--suite", choices=tuple(CAPS), required=True)
    parser.add_argument("--golden", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    options = parser.parse_args(argv)
    try:
        budget = Budget(options.suite)
        rows, publication = load_publication(options.golden)
        with tempfile.TemporaryDirectory(prefix="furnace-x3-", dir="/tmp") as directory:
            result = run_suite(options.suite, rows, publication, Path(directory), budget)
        report = {"schema": "furnace-x3-native-verification/v1", "suite": options.suite,
                  "publication": publication, "case_ids": list(CASES), "result": result,
                  "physical_execution": False, "engineering_acceptance": False}
        options.report.parent.mkdir(parents=True, exist_ok=True)
        with options.report.open("x", encoding="utf-8") as file:
            json.dump(report, file, indent=2)
            file.write("\n")
        print(f"{options.suite}: verified and wrote {options.report}")
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"{options.suite}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

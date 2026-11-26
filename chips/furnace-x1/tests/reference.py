"""Independent serial CRC, payload stimulus and local simulation utilities."""

import base64
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp


ROOT = Path(__file__).resolve().parents[1]
SOURCES = "rtl/longspeak_sources.json"
TARGET = "bedrock-longspeak-arria10"


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def crc(data, width, polynomial):
    mask = (1 << width) - 1
    state = mask
    for byte in data:
        for bit in range(8):
            feedback = (state ^ (byte >> bit)) & 1
            state >>= 1
            if feedback:
                state ^= polynomial
    return state ^ mask


def checksums(data):
    return crc(data, 32, 0x82F63B78), crc(data, 64, 0x9A6C9329AC4BC9B5)


def result(data, enable, expected32, expected64):
    crc32, crc64 = checksums(data)
    return crc32, crc64, enable & (int(crc32 != expected32) | (int(crc64 != expected64) << 1)), 0


def prefix(n):
    return (1 << n) - 1


def generated(length, salt):
    return bytes(((i * 197 + salt * 61) ^ (i >> 2) ^ (i >> 9) ^ (i * salt >> 3)) & 255
                 for i in range(length))


def packet_beats(data, lanes, *, empty_terminator=False, salt=19):
    parts = [data[i:i + lanes] for i in range(0, len(data), lanes)]
    if not parts or (empty_terminator and len(parts[-1]) == lanes):
        parts.append(b"")
    return [(part + generated(lanes, salt + i)[len(part):], prefix(len(part)), i == len(parts) - 1)
            for i, part in enumerate(parts)]


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def hashes(paths):
    return {str(path): sha(ROOT / path) for path in paths}


def rtl_sources(*, constraints=False):
    manifest = json.loads((ROOT / SOURCES).read_bytes())
    paths = manifest["sources"]
    require(manifest["schema"] == "vulcan-longspeak-sources/v1" and isinstance(paths, list)
            and len(paths) == len(set(paths))
            and {"rtl/vulcan_role.sv", "rtl/vulcan_role.sdc"} <= set(paths)
            and all(Path(name).parts == ("rtl", Path(name).name)
                    and Path(name).suffix in {".sv", ".v", ".sdc"}
                    for name in paths), "Invalid LongsPeak source manifest")
    suffixes = {".sv", ".v", ".sdc"} if constraints else {".sv", ".v"}
    selected = [name for name in paths if Path(name).suffix in suffixes]
    require(all((ROOT / name).is_file() and (ROOT / name).resolve() == ROOT / name for name in selected)
            and set(selected) == {str(path.relative_to(ROOT)) for path in (ROOT / "rtl").iterdir()
                                  if path.suffix in suffixes}, "Incomplete LongsPeak source closure")
    return selected


def write_report(path, report):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")


def attempt_logs(report):
    base = Path(report).with_suffix(".logs")
    base.mkdir(parents=True, exist_ok=True)
    return Path(mkdtemp(prefix="attempt-", dir=base))


def archived_logs(directory):
    logs = {}
    for path in sorted(Path(directory).glob("*.log")):
        raw = path.read_bytes()
        logs[path.name] = {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw), "encoding": "gzip+base64",
                           "data": base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii")}
    return logs


def simulate(top, sources, generated_inputs, logdir, *, defines=(), libs=(), timeout=600,
             substitutions=None, activity_destination=None):
    """Run the registered CLI in disposable scratch; retain transcripts, not object files."""
    logdir = Path(logdir).resolve()
    logdir.mkdir(parents=True, exist_ok=False)
    substitutions = substitutions or {}
    with TemporaryDirectory(prefix="furnace-sim-", dir="/tmp") as directory:
        root = Path(directory)
        snapshot = hashes(sources)
        require(not (set(sources) & generated_inputs.keys()) and substitutions.keys() <= set(sources),
                "Simulation input collision")
        for name in sources:
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, dest)
            require(sha(dest) == snapshot[name], f"Source changed while staging: {name}")
            if name in substitutions:
                text = dest.read_text()
                old, new = substitutions[name]
                require(text.count(old) == 1, f"Mutation site must be unique: {name}")
                dest.write_text(text.replace(old, new))
        for name, contents in generated_inputs.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents, encoding="ascii")
            shutil.copyfile(path, logdir / path.name)

        inputs = [p for p in sources if not p.endswith(".sdc")] + list(generated_inputs)
        argv = [sys.executable, "-m", "vulcan_agent.vulcan_kit.simulation", "--project", str(root),
                "--top", top, "--target", TARGET, "--timeout-s", str(timeout),
                *(flag for name in defines for flag in ("--define", name)),
                *(flag for name in libs for flag in ("--vendor-lib", name)),
                *(flag for name in inputs for flag in ("--input", name))]
        proc = subprocess.run(argv, cwd=root, capture_output=True, timeout=timeout + 35)
        (logdir / "runner.stdout.log").write_bytes(proc.stdout)
        (logdir / "runner.stderr.log").write_bytes(proc.stderr)
        require(proc.returncode in (0, 1) and proc.stdout.strip(),
                f"Simulation runner exited {proc.returncode}: {logdir}")
        report = json.loads(proc.stdout)
        report["runner_argv"] = argv
        report["runner_exit"] = proc.returncode
        report["original_sha256"] = snapshot
        report["log_directory"] = str(logdir)
        report["verilator_version"] = subprocess.check_output(
            [report["tool"]["path"], "--version"], text=True).strip()
        for phase, info in report["phases"].items():
            for channel in ("stdout", "stderr"):
                dest = logdir / f"{phase}.{channel}.log"
                shutil.copyfile(info[channel], dest)
                info[channel] = str(dest)
        report["raw_logs"] = archived_logs(logdir)
        write_report(logdir / "simulation.json", report)
        require(report["inputs_current"] and snapshot == hashes(sources),
                f"Simulation inputs changed: {logdir}")
        if proc.returncode == 0 and activity_destination is not None:
            activity = Path(report["workspace"]) / "workload.vcd"
            require(0 < activity.stat().st_size <= 64 * 1024**2, "Activity capture is empty or over budget")
            with Path(activity_destination).open("xb") as stream, activity.open("rb") as raw:
                shutil.copyfileobj(raw, stream)
        return report


def phase_text(report, phase):
    info = report["phases"].get(phase)
    if info is None:
        return ""
    return "\n".join(Path(info[k]).read_text(errors="replace") for k in ("stdout", "stderr"))

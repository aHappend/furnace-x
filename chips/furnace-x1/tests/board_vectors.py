"""Generate immutable SoftReg inputs and independent byte-exact CRC observations."""

import argparse
import json
from pathlib import Path
import struct
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from reference import generated, packet_beats, require, result, sha, write_report


MAGIC = "0x4655524e41435831"
PROTOCOL = "softreg-readback/v1"
REFERENCE = "platform-inputs/netsys17/host-board-reference.json"
VECTOR_IDS = ("empty", "ascii9", "multi129")


def expected_bytes(inputs):
    observed_shape = bytearray()
    logical = bytearray()
    beats = inputs["beats"]
    require(beats, "Expected at least one diagnostic beat")
    for i, row in enumerate(beats):
        data, mask, last = bytes.fromhex(row["data_hex"]), int(row["keep_hex"], 16), row["last"]
        require(len(data) == 64 and 0 <= mask < 2**64 and type(last) is bool
                and last == (i == len(beats) - 1) and (mask & (mask + 1)) == 0
                and (last or mask == 2**64 - 1), f"Invalid diagnostic beat {i}")
        observed_shape += data + struct.pack("<QB", mask, last)
        logical += data[:mask.bit_count()]
    c32, c64, mismatch, protocol_error = result(
        logical, inputs["check_enable"], int(inputs["expected_crc32c_hex"], 16),
        int(inputs["expected_crc64_nvme_hex"], 16))
    return bytes(observed_shape) + struct.pack("<IQB", c32, c64, mismatch | protocol_error << 2)


def fixtures():
    cases = (
        (b"", 3, 0, 0),
        (b"123456789", 3, 0xE3069283, 0xAE8B14860A799888),
        (generated(129, 83), 3, None, None),
    )
    for i, (name, (data, enable, e32, e64)) in enumerate(zip(VECTOR_IDS, cases, strict=True)):
        if e32 is None:
            c32, c64, _, _ = result(data, 0, 0, 0)
            e32, e64 = c32 ^ 1, c64
        inputs = {
            "beats": [{"data_hex": raw.hex(), "keep_hex": f"{keep:016x}", "last": last}
                      for raw, keep, last in packet_beats(data, 64, salt=19 + i)],
            "check_enable": enable, "expected_crc32c_hex": f"{e32:08x}",
            "expected_crc64_nvme_hex": f"{e64:016x}",
        }
        expected = expected_bytes(inputs)
        if name == "ascii9":
            require(expected[-13:] == bytes.fromhex("839206e38898790a86148bae00"), "ASCII CRC self-check failed")
        yield name, {"inputs": inputs}, expected


def bind(root, path):
    return {"path": path, "sha256": sha(root / path)}


def board_config(root):
    config = json.loads((root / REFERENCE).read_bytes())["board_hil_json_contract"]["required_top_level_fields"]
    native = config["native_collector"]
    native["configuration"] = bind(root, "tests/platform_config.json")
    native["api_sources"] = [bind(root, REFERENCE)]
    native["workload_sources"] = {"business_script": bind(root, "tests/business-test.ps1"),
                                  "companion": bind(root, "tests/Workload.cs")}
    vectors = [{"id": name, "input": bind(root, f"tests/board_vectors/{name}.json"),
                "expected": bind(root, f"tests/board_vectors/{name}.bin"),
                "oracle_source": bind(root, "tests/board_vectors.py"), "comparison": {"format": "bytes"}}
               for name in VECTOR_IDS]
    return {"expected_magic_hex": MAGIC, "runs": 3, "native_collector": native,
            "experiment_plan": {"protocol": "reviewed-native-v1", "workload_protocol": PROTOCOL,
                                "vectors": vectors}}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", required=True, type=Path)
    root = parser.parse_args().root.resolve(strict=True)
    paths = [root / f"tests/board_vectors/{name}.{suffix}" for name in VECTOR_IDS for suffix in ("json", "bin")]
    paths.append(root / "fpga/board_hil.json")
    require(all(not path.exists() and not path.is_symlink() for path in paths), "Refusing to overwrite bound assets")
    for name, envelope, expected in list(fixtures()):
        path = root / "tests" / "board_vectors" / name
        write_report(path.with_suffix(".json"), envelope)
        with path.with_suffix(".bin").open("xb") as stream:
            stream.write(expected)
    write_report(root / "fpga/board_hil.json", board_config(root))


if __name__ == "__main__":
    main()

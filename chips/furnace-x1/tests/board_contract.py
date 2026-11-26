"""Offline NETSYS17 binding, independent fixture and protocol replay check."""

import argparse
import copy
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from board_vectors import MAGIC, PROTOCOL, REFERENCE, VECTOR_IDS, board_config, expected_bytes, fixtures
from reference import ROOT, hashes, require, sha, write_report
from vulcan_agent import board_campaign, board_collector


BOARD = "fpga/board_hil.json"
PLATFORM = "tests/platform_config.json"


def json_at(path):
    return json.loads((ROOT / path).read_bytes())


def replay_prior(platform, reference):
    prior_paths = (platform["prior_campaign"], platform["prior_campaign_result"], platform["prior_image"])
    request_path, result_path, image_path = prior_paths
    require(hashes(prior_paths) == {
        request_path: platform["prior_campaign_sha256"], result_path: platform["prior_campaign_result_sha256"],
        image_path: reference["prior_image_sha256"],
    }, "Prior qualification input hashes differ")
    request, archive = json_at(request_path), json_at(result_path)
    campaign = archive["campaign"]
    physical = campaign["physical_result"]
    require(request["image_sha256"] == reference["prior_image_sha256"]
            and campaign["request_sha256"] == sha(ROOT / request_path)
            and archive["status"] == "retired" and archive["worker_identity_retired"] is True
            and archive["worker_lease_retired"] is True and campaign["all_device_scopes_retired"] is True
            and campaign["original_app1_restored"] is True and campaign["original_app1_preserved"] is True
            and physical["run_identity"] == request["operation"] and physical["comparisons"] == request["minimum_comparisons"]
            and physical["mismatches"] == 0 and physical["passed"] is True and physical["hardware_access"] is True
            and physical["observed_magic"].lower() == request["expected_magic"].lower()
            and request["original_app1_magic"].lower() == MAGIC, "Invalid historical qualification fixture")
    product = [row for row in physical["observations"]
               if row["Operation"] in {"product", "repeat_nonconsuming_product"}]
    require(len(product) == 2 * physical["products"], "Incomplete historical repeat fixture")
    for one, two in zip(product[::2], product[1::2], strict=True):
        x = int(one["OperandsHex"], 16)
        expected = (x & 65535) * (x >> 16)
        require(one["Operation"] == "product" and two["Operation"] == "repeat_nonconsuming_product"
                and one["OperandsHex"] == two["OperandsHex"]
                and int(one["ValueHex"], 16) == int(two["ValueHex"], 16) == expected,
                "Historical multiplier qualification replay differs")
    return {"scope": "historical fixture only", "independent_product_comparisons": len(product),
            "fixture_sha256": hashes(prior_paths)}


def replay_current(board, originals):
    vectors = board_campaign.workload_vectors(ROOT, board, PROTOCOL)
    payload = board_campaign.workload_payload(board, PROTOCOL, vectors)
    require(payload == {"schema": 1, "workload_protocol": PROTOCOL,
                        "runs": [{"vectors": vectors} for _ in range(board["runs"])]}
            and all("expected" not in row for row in vectors), "Incorrect managed vector envelope")
    with TemporaryDirectory(prefix="furnace-board-contract-", dir="/tmp") as directory:
        scratch = Path(directory)
        write_report(scratch / "vectors.json", payload)
        staged = {"expected_magic": MAGIC, "vector_file": "vectors.json",
                  "vector_sha256": sha(scratch / "vectors.json"),
                  "test_sha256": sha(ROOT / "tests/business-test.ps1"),
                  "test_companion": {"name": "Workload.cs", "sha256": sha(ROOT / "tests/Workload.cs")}}
        write_report(scratch / "request.json", staged)
        binding = board_collector._verify_staged_campaign_against_board_hil(ROOT, scratch, staged)

    # Replay the projector with explicitly simulated observations; never label these as hardware.
    replay_rows = [
        {"id": row["id"], "cycles": 1, "transactions": [{"operation": "offline-fixture"}],
         "output_hex": expected_bytes(row["inputs"]).hex()}
        for row in vectors
    ]
    fixture = {"runs": [{"vectors": replay_rows} for _ in range(board["runs"])]}
    campaign = {"workload_protocol": PROTOCOL, "managed_owner": True, "campaign_budget": {}}

    def compare(observations):
        return all(raw == originals[name] for run in observations for name, _, raw, _ in run)

    projected = board_campaign.workload_observations(board, campaign, fixture, project_root=ROOT)
    require(compare(projected), "Offline projection differs from bound independent raw bytes")
    corrupted = copy.deepcopy(fixture)
    corrupted["runs"][0]["vectors"][0]["output_hex"] = "00" + replay_rows[0]["output_hex"][2:]
    require(not compare(board_campaign.workload_observations(board, campaign, corrupted, project_root=ROOT)),
            "An altered first payload byte escaped the offline comparison")
    return {"binding": binding, "projected_vectors": len(projected) * len(vectors),
            "corrupted_observation_rejected": True}


def verify_contract():
    board, platform, reference = json_at(BOARD), json_at(PLATFORM), json_at(REFERENCE)
    require(reference["schema"] == "netsys17-softreg-board-hil-reference/v2" and
            platform == reference["platform_config_template"], "Platform template mismatch")
    require(board == board_config(ROOT) and not ({"chip_id", "lock_file"} & board.keys()),
            "Managed board configuration, source pins or oracle bindings differ")
    require((ROOT / "tests/collector.py").read_text() == reference["collector_entrypoint"]["exact_python_source"],
            "Collector is not the documented Runtime entry point")
    native = board["native_collector"]
    require(native["managed_board_owner"] is True and native["timeout_s"] == 4800 and
            re.fullmatch(r"0x[0-9a-f]{16}", board["expected_magic_hex"]) and board["runs"] >= 3,
            "Managed ownership, call budget or repeat requirement is missing")
    listed = board["experiment_plan"]["vectors"]
    require(tuple(row["id"] for row in listed) == VECTOR_IDS
            and len({row["input"]["sha256"] for row in listed}) == len(VECTOR_IDS), "Non-distinct board inputs")
    out = {}
    for row, (name, envelope, expected) in zip(listed, fixtures(), strict=True):
        path = board_campaign.bound_file(ROOT, row["input"])
        oracle = board_campaign.bound_file(ROOT, row["expected"])
        require(name == row["id"] and json.loads(path.read_bytes()) == envelope
                and oracle.read_bytes() == expected and row["comparison"] == {"format": "bytes"},
                f"Independent board fixture differs: {name}")
        out[name] = expected
    return {"schema": "furnace-offline-board-contract/v1", "status": "passed", "physical_execution": False,
            "scope": "Local byte fixtures and stage/projector replay; no live Windows or hardware proof",
            "source_sha256": hashes([BOARD, PLATFORM, REFERENCE, "tests/reference.py", "tests/board_vectors.py",
                                    "tests/board_contract.py", "tests/collector.py", "tests/business-test.ps1",
                                    "tests/Workload.cs"]),
            "vector_bytes": {k: len(v) for k, v in out.items()}, "current_fixture_replay": replay_current(board, out),
            "prior_fixture_replay": replay_prior(platform, reference)}


def main():
    argparse.ArgumentParser(description=__doc__, allow_abbrev=False).parse_args()
    report = verify_contract()
    out = ROOT / "evidence/furnace-board-contract.json"
    write_report(out, report)
    print(f"Offline NETSYS17 binding and fixture replay passed: {out}")


if __name__ == "__main__":
    main()

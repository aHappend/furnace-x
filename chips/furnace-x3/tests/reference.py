"""Independent byte-oriented reference for the admitted Furnace packet cases."""

import hashlib
import struct
from pathlib import Path


CASES = {
    "one_byte": dict(kind=0, count=1, declared_count=1, seed=165, step=73,
                     split=0, queue=0, cookie=257),
    "nine_split": dict(kind=0, count=9, declared_count=9, seed=49, step=1,
                      split=4, queue=3, cookie=514),
    "udp_cross_beat": dict(kind=1, count=65, declared_count=65, seed=19,
                           step=73, split=3, queue=7, cookie=771),
    "sg_sum_mismatch": dict(kind=1, count=65, declared_count=64, seed=19,
                            step=73, split=3, queue=2, cookie=1028),
}
UDP_PREFIX = bytes.fromhex(
    "00112233445566778899aabb0800450000330001000040118e82"
    "c0000201c633640204d210e1001f0000"
)
RSS_KEY = bytes.fromhex(
    "6d5a56da255b0ec24167253d43a38fb0d0ca2bcbae7b30b477cb2da38030f20c6a42b73bbeac01fa00"
)
VLAN_TCP6 = bytes.fromhex(
    "00112233445566778899aabb8100012386dd"
    "6000000000140640"
    "20010db8000000000000000000000001"
    "20010db8000000000000000000000002"
    "04d201bb00000000000000005002040000000000"
)
FIELDS = ("crc32c", "crc64_nvme", "meta_bytes", "rss_hash", "meta_flags",
          "cpl_queue", "cpl_status", "cpl_bytes", "cpl_cookie")
ROW = struct.Struct("<IQIIBBBII")
ORDER_FILE = "furnace_x3_oracle_order_v2.bin"
# Identities from the active run-0002 publication receipt, not reference answers.
GOLDEN_SHA256 = "82215709003732f7546b06c9345fe35da7d07aa4c93bb5ecc3435ff120e2582c"
ORDER_SHA256 = "a1fce4363854ff888cff4b8e7875d600c2682390412a8cf79b37d0b11148b0fa"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def packet(case):
    data = bytes((case["seed"] + i * case["step"]) & 255 for i in range(case["count"]))
    if case["kind"] == 0:
        return data
    if case["kind"] != 1 or len(data) != 65:
        raise ValueError(f"Unknown packet shape: {case}")
    return UDP_PREFIX + data[len(UDP_PREFIX):]


def checksum(data, polynomial, width):
    mask = (1 << width) - 1
    remainder = mask
    for octet in data:
        remainder ^= octet
        for _ in range(8):
            low = remainder & 1
            remainder >>= 1
            if low:
                remainder ^= polynomial
    return remainder ^ mask


def toeplitz(data, key=RSS_KEY):
    if len(key) * 8 < len(data) * 8 + 31:
        raise ValueError("Toeplitz key cannot cover all tuple windows")
    windows = int.from_bytes(key, "big")
    offset = len(key) * 8 - 32
    result = 0
    for byte in data:
        for bit in range(7, -1, -1):
            if byte & (1 << bit):
                result ^= (windows >> offset) & 0xFFFFFFFF
            offset -= 1
    return result


def network(data, key=RSS_KEY):
    """Model runt, unsupported Ethernet, IPv4/UDP and tagged IPv6/TCP fixtures."""
    if len(data) < 14:
        return 1, 0, 1 << 441
    ethertype = int.from_bytes(data[12:14], "big")
    header = (int.from_bytes(data[:6], "big") << 393 |
              int.from_bytes(data[6:12], "big") << 345)
    if ethertype == 0x88B5:
        return 2, 0, header | 1 << 442 | ethertype << 329
    if data[:len(UDP_PREFIX)] == UDP_PREFIX and len(data) >= 65:
        source, destination = data[26:30], data[30:34]
        sport, dport = data[34:36], data[36:38]
        version, protocol = 4, 17
    elif data == VLAN_TCP6:
        source, destination = data[26:42], data[42:58]
        sport, dport = data[58:60], data[60:62]
        version, protocol = 6, 6
        ethertype = int.from_bytes(data[16:18], "big")
        header |= 1 << 303 | (int.from_bytes(data[14:16], "big") & 0xFFF) << 305
    else:
        raise ValueError("Network fixture outside independent model domain")
    header |= (int.from_bytes(source, "big") |
               int.from_bytes(destination, "big") << 128 |
               int.from_bytes(sport, "big") << 256 |
               int.from_bytes(dport, "big") << 272 |
               protocol << 288 | version << 296 | 3 << 300 | ethertype << 329)
    return 4, toeplitz(source + destination + sport + dport + bytes([protocol]), key), header


def successful(data, queue, cookie, key=RSS_KEY):
    flags, rss, header = network(data, key)
    row = ROW.pack(checksum(data, 0x82F63B78, 32),
                   checksum(data, 0x9A6C9329AC4BC9B5, 64),
                   len(data), rss, flags, queue, 0, len(data), cookie)
    return row, header


def completion_error(queue, status, cookie):
    return ROW.pack(0, 0, 0, 0, 0, queue, status, 0, cookie)


def fields(raw):
    row = dict(zip(FIELDS, ROW.unpack(raw), strict=True))
    if row["meta_flags"] > 15 or row["cpl_queue"] > 7 or row["cpl_status"] > 4:
        raise ValueError(f"Noncanonical bit pattern in oracle row: {row}")
    return row


def load_publication(path):
    path = Path(path)
    golden, order = path.read_bytes(), path.with_name(ORDER_FILE).read_bytes()
    if len(golden) != len(CASES) * ROW.size or len(order) != 1:
        raise ValueError("Frozen Furnace publication has invalid tensor geometry")
    if (sha256(golden), sha256(order)) != (GOLDEN_SHA256, ORDER_SHA256):
        raise ValueError("Frozen Furnace tensor or case order differs from the publication receipt")
    ids = list(CASES)
    by_id = {}
    for row_index in range(len(ids)):
        case_id = ids[(row_index + order[0]) % len(ids)]
        raw = golden[row_index * ROW.size:(row_index + 1) * ROW.size]
        fields(raw)
        case = CASES[case_id]
        if case["count"] == case["declared_count"]:
            expected, _ = successful(packet(case), case["queue"], case["cookie"])
        else:
            expected = completion_error(case["queue"], 2, case["cookie"])
        if raw != expected:
            raise ValueError(f"Publication mismatch for {case_id}: {raw.hex()} != {expected.hex()}")
        by_id[case_id] = raw
    return by_id, {"golden_sha256": sha256(golden), "case_order_sha256": sha256(order),
                   "published_case_order": list(by_id)}

"""Compare fixed-raster PSS against short-block replay with bounded frequency offsets."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from lte_pss_reference import RATE, periodic_matches

SOURCE = (
    "https://raw.githubusercontent.com/JiaoXianjun/rtl-sdr-LTE/"
    "037a25f164f17b1a1d82e2eb02285550f50af9b9/"
    "scan-capture/frequency-2635-2655MHz/f2645.1_s1.92_g0_1s.bin"
)
REFERENCE_SHA256 = "69300f3505e708a164cfaba489078634e56c4e23e6397743fd0749b42460232e"
BLOCKS = 10
OFFSETS = range(-150_000, 150_001, 5_000)


def compare(iq, rate, digest, reference):
    block_len = rate // 20
    if len(iq) < BLOCKS * block_len or not np.isfinite(iq[:BLOCKS * block_len]).all():
        raise ValueError("A finite half-second recording is required")
    iq = iq[:BLOCKS * block_len]
    classical = [result for offset in (-100_000, 0, 100_000)
                 for result in periodic_matches(iq, rate, offset)]
    blocks = []
    for index in range(BLOCKS):
        segment = iq[index * block_len:(index + 1) * block_len]
        peaks = [result for offset in OFFSETS for result in periodic_matches(segment, rate, offset)]
        blocks.append(max(peaks, key=lambda result: result["median_coherence"]))
    candidates = [row for row in blocks if row["candidate"]]
    return {"reference": reference, "sha256": digest, "sample_rate_sps": rate,
            "fixed": max(classical, key=lambda result: result["median_coherence"]),
            "fixed_any_candidate": any(row["candidate"] for row in classical),
            "short_block_candidates": len(candidates),
            "short_block_results": blocks}


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("control", type=Path, help="Directory of a known non-LTE RF capture")
    args = parser.parse_args()
    digest = sha256(args.reference)
    if digest != REFERENCE_SHA256:
        raise ValueError("Public reference hash mismatch")
    data = np.fromfile(args.reference, dtype=np.uint8).reshape(-1, 2).astype(np.float32) - 127.5
    positive = compare(data[:, 0] + 1j * data[:, 1], RATE, digest, "PUBLIC_TDD_LTE")
    control_path = args.control / "iq.npy"
    control_digest = sha256(control_path)
    receipt = json.loads((args.control / "capture.json").read_text())
    if receipt["scope"] != "CONTROLLED_BLE_BEACON" or receipt["mode"] != "REAL":
        raise ValueError("Expected a recorded, controlled BLE trial")
    if receipt["iq_sha256"] != control_digest:
        raise ValueError("Control hash mismatch")
    rate = round(receipt["settings"]["sample_rate_sps"])
    control = compare(np.load(control_path, allow_pickle=False), rate, control_digest, "REAL_BLE_CONTROL")
    print(json.dumps({"analysis_mode": "REPLAY", "reference_url": SOURCE,
                      "positive": positive, "negative_control": control}, indent=2))


if __name__ == "__main__":
    main()

"""Look for periodic public LTE PSS in saved receive-only GNU Radio slices.

ETSI TS 136 211 v13.0.0, sections 6.11.1.1 and 6.11.1.2.
Only the public synchronization waveform is analyzed.
"""
import argparse
import hashlib
import json
from fractions import Fraction
from pathlib import Path

import numpy as np
from scipy.signal import fftconvolve, resample_poly

RATE = 1_920_000
PERIOD = RATE // 200
SIZE = RATE // 15_000
ROOTS = (25, 29, 34)
THRESHOLD = 0.21


def reference(root):
    index = np.r_[0:31, 32:63]
    bins = np.zeros(SIZE, dtype=np.complex64)
    bins[np.r_[-31:0, 1:32]] = np.exp(-1j * np.pi * root * index * (index + 1) / 63)
    symbol = np.fft.ifft(bins)
    return symbol / np.linalg.norm(symbol)


def periodic_matches(iq, rate, offset):
    if abs(offset) + 600_000 > rate / 2:
        raise ValueError("Reference must fit inside the captured spectrum")
    conversion = Fraction(RATE, rate)
    n = np.arange(len(iq))
    baseband = resample_poly(iq * np.exp(-2j * np.pi * offset / rate * n),
                             conversion.numerator, conversion.denominator)
    power = fftconvolve(abs(baseband)**2, np.ones(SIZE), mode="valid")
    periods = len(power) // PERIOD
    if periods < 5:
        raise ValueError("At least five full 5 ms correlation periods are required")
    results = []
    for root in ROOTS:
        matched = fftconvolve(baseband, reference(root)[::-1].conj(), mode="valid")
        score = abs(matched)**2 / np.maximum(power, 1e-20)
        windows = score[:periods * PERIOD].reshape(periods, PERIOD)
        median = np.median(windows, axis=0)
        phase = int(np.argmax(median))
        around = (phase + np.arange(-2, 3)) % PERIOD
        hits = int(np.count_nonzero(windows[:, around].max(axis=1) >= THRESHOLD))
        results.append({"offset_hz": offset, "root": root, "median_coherence": float(median[phase]),
                        "phase_samples": phase, "periods_tested": periods, "periods_above_threshold": hits,
                        "candidate": bool(median[phase] >= THRESHOLD and hits >= 0.8 * periods)})
    return results


def analyze(directory):
    receipt = json.loads((directory / "receipt.json").read_text())
    iq_path = directory / Path(receipt["iq_file"]).name
    with iq_path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    if digest != receipt["iq_sha256"]:
        raise ValueError("Capture hash mismatch")
    settings = receipt["settings_readback"]
    center = round(settings["frequency_hz"])
    rate = round(settings["sample_rate_sps"])
    iq = np.fromfile(iq_path, dtype="<c8")
    if len(iq) != receipt["complex_samples"] or not np.isfinite(iq).all():
        raise ValueError("Invalid sample count or non-finite I/Q")
    limit = min(int(rate * .4) - 600_000, 2_000_000)
    if limit < 0:
        results = []
        disposition = "INSUFFICIENT_CAPTURE_BAND"
    else:
        results = [r for f in range(((-limit + center + 99_999) // 100_000) * 100_000 - center, limit + 1, 100_000)
                   if abs(f) <= limit for r in periodic_matches(iq, rate, f)]
        disposition = "PSS_CANDIDATE" if any(r["candidate"] for r in results) else "UNKNOWN"
    return {"capture": directory.name, "sample_provenance": receipt["mode"], "analysis_mode": "REPLAY",
            "source_protocol_status": disposition, "center_hz": center, "sample_rate_sps": rate,
            "iq_sha256": digest, "phase_period_ms": 5, "coherence_threshold": THRESHOLD,
            "peak_candidates": sorted(results, key=lambda x: -x["median_coherence"])[:8]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", nargs="+", type=Path)
    opt = parser.parse_args()
    print(json.dumps([analyze(directory) for directory in opt.captures], indent=2))

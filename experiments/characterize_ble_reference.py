#!/usr/bin/env python3
"""Measure known laboratory BLE packets in archived B200mini I/Q (never opens SDR)."""
import argparse
import csv
import hashlib
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
from scipy.ndimage import gaussian_filter1d

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/ble-decoder'))
from ble_decoder import decode_file, doctor

RATE, SAMPLES_PER_SYMBOL = 4_000_000, 4
CHANNELS = {2_402_000_000: 37, 2_426_000_000: 38, 2_480_000_000: 39}
# LE 1M advertising preamble and unwhitened advertising access address, LSB first.
HEADER = np.unpackbits(np.frombuffer(bytes.fromhex('aad6be898e'), dtype=np.uint8), bitorder='little')
HEADER_SPAN = len(HEADER) * SAMPLES_PER_SYMBOL
ALIGNMENT_SAMPLES = 128
MINIMUM_R2 = .85
FFT_BINS = 4096
MINIMUM_SNR_DB = 22


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def estimate_center(iq, offset):
    """Fit the known GFSK header to raw phase increments near the file timestamp."""
    lo, hi = offset - ALIGNMENT_SAMPLES, offset + ALIGNMENT_SAMPLES + HEADER_SPAN
    if lo < 0 or hi > len(iq):
        return None
    samples = iq[lo:hi]
    phase = np.angle(samples[1:] * samples[:-1].conj()) * RATE / (2 * np.pi)
    # Trim two symbols at each boundary, where initial phase and payload are unknown.
    trim = 2 * SAMPLES_PER_SYMBOL
    length = HEADER_SPAN - 2*trim
    views = np.lib.stride_tricks.sliding_window_view(phase, length)[trim:trim+2*ALIGNMENT_SAMPLES]
    bits = 2 * HEADER.astype(float) - 1
    # For Gaussian BT=0.5 the sigma of the pulse in seconds is
    # sqrt(log(2))/(2*pi*B), where B is the 3 dB amplitude cutoff.
    sigma = np.sqrt(np.log(2)) * SAMPLES_PER_SYMBOL / np.pi
    template = gaussian_filter1d(np.repeat(bits, SAMPLES_PER_SYMBOL), sigma)[trim:-trim]
    template_mean = float(template.mean())
    zero_mean = template - template_mean
    gram = zero_mean @ zero_mean
    means = views.mean(axis=1)
    centered = views - means[:, None]
    scale = centered @ zero_mean / gram
    variation = np.sum(centered**2, axis=1)
    r2 = scale**2 * gram / np.maximum(variation, 1)
    # Plausible LE1M positive modulation scale, wide enough for a distorted RF path.
    r2[(scale < 160_000) | (scale > 340_000)] = 0
    peak = int(np.argmax(r2))
    if r2[peak] < MINIMUM_R2:
        return None
    coef = float(scale[peak])
    observed = views[peak]
    fit_offsets = []
    for sl in (slice(0, length//2), slice(length//2, length)):
        fit_offsets.append(float(np.linalg.lstsq(
            np.column_stack((np.ones(length//2), template[sl])), observed[sl], rcond=None
        )[0][0]))
    aligned = lo + peak
    return {'packet_start_sample': aligned, 'decoder_relative_time_us': offset / SAMPLES_PER_SYMBOL,
            'alignment_correction_samples': aligned - offset, 'header_fit_r2': float(r2[peak]),
            'cfo_hz': float(means[peak] - coef*template_mean),
            'cfo_header_halves_difference_hz': abs(fit_offsets[0] - fit_offsets[1]),
            'modulation_scale_hz': coef}


def estimate_width(iq, start, packet_samples):
    """Conditional occupied bandwidth; use both pre- and post-packet noise controls."""
    # Three ADC samples per edge cover fractional start alignment and filter delay.
    pad = 3
    guards = 256
    pulse = iq[start-pad:start+packet_samples+pad]
    n = len(pulse)
    left, right = start - pad - guards, start + packet_samples + pad + guards
    if left - n < 0 or right + n > len(iq):
        return {'width_status': 'NO_TWO_LOCAL_REFERENCES'}
    references = (iq[left-n:left], iq[right:right+n])
    if not all(np.isfinite(segment).all() for segment in (pulse, *references)):
        return {'width_status': 'NON_FINITE'}
    if any((np.abs(segment.real) >= .999).any() or (np.abs(segment.imag) >= .999).any()
           for segment in (pulse, *references)):
        return {'width_status': 'CLIPPING'}
    power = np.mean(np.abs(pulse)**2)
    reference = max(np.mean(np.abs(row)**2) for row in references)
    if reference <= 0 or power <= reference:
        return {'width_status': 'LOW_SIGNAL_TO_REFERENCE'}
    snr_db = float(10*np.log10((power - reference) / reference))
    if snr_db < MINIMUM_SNR_DB:
        return {'width_status': 'LOW_SIGNAL_TO_REFERENCE', 'snr_db': snr_db}
    estimates = []
    offsets = np.fft.fftshift(np.fft.fftfreq(FFT_BINS, 1/RATE))
    for window in (np.ones(n), np.hanning(n)):
        active = np.abs(np.fft.fftshift(np.fft.fft(pulse*window, FFT_BINS)))**2
        for row in references:
            noise = np.abs(np.fft.fftshift(np.fft.fft(row*window, FFT_BINS)))**2
            excess = np.maximum(active - noise, 0)
            if excess.sum() <= 0:
                return {'width_status': 'NO_SPECTRAL_EXCESS', 'snr_db': snr_db}
            if excess[abs(offsets) >= .44*RATE].sum() > .001*excess.sum():
                return {'width_status': 'BAND_EDGE_ENERGY', 'snr_db': snr_db}
            low, high = np.interp([.005, .995], np.cumsum(excess)/excess.sum(), offsets)
            estimates.append(float(high-low))
    width_spread = max(estimates) - min(estimates)
    width = float(np.median(estimates))
    result = {'snr_db': snr_db, 'width_method_min_hz': min(estimates),
              'width_method_max_hz': max(estimates), 'width_method_variation_hz': width_spread}
    if width_spread > .08*width:
        return {**result, 'width_status': 'WINDOW_OR_REFERENCE_SENSITIVE'}
    return {**result, 'width_status': 'CONDITIONAL_ESTIMATE', 'width_99_hz': width}


def characterize(receipt, capture_root=ROOT):
    capture_root = capture_root.resolve()
    campaign = json.loads(receipt.read_text())
    manifest_path = receipt.with_name('beacon-manifest.json')
    manifest = json.loads(manifest_path.read_text())
    runtime = doctor()
    if not manifest['authorized_lab_beacon'] or campaign['iq_origin'] != 'REAL':
        raise ValueError('Controlled laboratory evidence required')
    if not runtime['available']:
        raise RuntimeError(f"Pinned offline BLE decoder unavailable: {runtime['status']}")
    declared_captures = set(manifest['capture_receipts'])
    binary_hash = sha(Path(runtime['binary']))
    if binary_hash != campaign['decoder']['binary_sha256']:
        raise ValueError('Decoder binary differs from evidence receipt')

    rows, windows = [], []
    with tempfile.TemporaryDirectory(prefix='doram-rf-lab-') as tmp:
        raw = Path(tmp) / 'lab.cf32'
        for record in campaign['windows']:
            path = (capture_root / record['capture_path']).resolve()
            if not path.is_relative_to(capture_root) or path.name != 'capture.json':
                raise ValueError('Capture receipt must stay inside the declared archive root')
            capture = json.loads(path.read_text())
            iq_path = path.with_name('iq.npy')
            digest = sha(iq_path)
            if not (record['origin'] == capture['mode'] == 'REAL'
                    and capture['receive_only'] and capture['scope'] == 'CONTROLLED_BLE_BEACON'
                    and capture['continuity_verified'] and capture['status'] == 'COMPLETE'
                    and record['capture_path'] in declared_captures
                    and digest == record['iq_sha256'] == capture['iq_sha256']
                    and capture['settings']['sample_rate_sps'] == RATE):
                raise ValueError(f'Inconsistent physical capture: {path}')
            iq = np.load(iq_path, mmap_mode='r')
            if iq.shape != (capture['sample_count'],) or iq.dtype != '<c8':
                raise ValueError(f'Invalid I/Q: {iq_path}')
            center = capture['settings']['frequency_hz']
            frequency = round(center)
            callbacks = []
            iq.tofile(raw)
            decoded = decode_file(raw, RATE, frequency, 'REAL',
                                  lab_service_uuid=manifest['lab_service_uuid'],
                                  lab_packet_observer=lambda *packet, output=callbacks: output.append(packet))
            if (decoded['input_sha256'] != record['decoder']['decoder_input_sha256']
                    or len(callbacks) != record['lab_marker_crc_valid_advertisements']
                    or any(packet[0] != frequency for packet in callbacks)):
                raise ValueError(f'Inconsistent marker decode: {path}')
            if record['phase'] == 'OFF' and callbacks:
                raise ValueError(f'Unexpected marker in control capture: {path}')
            window = {'capture_path': record['capture_path'], 'captured_utc': capture['captured_utc'],
                      'sha256': digest, 'channel': CHANNELS[frequency], 'phase': record['phase'],
                      'marker_crc_packets': len(callbacks), 'settings': capture['settings']}
            windows.append(window)
            for _, relative_us, frame_bytes in callbacks:
                row = {**window, 'nominal_frequency_hz': frequency, 'uhd_center_readback_hz': center,
                       'decoder_relative_time_us': relative_us}
                fit = estimate_center(iq, relative_us*SAMPLES_PER_SYMBOL)
                if fit is None:
                    rows.append({**row, 'frequency_status': 'HEADER_NOT_ALIGNED',
                                 'width_status': 'HEADER_NOT_ALIGNED'})
                    continue
                measured = center + fit['cfo_hz']
                absolute = abs(measured-frequency)
                packet_samples = 8*frame_bytes*SAMPLES_PER_SYMBOL
                rows.append({**row, **fit, 'frequency_status': 'RECEIVER_RELATIVE',
                             'carrier_hz_on_receiver_clock': measured, 'abs_nominal_offset_hz': absolute,
                             'abs_nominal_offset_ppm': 1e6*absolute/frequency,
                             'duration_us_from_verified_LE1M_frame': packet_samples/SAMPLES_PER_SYMBOL,
                             'fft_grid_spacing_hz': RATE/FFT_BINS, 'record_resolution_hz': RATE/packet_samples,
                             **estimate_width(iq, fit['packet_start_sample'], packet_samples)})
    return {'mode': 'REPLAY', 'iq_origin': 'REAL', 'receipt': str(receipt.relative_to(capture_root)) if receipt.is_relative_to(capture_root) else receipt.name,
            'receipt_sha256': sha(receipt), 'manifest_sha256': sha(manifest_path),
            'decoder_sha256': binary_hash, 'windows': windows, 'packets': rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--capture-root', type=Path, default=ROOT)
    parser.add_argument('--output', type=Path, required=True)
    opts = parser.parse_args()
    evidence = characterize(opts.receipt.resolve(), opts.capture_root)
    opts.output.mkdir(parents=True, exist_ok=True)
    (opts.output / 'ble-replay.json').write_text(json.dumps(evidence, indent=2, allow_nan=False) + '\n')
    rows = evidence['packets']
    with (opts.output / 'ble-packets.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=sorted({key for row in rows for key in row}))
        writer.writeheader()
        writer.writerows(rows)
    print(f"{len(evidence['windows'])} verified archived windows, {len(rows)} CRC+marker packets")
    for channel in CHANNELS.values():
        records = [row for row in rows if row['channel'] == channel]
        count = sum(row.get('width_99_hz') is not None for row in records)
        print(f'Channel {channel}: {len(records)} CRC+marker packets, {count} conditional widths')


if __name__ == '__main__':
    main()

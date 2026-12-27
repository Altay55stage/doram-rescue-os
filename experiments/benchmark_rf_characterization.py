#!/usr/bin/env python3
"""Compare guarded RF characterization and temporal detection on independent numerical I/Q."""
import argparse
import csv
import hashlib
import json
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / 'services/sdr-engine'
sys.path.insert(0, str(ENGINE))
from rf_characterization import compare_detectors

FFT_SIZE = 2048
N_FRAMES = 48
CENTER_HZ = 2.4e9
REFERENCE_FRAMES = 8
EVALUATION_START = 18
SEEDS = range(41031, 41039)


@dataclass(frozen=True)
class Case:
    name: str
    family: str
    rate_hz: int = 4_000_000
    offset_fraction: float = .22
    snr_db: float = 25
    intervals: tuple = ((24, 33),)
    perturbation: str = 'none'


CASES = (
    Case('tone', 'CW'),
    Case('gfsk_clean', 'GFSK'),
    Case('gfsk_weak', 'GFSK', snr_db=8),
    Case('qpsk_clean', 'RRC-QPSK'),
    Case('qpsk_weak', 'RRC-QPSK', snr_db=8),
    Case('qpsk_coarse_fft_grid', 'RRC-QPSK', rate_hz=16_000_000),
    Case('ofdm_clean', 'OFDM'),
    Case('ofdm_medium_snr', 'OFDM', snr_db=12),
    Case('ofdm_edge', 'OFDM', offset_fraction=.39, perturbation='partial_filter'),
    Case('ofdm_saturated', 'OFDM', perturbation='saturation'),
    Case('two_qpsk_bursts', 'RRC-QPSK', intervals=((24, 30), (37, 44)), perturbation='second_offset'),
    Case('qpsk_with_dc_spur', 'RRC-QPSK', perturbation='dc_spur'),
    Case('noise_only', 'NONE', intervals=()),
    Case('noise_step', 'NONE', intervals=(), perturbation='noise_step'),
    Case('noise_impulse', 'NONE', intervals=(), perturbation='noise_impulse'),
)


def waveform(family, count, rng):
    if family == 'CW':
        return np.ones(count, dtype=np.complex128)
    if family == 'GFSK':
        samples_per_symbol = 8
        taps_time = np.arange(-3 * samples_per_symbol, 3 * samples_per_symbol + 1) / samples_per_symbol
        # A Gaussian pulse and continuous phase distinguish this numerical
        # family from an ideal rectangular spectral mask.
        taps = np.exp(-2 * (np.pi * .5 * taps_time) ** 2 / np.log(2))
        bits = rng.choice([-1., 1.], size=count // samples_per_symbol + 7)
        shaped = np.convolve(np.repeat(bits, samples_per_symbol), taps / taps.sum(), 'same')
        phase = np.cumsum(shaped[3 * samples_per_symbol:3 * samples_per_symbol + count])
        return np.exp(2j * np.pi * .25 * phase / samples_per_symbol)
    if family == 'RRC-QPSK':
        samples_per_symbol = 12
        rolloff = .35
        pulse_time = np.arange(-8 * samples_per_symbol, 8 * samples_per_symbol + 1) / samples_per_symbol
        pulse = np.empty(pulse_time.size)
        zero = pulse_time == 0
        regular = ~zero
        u = pulse_time[regular]
        pulse[regular] = (np.sin(np.pi * u * (1 - rolloff)) +
                          4 * rolloff * u * np.cos(np.pi * u * (1 + rolloff))) / (
                              np.pi * u * (1 - (4 * rolloff * u) ** 2))
        pulse[zero] = 1 - rolloff + 4 * rolloff / np.pi
        impulses = np.zeros(count + 18 * samples_per_symbol, dtype=complex)
        symbols = rng.choice([-1, 1], size=impulses[::samples_per_symbol].size) + 1j * rng.choice(
            [-1, 1], size=impulses[::samples_per_symbol].size)
        impulses[::samples_per_symbol] = symbols
        return np.convolve(impulses, pulse, 'same')[8 * samples_per_symbol:8 * samples_per_symbol + count]
    if family == 'OFDM':
        symbol_size = 256
        cp_size = 32
        subcarriers = np.r_[np.arange(1, 29), np.arange(symbol_size - 28, symbol_size)]
        carriers = np.zeros(((count + symbol_size + cp_size - 1) // (symbol_size + cp_size), symbol_size),
                            dtype=complex)
        shape = (carriers.shape[0], subcarriers.size)
        carriers[:, subcarriers] = rng.choice([-1, 1], shape) + 1j * rng.choice([-1, 1], shape)
        blocks = np.fft.ifft(carriers, axis=1)
        return np.hstack((blocks[:, -cp_size:], blocks)).reshape(-1)[:count]
    raise ValueError(f'Unknown numerical family {family}')


def occupied_interval(frequencies, energy, bins):
    if not bins.size:
        return None
    values = np.maximum(energy[bins], 0)
    if values.sum() <= 0:
        return None
    cumulative = np.cumsum(values) / values.sum()
    low, high = bins[np.searchsorted(cumulative, [.005, .995])]
    step = frequencies[1] - frequencies[0]
    return frequencies[low] - step / 2, frequencies[high] + step / 2


def build_reference(case, seed):
    rng = np.random.default_rng(seed)
    n = N_FRAMES * FFT_SIZE
    noise_rms = .04 * 10 ** (-case.snr_db / 20)
    noise = noise_rms / np.sqrt(2) * (rng.normal(size=n) + 1j * rng.normal(size=n))
    signal = np.zeros(n, dtype=complex)
    truth = np.zeros(N_FRAMES, dtype=bool)
    band = float(case.rate_hz)
    if case.perturbation == 'partial_filter':
        band = .76 * case.rate_hz
    for index, (start, stop) in enumerate(case.intervals):
        size = (stop - start) * FFT_SIZE
        segment = waveform(case.family, size, rng)
        offset = case.offset_fraction * case.rate_hz
        if index and case.perturbation == 'second_offset':
            offset += .12 * case.rate_hz
        segment = segment * np.exp(2j * np.pi * offset / case.rate_hz * np.arange(size))
        # Smooth only onset/offset to avoid defining the reference OBW chiefly
        # by a rectangular observation gate, leaving the duration measurable.
        ramp = .5 - .5 * np.cos(np.linspace(0, np.pi, 128))
        segment[:128] *= ramp
        segment[-128:] *= ramp[::-1]
        segment *= .04 / np.sqrt(np.mean(np.abs(segment) ** 2))
        signal[start * FFT_SIZE:stop * FFT_SIZE] = segment
        truth[start:stop] = True
    if case.perturbation == 'noise_step':
        noise[22 * FFT_SIZE:] *= 3
    if case.perturbation == 'noise_impulse':
        noise[26 * FFT_SIZE:27 * FFT_SIZE] *= 7
    samples = signal + noise
    if case.perturbation == 'dc_spur':
        samples[truth.repeat(FFT_SIZE)] += .06
    if case.perturbation == 'saturation':
        scaled = samples[truth.repeat(FFT_SIZE)] * 70
        samples[truth.repeat(FFT_SIZE)] = np.clip(scaled.real, -1, 1) + 1j * np.clip(scaled.imag, -1, 1)

    expected_width = expected_center = expected_power = None
    eligible = False
    if truth.any():
        frequencies = np.fft.fftshift(np.fft.fftfreq(n, 1 / case.rate_hz))
        energy = np.abs(np.fft.fftshift(np.fft.fft(signal))) ** 2
        low, high = occupied_interval(frequencies, energy, np.arange(n))
        expected_width = float(high - low)
        expected_center = float(CENTER_HZ + (low + high) / 2)
        expected_power = float(10 * np.log10(np.mean(np.abs(signal[truth.repeat(FFT_SIZE)]) ** 2)))
        fft_step = case.rate_hz / FFT_SIZE
        half = min(.44 * case.rate_hz, .45 * band)
        eligible = (-half < low < high < half and (low > 2 * fft_step or high < -2 * fft_step)
                    and case.perturbation not in ('saturation', 'dc_spur'))
    # Use the same complex64 capture format for both methods. This also keeps
    # the fixture hash independent of excess waveform-generator precision.
    samples = samples.astype('<c8')
    return samples, truth, {
        'frequency_hz': CENTER_HZ, 'sample_rate_sps': case.rate_hz, 'rf_bandwidth_hz': band,
    }, {
        'expected_obw_hz': expected_width, 'expected_center_hz': expected_center,
        'expected_signal_dbfs': expected_power, 'obw_scope_valid': eligible,
        'sample_sha256': hashlib.sha256(samples.tobytes()).hexdigest(),
    }


def classical(samples, settings):
    """Fixed energy gate and conventional quantile width after reference subtraction and band mask."""
    start = time.perf_counter()
    rate = settings['sample_rate_sps']
    frames = samples.reshape(-1, FFT_SIZE)
    power = np.mean(np.abs(frames) ** 2, axis=1)
    reference = float(np.median(power[:REFERENCE_FRAMES]))
    active = power > reference * 10 ** .8
    active[:EVALUATION_START] = False
    width = center = power_db = None
    if active.any():
        spectrum = np.abs(np.fft.fftshift(np.fft.fft(frames * np.hanning(FFT_SIZE), axis=1), axes=1)) ** 2
        reference_psd = spectrum[:REFERENCE_FRAMES].mean(axis=0)
        excess = spectrum[active].mean(axis=0) - reference_psd
        frequencies = np.fft.fftshift(np.fft.fftfreq(FFT_SIZE, 1 / rate))
        usable = np.flatnonzero((np.abs(frequencies) < min(.44 * rate, .45 * settings['rf_bandwidth_hz']))
                                & (np.abs(frequencies) > 2 * rate / FFT_SIZE))
        bounds = occupied_interval(frequencies, excess, usable)
        if bounds:
            low, high = bounds
            width = float(high - low)
            center = float(CENTER_HZ + (low + high) / 2)
        if excess.sum() > 0 and reference_psd.sum() > 0:
            power_db = float(10 * np.log10(reference * excess.sum() / reference_psd.sum()))
    return {
        'mode': 'SIMULATED', 'status': 'ESTIMATE' if width is not None else 'NO_ESTIMATE',
        'width': width, 'center': center, 'power': power_db, 'activity': active,
        'runtime_ms': 1000 * (time.perf_counter() - start),
    }


def doram(samples, truth, settings):
    result = compare_detectors(samples, settings, truth, 'SIMULATED')
    info = result['occupied_bandwidth_99'] or {}
    activity = np.zeros(truth.size, dtype=bool)
    activity[result['methods']['robust_temporal']['active_frame_indices']] = True
    ratio = result['signal_to_reference_db']
    return {
        'mode': result['mode'], 'status': result['occupied_bandwidth_status'],
        'width': info.get('width_hz'), 'center': info.get('center_hz'),
        'power': result['noise_reference_relative_db'] + ratio if ratio is not None else None,
        'activity': activity, 'runtime_ms': 1000 * result['wall_s'],
    }


def exercise(cases=CASES, seeds=SEEDS):
    rows = []
    for case in cases:
        for seed in seeds:
            samples, truth, settings, reference = build_reference(case, seed)
            for name, result in (('CLASSIC', classical(samples, settings)), ('DORAM_ROBUST', doram(samples, truth, settings))):
                activity = result['activity'][EVALUATION_START:]
                eligible = truth[EVALUATION_START:]
                timestep = FFT_SIZE / case.rate_hz
                expected_duration = float(eligible.sum() * timestep)
                observed_duration = float(activity.sum() * timestep)
                pairwise_errors = {}
                for key, expected, measured in (
                    ('width_error_hz', reference['expected_obw_hz'], result['width']),
                    ('center_error_hz', reference['expected_center_hz'], result['center']),
                    ('power_error_db', reference['expected_signal_dbfs'], result['power']),
                ):
                    pairwise_errors[key] = abs(expected - measured) if expected is not None and measured is not None else None
                relative_width = (100 * pairwise_errors['width_error_hz'] / reference['expected_obw_hz']
                                  if pairwise_errors['width_error_hz'] is not None else None)
                rows.append({
                    'method': name, 'case': case.name, 'family': case.family, 'seed': seed,
                    'mode': result['mode'], 'sample_rate_hz': case.rate_hz, 'fft_resolution_hz': 1 / timestep,
                    'input_snr_db': case.snr_db if eligible.any() else None, **reference, **pairwise_errors,
                    'relative_width_error_pct': relative_width, 'width_published_hz': result['width'],
                    'center_published_hz': result['center'], 'signal_published_dbfs': result['power'],
                    'bandwidth_status': result['status'], 'observation_frames': int(eligible.size),
                    'true_positive_frames': int((eligible & activity).sum()),
                    'false_positive_frames': int((~eligible & activity).sum()),
                    'false_negative_frames': int((eligible & ~activity).sum()),
                    'true_duration_s': expected_duration, 'observed_duration_s': observed_duration,
                    'duration_absolute_error_s': abs(expected_duration - observed_duration),
                    'runtime_ms': result['runtime_ms'],
                })
    return rows


def aggregate(rows):
    in_scope = [row for row in rows if row['obw_scope_valid']]
    published = [row for row in in_scope if row['width_published_hz'] is not None]

    def median(key, cases=published):
        values = [row[key] for row in cases if row[key] is not None]
        return statistics.median(values) if values else None

    tp, fp, fn = [sum(row[key] for row in rows) for key in
                  ('true_positive_frames', 'false_positive_frames', 'false_negative_frames')]
    return {
        'conditions': len(rows), 'in_scope': len(in_scope), 'width_published_in_scope': len(published),
        'width_published_outside_scope': sum(not row['obw_scope_valid'] and row['width_published_hz'] is not None
                                             for row in rows),
        'abstentions': sum(row['width_published_hz'] is None for row in rows),
        'median_width_absolute_error_hz_in_scope': median('width_error_hz'),
        'median_width_relative_error_pct_in_scope': median('relative_width_error_pct'),
        'median_center_absolute_error_hz_in_scope': median('center_error_hz'),
        'median_power_absolute_error_db_in_scope': median('power_error_db', in_scope),
        'median_duration_absolute_error_s': median('duration_absolute_error_s', rows),
        'median_pipeline_runtime_ms': median('runtime_ms', rows),
        'tp_frames': tp, 'fp_frames': fp, 'fn_frames': fn,
        'precision_frames': tp / (tp + fp) if tp + fp else None,
        'recall_frames': tp / (tp + fn) if tp + fn else None,
        'f1_frames': 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None,
        'bandwidth_statuses': dict(Counter(row['bandwidth_status'] for row in rows)),
    }


def save(rows, output):
    output.mkdir(parents=True, exist_ok=True)
    by_method = {name: [row for row in rows if row['method'] == name] for name in ('CLASSIC', 'DORAM_ROBUST')}
    joint = set.intersection(*({(row['case'], row['seed']) for row in values
                                   if row['obw_scope_valid'] and row['width_published_hz'] is not None}
                               for values in by_method.values()))
    limits = [
        'SIMULATED independent waveform and noise families. No protocol labels, calibrated hardware or range claims.',
        'Classical width uses a quiet-reference subtraction, identical FFT grid and the same usable band mask.',
        'DORaM measure pools candidates across its detectors; temporal precision and duration compare their emitted masks.',
        'Duration error is total occupancy on the common frame domain; it does not prove individual edge alignment.',
        'Near-tone percent errors are dominated by estimator FFT resolution. Inspect absolute errors and family metrics.',
        'Reported runtimes include different work: DORaM also computes temporal spectrum and quality diagnostics.',
    ]
    report = {
        'mode': 'SIMULATED', 'seed_count': len(SEEDS), 'conditions_per_method': len(rows) // 2, 'limits': limits,
        'method_description': {
            'CLASSIC': 'Fixed power gate 8 dB above first eight frames, Welch PSD and 99% positive excess quantiles.',
            'DORAM_ROBUST': 'Existing DORaM DSP; reference-window and persistence detectors, plus usability and width stability gates.',
        },
        'by_method': {name: aggregate(values) for name, values in by_method.items()},
        'paired_accepted_in_scope': {name: aggregate([row for row in values if (row['case'], row['seed']) in joint])
                                     for name, values in by_method.items()},
        'by_case': {case.name: {name: aggregate([row for row in values if row['case'] == case.name])
                               for name, values in by_method.items()} for case in CASES},
        'engine_sha256': hashlib.sha256((ENGINE / 'rf_characterization.py').read_bytes()).hexdigest(),
        'benchmark_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    (output / 'summary.json').write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
    with (output / 'runs.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    opts = parser.parse_args()
    save(exercise(), opts.output)


if __name__ == '__main__':
    main()

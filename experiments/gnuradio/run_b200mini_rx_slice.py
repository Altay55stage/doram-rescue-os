"""Execute a bounded RX-only flowgraph and archive relative RF evidence."""
from contextlib import contextmanager
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import signal
import subprocess
import time

import matplotlib
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / 'data/b200mini/acquisition.lock'
LTE_DOWNLINK_HZ = {1: (2_110e6, 2_170e6), 7: (2_620e6, 2_690e6), 20: (791e6, 821e6)}


def verify_rf_scope(center, rate, lte_band):
    """Keep the entire nominal slice inside the selected receive-only scope."""
    if lte_band is None:
        return 2.4e9 <= center <= 5.9e9
    low, high = LTE_DOWNLINK_HZ[lte_band]
    return low <= center - rate / 2 and center + rate / 2 <= high


@contextmanager
def traffic(gateway, output):
    """Optional ordinary ICMP load to the operator's own AP via macOS."""
    if gateway is None:
        yield
        return
    with (output / 'icmp.log').open('w') as log:
        command = ['/sbin/ping', '-n', '-i', '.1', '-s', '1400', '-c', '40', str(gateway)]
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
        try:
            time.sleep(.2)
            if process.poll() is not None:
                raise RuntimeError('ICMP load failed to start, see icmp.log')
            yield
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
            process.wait(timeout=5)


def acquire(graph, output, rate=1_000_000, center=5_220_000_000, count=1_000_000, gateway=None,
            lte_band=None):
    spec = importlib.util.spec_from_file_location('rx_graph', graph)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with LOCK.open('a+b') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        start = time.monotonic()
        radio = module.b200mini_rx_slice(samp_rate=rate, center_hz=center, record_samples=count)
        try:
            source = radio.radio_rx
            settings = {
                'sample_rate_sps': source.get_samp_rate(),
                'frequency_hz': source.get_center_freq(0),
                'gain_db': source.get_gain(0),
                'port': source.get_antenna(0),
                'analog_filter_hz': source.get_bandwidth(0),
            }
            if (settings['sample_rate_sps'] != rate or settings['port'] != 'RX2'
                    or abs(settings['frequency_hz'] - center) > 100):
                raise RuntimeError(f'Unexpected RF readback: {settings}')
            with traffic(gateway, output):
                started = datetime.now(timezone.utc).isoformat()
                radio.start()
                radio.wait()
                finished = datetime.now(timezone.utc).isoformat()
            path = Path(radio.output_path)
        finally:
            radio.stop()
            radio.wait()
            del radio
        timing = time.monotonic() - start
    raw = path.read_bytes()
    iq = np.frombuffer(raw, dtype=np.complex64)
    if iq.size != count or not np.isfinite(iq).all() or not np.any(iq):
        raise ValueError(f'Expected {count} finite nonzero complex samples, got {iq.size}')
    rate = settings['sample_rate_sps']
    center = settings['frequency_hz']
    nfft = 2048
    frames = iq[:iq.size // nfft * nfft].reshape(-1, nfft)
    values = np.fft.fftshift(np.fft.fft(frames * np.hanning(nfft), axis=1), axes=1)
    power = np.square(np.abs(values))
    ref = power.max()
    if not np.isfinite(ref) or ref <= 0:
        raise ValueError('No usable RF power')
    db = 10 * np.log10(np.maximum(power / ref, 1e-12))
    mean_db = 10 * np.log10(np.maximum(power.mean(axis=0) / ref, 1e-12))
    freq = (center + np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))) / 1e6
    frame_seconds = nfft / rate

    from matplotlib import pyplot as plt
    fig, (spectrum, waterfall) = plt.subplots(2, 1, sharex=True, figsize=(9, 6), layout='constrained')
    fig.suptitle(f'B200mini RX2 · capture REAL GNU Radio · {rate / 1e6:g} Méch/s')
    spectrum.plot(freq, mean_db)
    spectrum.set_ylabel('dB relatifs')
    image = waterfall.imshow(db, aspect='auto', origin='lower',
                             extent=(freq[0], freq[-1], 0, len(frames) * frame_seconds),
                             vmin=float(np.percentile(db, 20)), vmax=float(np.percentile(db, 99.9)))
    waterfall.set_xlabel('Fréquence (MHz)')
    waterfall.set_ylabel('Temps nominal (s)')
    fig.colorbar(image, ax=waterfall, label='dB relatifs')
    fig.savefig(output / 'spectrum-waterfall.png', dpi=140)
    plt.close(fig)
    np.savez_compressed(output / 'analysis.npz', frequencies_mhz=freq, mean_relative_db=mean_db, waterfall_relative_db=db)
    receipt = {
        'mode': 'REAL', 'serial_requested': os.environ['DORAM_B200MINI_SERIAL'], 'receive_only': True,
        'settings_readback': settings, 'started_utc': started, 'finished_utc': finished,
        'wall_seconds_including_open': timing, 'complex_samples': int(iq.size), 'iq_bytes': len(raw),
        'iq_file': path.name, 'iq_sha256': hashlib.sha256(raw).hexdigest(),
        'graph_sha256': hashlib.sha256(graph.read_bytes()).hexdigest(),
        'nominal_sampled_duration_s': iq.size / rate, 'frame_duration_s': frame_seconds,
        'relative_floor_percentile20_db': float(np.percentile(db, 20)),
        'frame_power_relative_to_unit_db': (10 * np.log10(np.maximum(
            power.sum(axis=1) / (nfft * np.square(np.hanning(nfft)).sum()), 1e-30))).tolist(),
        'phase': 'ICMP_LOAD' if gateway else 'NO_ADDED_ICMP',
        'fraction_near_full_scale_component': float(np.mean((np.abs(iq.real) >= .99) | (np.abs(iq.imag) >= .99))),
        'calibrated_dbm': False, 'continuous_capture_verified': False,
        'occupied_bandwidth_full_channel_hz': None, 'protocol_attribution': 'UNKNOWN',
        'limits': ['Partial channel view. No packet decode or source attribution.',
                   'Time axis uses sample index. Review the UHD log for overruns.'],
    }
    if lte_band is not None:
        # Exclude LO/DC and conservatively use only the inner 80% of the
        # sampled slice, also limited by the hardware filter readback.
        offsets = (freq * 1e6) - center
        filter_hz = float(settings['analog_filter_hz'])
        admitted_half_width = min(.4 * rate, .5 * filter_hz)
        mask = (np.abs(offsets) <= admitted_half_width) & (np.abs(offsets) >= 4 * rate / nfft)
        if not mask.any():
            raise ValueError('No FFT bins remain inside the RF filter and outside the DC guard')
        # Hann normalization produces a two-sided PSD relative to complex full scale.
        mean_psd = power.mean(axis=0) / (rate * np.square(np.hanning(nfft)).sum())
        psd_db = 10 * np.log10(np.maximum(mean_psd[mask], 1e-30))
        bin_width = rate / nfft
        frame_db = 10 * np.log10(np.maximum(power[:, mask].sum(axis=1)
            / (nfft * np.square(np.hanning(nfft)).sum()), 1e-30))
        receipt['spectrum_scope'] = {
            'kind': 'UNATTRIBUTED_ENERGY_IN_LTE_DOWNLINK_ALLOCATION',
            'eutra_downlink_band': lte_band,
            'allocation_hz': LTE_DOWNLINK_HZ[lte_band],
            'nominal_slice_hz': [center - rate / 2, center + rate / 2],
            'interior_analysis_bandwidth_hz': int(mask.sum()) * bin_width,
            'fft_bin_hz': bin_width,
            'dc_guard_half_width_hz': 4 * bin_width,
            'mean_psd_dbfs_per_hz_p10_p50_p90': np.percentile(psd_db, [10, 50, 90]).tolist(),
            'frame_power_dbfs_p10_p50_p90': np.percentile(frame_db, [10, 50, 90]).tolist(),
            'snr_db': None,
            'snr_limit': 'No separately measured source-off noise reference.',
        }
    (output / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt, indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('compiled_flowgraph', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--rate', type=int, default=1_000_000)
    parser.add_argument('--center-hz', type=float, default=5_220_000_000)
    parser.add_argument('--samples', type=int, default=1_000_000)
    parser.add_argument('--icmp-to-own-gateway', type=ipaddress.IPv4Address)
    parser.add_argument('--lte-downlink-band', type=int, choices=LTE_DOWNLINK_HZ,
                        help='Measure unattributed energy in a standardized LTE downlink allocation.')
    arguments = parser.parse_args()
    if not 1e6 <= arguments.rate <= 12e6 or not 1e6 <= arguments.samples <= 12e6:
        parser.error('Experimental USB2 RX cap is 12 MS/s and 12 million samples')
    if not verify_rf_scope(arguments.center_hz, arguments.rate, arguments.lte_downlink_band):
        parser.error('The entire nominal slice must fit inside the selected RX frequency scope')
    gateway = arguments.icmp_to_own_gateway
    if gateway and arguments.lte_downlink_band is not None:
        parser.error('LTE downlink observation has no active traffic option')
    if gateway and not any(gateway in ipaddress.IPv4Network(scope) for scope in
                           ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')):
        parser.error('Use only the private address of your access point')
    graph = arguments.compiled_flowgraph.resolve()
    output = arguments.output.resolve()
    output.mkdir()
    os.chdir(output)
    matplotlib.use('Agg')
    # A stalled flowgraph may block in native code; enforce the hard deadline here.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(75)
    try:
        acquire(graph, output, arguments.rate, arguments.center_hz, arguments.samples, gateway,
                arguments.lte_downlink_band)
    finally:
        signal.alarm(0)


if __name__ == '__main__':
    main()

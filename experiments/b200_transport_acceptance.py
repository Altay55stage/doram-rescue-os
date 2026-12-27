"""Measure bounded RX profiles without modifying the production SDR policy."""
import argparse
import fcntl
import json
from hashlib import file_digest
from pathlib import Path
import resource
import signal
import subprocess
import sys
import time

import numpy as np
import uhd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from b200mini_backend import HARDWARE_LOCK, SERIAL, detect, utc

SC8_PEAK = 0.01


def profile(device, rate, wire, seconds, output):
    device.set_rx_rate(rate, 0)
    actual = float(device.get_rx_rate(0))
    if actual != rate:
        raise RuntimeError(f'UHD readback {actual:g} differs from requested {rate:g}')
    options = uhd.usrp.StreamArgs('fc32', wire)
    options.channels = [0]
    if wire == 'sc8':
        options.args = uhd.types.DeviceAddr(f'peak={SC8_PEAK}')
    near_rail = 0.99 * (SC8_PEAK if wire == 'sc8' else 1.0)
    stream = device.get_rx_stream(options)
    start = uhd.types.StreamCMD(uhd.types.StreamMode.start_cont)
    start.stream_now = True
    stop = uhd.types.StreamCMD(uhd.types.StreamMode.stop_cont)
    metadata = uhd.types.RXMetadata()
    buffer = np.empty((1, 262144), np.complex64)
    target = int(rate * seconds)
    samples = reads = gap_samples = missing_times = 0
    expected = None
    clip = 0
    examined = 0
    peak = 0.
    energy = 0.
    first = None
    error = None
    started, cpu = time.monotonic(), time.process_time()
    start_utc = utc()
    try:
        stream.issue_stream_cmd(start)
        while samples < target:
            if time.monotonic() - started > seconds + 3:
                error = 'Host deadline exceeded'
                break
            count = stream.recv(buffer[:, :min(target - samples, buffer.shape[1])], metadata, .3)
            if metadata.error_code != uhd.types.RXMetadataErrorCode.none or count <= 0:
                error = metadata.strerror() if count or metadata.error_code != uhd.types.RXMetadataErrorCode.none else 'Empty RX'
                break
            reads += 1
            if metadata.has_time_spec:
                observed = metadata.time_spec.get_real_secs()
                if expected is not None:
                    gap_samples += abs(round((observed - expected) * rate))
                expected = observed + count / rate
            else:
                missing_times += 1
                expected = None
            if first is None:
                first = buffer[0, :count].copy()
            if reads == 1 or reads % 16 == 0:
                data = buffer[0, :count]
                peaks = np.maximum(abs(data.real), abs(data.imag))
                clip += int(np.count_nonzero(peaks >= near_rail))
                peak = max(peak, float(peaks.max()))
                energy += float(np.vdot(data, data).real)
                examined += count
            samples += count
    finally:
        try:
            stream.issue_stream_cmd(stop)
        except RuntimeError as err:
            error = error or str(err)
        del stream
    elapsed = time.monotonic() - started
    artifact = None
    if first is not None:
        artifact = f'{wire}-{rate}-{seconds}.npy'
        np.save(output / artifact, first)
        with (output / artifact).open('rb') as raw:
            checksum = file_digest(raw, 'sha256').hexdigest()
    duty = {'near_rail_fraction_sampled': clip/examined, 'near_rail_threshold_fc32': near_rail,
            'demonstrated_adc_clipping': None, 'peak_component_sampled': peak,
            'rms_sampled': (energy/examined)**.5,
            'distinct_real_levels_first_4096': int(np.unique(first.real[:4096]).size)} if examined else {}
    clean = error is None and not gap_samples and not missing_times and target == samples
    return {'mode': 'REAL', 'started_utc': start_utc, 'wire': wire, 'rate_sps': actual,
            'frequency_hz': device.get_rx_freq(0), 'gain_db': device.get_rx_gain(0),
            'analog_filter_hz': device.get_rx_bandwidth(0), 'port': device.get_rx_antenna(0),
            'target_s': seconds, 'wall_s': elapsed, 'target_samples': target,
            'samples': samples, 'reads': reads, 'timestamp_discontinuity_samples': gap_samples,
            'reads_without_timestamp': missing_times, 'first_error': error, 'complete': clean,
            'wire_mb_s': samples * (2 if wire == 'sc8' else 4) / elapsed / 1e6,
            'cpu_percent_one_core': (time.process_time()-cpu)/elapsed*100,
            'max_rss_bytes_macos': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            'artifact': artifact, 'sha256': checksum if artifact else None, **duty}


def run(device, plan, output, identity, fallback):
    results = []
    try:
        for rate, wire, duration in plan:
            result = profile(device, rate, wire, duration, output)
            results.append(result)
            print(json.dumps(result), flush=True)
            if result['first_error'] and 'overflow' not in result['first_error'].lower():
                break
            if fallback and result['complete']:
                break
    finally:
        report = {'receive_only': True, 'identity': identity, 'fallback': fallback,
                  'selected': next((row for row in results if row['complete']), None) if fallback else None,
                  'records': results}
        (output/'transport.json').write_text(json.dumps(report, indent=2, allow_nan=False)+'\n')


def deadline_expired(*_):
    raise TimeoutError('UHD transport campaign deadline exceeded')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--fallback', action='store_true', help='Use first qualified lower profile after an overrun')
    parser.add_argument('--seconds', type=int, choices=(10, 30, 60, 300), default=10)
    parser.add_argument('--rates', nargs='+', type=int, choices=(1, 4, 8, 10, 16, 20), default=(1, 4, 8, 10, 16, 20))
    args = parser.parse_args()
    args.output.mkdir()
    signal.signal(signal.SIGALRM, deadline_expired)
    signal.alarm(75 + args.seconds * len(set(args.rates)) * 2)
    with HARDWARE_LOCK.open('a+b') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identity = detect(uhd, usb_bootstrap=True)
        inventory = subprocess.check_output(['/usr/sbin/system_profiler','SPUSBDataType','-json'], timeout=20)
        (args.output/'usb.json').write_bytes(inventory)
        device = uhd.usrp.MultiUSRP(f'type=b200,serial={SERIAL}')
        device.set_rx_antenna('RX2', 0)
        device.set_rx_gain(65, 0)
        device.set_rx_freq(uhd.types.TuneRequest(5_220_000_000), 0)
        deadline = time.monotonic()+2
        while not device.get_rx_sensor('lo_locked', 0).to_bool():
            if time.monotonic() >= deadline:
                raise RuntimeError('RX LO did not lock')
            time.sleep(.025)
        (args.output/'rx-device.json').write_text(json.dumps(device.get_usrp_rx_info(0), indent=2)+'\n')
        rates = sorted(set(args.rates), reverse=args.fallback)
        plan = [(mhz*1_000_000, wire, args.seconds) for mhz in rates
                for wire in ('sc16', 'sc8') if wire == 'sc8' or mhz <= 10]
        run(device, plan, args.output, identity, args.fallback)


if __name__ == '__main__':
    main()

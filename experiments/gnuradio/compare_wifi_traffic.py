"""Paired GNU Radio observations with and without added ICMP to an owned router."""
import argparse
import csv
import hashlib
import ipaddress
import json
import random
import re
import subprocess
import sys
from datetime import UTC, datetime
from itertools import product
from pathlib import Path

import numpy as np

SEED = 20261224
PAIR_COUNT = 6
CENTER = 5_220_000_000
RATE = 1_000_000
SAMPLES = 1_000_000
NFFT = 512
PHASES = ('AMBIENT', 'ICMP_LOAD')
RUNNER = Path(__file__).with_name('run_b200mini_rx_slice.py').resolve()


def paired_schedule(seed=SEED):
    schedule = [PHASES] * (PAIR_COUNT // 2) + [PHASES[::-1]] * (PAIR_COUNT // 2)
    random.Random(seed).shuffle(schedule)
    return schedule


def randomization_probability(deltas, schedule):
    observed = abs(deltas.mean())
    # Recreate the balanced randomization, preserving observed capture order.
    chronological = deltas * np.array([1 if pair[0] == PHASES[0] else -1 for pair in schedule])
    assignments = [signs for signs in product([-1, 1], repeat=PAIR_COUNT) if sum(signs) == 0]
    null_means = [abs(np.mean(chronological * signs)) for signs in assignments]
    return sum(value >= observed - 1e-12 for value in null_means) / len(null_means)


def own_gateway(interface):
    route = subprocess.check_output(['/sbin/route', '-n', 'get', 'default'], text=True, timeout=5)
    fields = dict(re.findall(r'^\s*(\w+):\s*(\S+)', route, re.MULTILINE))
    if fields.get('interface') != interface:
        raise ValueError(f'The default IPv4 route does not use {interface}')
    gateway = subprocess.check_output(['/usr/sbin/ipconfig', 'getoption', interface, 'router'],
                                      text=True, timeout=5).strip()
    address = ipaddress.IPv4Address(gateway)
    scopes = [ipaddress.ip_network(cidr) for cidr in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')]
    if fields.get('gateway') != gateway or not any(address in scope for scope in scopes):
        raise ValueError('The DHCP and routing-table gateways must agree on a private IPv4 address')
    return gateway


def record(graph, output, interface):
    gateway = own_gateway(interface)
    schedule = paired_schedule()
    output.mkdir()
    manifest = {
        'mode': 'REAL', 'experiment': 'paired added-ICMP Wi-Fi RF observations',
        'recording_started_utc': datetime.now(UTC).isoformat(),
        'schedule': schedule, 'randomization_seed': SEED, 'requested_frequency_hz': CENTER,
        'requested_sample_rate_sps': RATE, 'requested_complex_samples': SAMPLES,
        'gateway_verification': 'private DHCP gateway equals default IPv4 router on the declared interface',
        'interface': interface, 'completed_runs': [],
    }
    manifest_path = output / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')
    for index, pair in enumerate(schedule, 1):
        for phase in pair:
            if own_gateway(interface) != gateway:
                raise RuntimeError('Gateway changed during experiment')
            run = output / f'pair-{index:02d}-{phase.lower()}'
            command = [sys.executable, str(RUNNER), str(graph), str(run), '--samples', str(SAMPLES),
                       '--center-hz', str(CENTER), '--rate', str(RATE)]
            if phase == 'ICMP_LOAD':
                command.extend(['--icmp-to-own-gateway', gateway])
            try:
                with run.with_suffix('.log').open('w') as log:
                    subprocess.run(command, check=True, stdout=log, stderr=subprocess.STDOUT, timeout=80)
            finally:
                ping_log = run / 'icmp.log'
                if ping_log.is_file():
                    ping_log.write_text(ping_log.read_text().replace(gateway, '[router]'))
            manifest['completed_runs'].append(run.name)
            manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')
            print(run.name, flush=True)
    manifest['recording_finished_utc'] = datetime.now(UTC).isoformat()
    manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')


def measure_run(run):
    receipt = json.loads((run / 'receipt.json').read_text())
    raw = (run / receipt['iq_file']).read_bytes()
    if hashlib.sha256(raw).hexdigest() != receipt['iq_sha256']:
        raise ValueError(f'I/Q hash mismatch: {run.name}')
    iq = np.frombuffer(raw, dtype=np.complex64)
    if iq.size != SAMPLES or receipt['complex_samples'] != SAMPLES:
        raise ValueError(f'Unexpected I/Q sample count: {run.name}')
    window = np.hanning(NFFT)
    offsets = np.fft.fftfreq(NFFT, d=1 / RATE)
    mask = (np.abs(offsets) >= 4 * RATE / NFFT) & (np.abs(offsets) <= .4 * RATE)
    frames = iq[:iq.size // NFFT * NFFT].reshape(-1, NFFT)
    power = np.square(np.abs(np.fft.fft(frames * window, axis=1)))[:, mask].sum(axis=1)
    levels = 10 * np.log10(np.maximum(power / (NFFT * np.square(window).sum()), 1e-30))
    report = {
        'run': run.name,
        'started_utc': receipt['started_utc'],
        'sampled_duration_s': receipt['nominal_sampled_duration_s'],
        'rf_settings': receipt['settings_readback'],
        'processed_bandwidth_hz': mask.sum().item() * RATE / NFFT,
        'frame_power_dbfs_p10_p50_p90_p99': np.percentile(levels, [10, 50, 90, 99]).tolist(),
        'near_full_scale_fraction': receipt['fraction_near_full_scale_component'],
        'iq_sha256': receipt['iq_sha256'],
        'flowgraph_sha256': receipt['graph_sha256'],
        'uhd_diagnostics': [line for line in
                            run.with_suffix('.log').read_text().partition('\n{\n')[0].splitlines()
                            if re.search(r'overrun|overflow|timeout|\[ERROR\]|\[WARN(?:ING)?\]', line, re.IGNORECASE)
                            or re.fullmatch(r'O+', line.strip())],
    }
    if (run / 'icmp.log').exists():
        log = (run / 'icmp.log').read_text()
        totals = re.search(r'(\d+) packets transmitted, (\d+) packets received', log)
        rtts = [float(value) for value in re.findall(r'icmp_seq=\d+[^\n]*?time=([\d.]+) ms', log)]
        if not (totals and rtts):
            raise ValueError(f'No successful native traffic evidence for {run.name}')
        report['icmp_packets_transmitted'] = int(totals[1])
        report['icmp_packets_received'] = int(totals[2])
        report['icmp_rtt_ms'] = rtts
        report['icmp_rtt_ms_p50_p90'] = np.percentile(rtts, [50, 90]).tolist()
    return report


def analyze(output):
    manifest = json.loads((output / 'manifest.json').read_text())
    if not manifest.get('recording_finished_utc') or len(manifest['completed_runs']) != 2 * PAIR_COUNT:
        raise ValueError('The predeclared paired schedule is incomplete')
    schedule = paired_schedule(manifest['randomization_seed'])
    expected_names = [f'pair-{index:02d}-{phase.lower()}'
                      for index, pair in enumerate(schedule, 1) for phase in pair]
    if manifest['schedule'] != [list(pair) for pair in schedule] or manifest['completed_runs'] != expected_names:
        raise ValueError('Observed acquisition order does not match the predeclared schedule')
    runs = [measure_run(output / name) for name in manifest['completed_runs']]
    if any((run['rf_settings'], run['flowgraph_sha256']) !=
           (runs[0]['rf_settings'], runs[0]['flowgraph_sha256']) for run in runs):
        raise ValueError('RF readbacks or flowgraph changed among paired observations')
    pairs = []
    for index in range(PAIR_COUNT):
        ambient, load = sorted(runs[2 * index:2 * index + 2], key=lambda run: run['run'])
        pairs.append({
            'pair': index + 1,
            'ambient_p90_dbfs': ambient['frame_power_dbfs_p10_p50_p90_p99'][2],
            'load_p90_dbfs': load['frame_power_dbfs_p10_p50_p90_p99'][2],
            'delta_p90_db': load['frame_power_dbfs_p10_p50_p90_p99'][2] -
            ambient['frame_power_dbfs_p10_p50_p90_p99'][2],
            'exploratory_delta_p99_db': load['frame_power_dbfs_p10_p50_p90_p99'][3] -
            ambient['frame_power_dbfs_p10_p50_p90_p99'][3],
        })
    deltas = np.array([pair['delta_p90_db'] for pair in pairs])
    rtts = [rtt for run in runs for rtt in run.get('icmp_rtt_ms', ())]
    probability = randomization_probability(deltas, manifest['schedule'])
    pair_count = len(pairs)
    comparison = {
        'mode': 'REAL',
        'primary_metric': 'P90 integrated frame power relative to complex full scale, excluding DC and slice edges',
        'load_minus_ambient_mean_delta_p90_db': float(deltas.mean()),
        'load_minus_ambient_median_delta_p90_db': float(np.median(deltas)),
        'delta_p90_db_min_max': [float(deltas.min()), float(deltas.max())],
        'balanced_two_sided_randomization_p': probability,
        'experimental_periods': pair_count,
        'control_periods': pair_count,
        'pairs_with_increased_p90': int(np.count_nonzero(deltas > 0)),
        'pairs_with_decreased_p90': int(np.count_nonzero(deltas < 0)),
        'paired_effect_sample_stddev_db': float(deltas.std(ddof=1)),
        'total_icmp_packets_transmitted': sum(run.get('icmp_packets_transmitted', 0) for run in runs),
        'total_icmp_packets_received': sum(run.get('icmp_packets_received', 0) for run in runs),
        'native_icmp_rtt_ms_p50_p90': np.percentile(rtts, [50, 90]).tolist(),
        'total_complex_samples': len(runs) * SAMPLES,
        'total_nominal_sampled_duration_s': sum(run['sampled_duration_s'] for run in runs),
        'attribution': 'UNKNOWN',
        'calibrated_power_dbm': None,
        'snr_db': None,
        'channel_occupied_bandwidth_hz': None,
        'rf_event_latency_s': None,
        'limits': [
            'Only an interior slice of a nominal 80 MHz channel was analyzed.',
            'The ambient phase has no added ping; other networks and devices may transmit in either phase.',
            'Native ICMP RTT is independent evidence of controlled traffic, not RF event or detection latency.',
            'No packet decode, hardware time parity, calibrated dBm or isolated source-off noise reference.',
            'The driver exposes a nominal sample-index time axis; continuity is not independently verified.',
            'With six balanced pairs the minimum possible two-sided exact randomization p-value is 0.1.',
        ],
        'runs': runs,
        'pairs': pairs,
    }
    (output / 'comparison.json').write_text(json.dumps(comparison, indent=2) + '\n')
    with (output / 'pairs.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=pairs[0].keys())
        writer.writeheader()
        writer.writerows(pairs)

    import matplotlib
    matplotlib.use('Agg')
    from matplotlib import pyplot as plt
    fig, axis = plt.subplots(figsize=(7, 4), layout='constrained')
    for pair in pairs:
        axis.plot([0, 1], [pair['ambient_p90_dbfs'], pair['load_p90_dbfs']],
                  color='#37668c', alpha=.7, marker='o')
    axis.set_xticks([0, 1], ['Ambiant', 'ICMP vers la Freebox'])
    axis.set_ylabel('P90 du niveau par trame (dBFS relatifs)')
    axis.set_title('B200mini RX2 · tranche à 5 220 MHz · six paires')
    axis.grid(axis='y', alpha=.25)
    fig.savefig(output / 'paired-power.png', dpi=150)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--graph', type=Path)
    parser.add_argument('--interface', default='en0')
    parser.add_argument('--confirm-own-router', action='store_true')
    args = parser.parse_args()
    if args.graph:
        if not args.confirm_own_router:
            parser.error('Recording transmits ordinary ICMP via macOS and requires --confirm-own-router')
        record(args.graph.resolve(), args.output.resolve(), args.interface)
    else:
        analyze(args.output.resolve())


if __name__ == '__main__':
    main()

"""Offline comparison of round-robin, fixed mixed and quality-backoff RX policies.

Timing is summarized from a physical campaign. Event sequences and failures are
independent numerical references indexed by wall time, common to every policy.
No hardware is opened and the script makes no protocol or detection claim.
"""
import hashlib
import json
import random
import sys
from argparse import ArgumentParser
from bisect import bisect_right
from collections import defaultdict
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from b200mini_backend import (
    ADAPTIVE_OBSERVATION_BATCH,
    ADAPTIVE_RX_PROFILES,
    OBSERVATION_CHANNELS,
    observation_profile,
)

BASE, BLE, ML = ADAPTIVE_RX_PROFILES
CHANNELS = tuple(channel for channel, _ in OBSERVATION_CHANNELS)
SAMPLES = 262_144
LENGTH = 300.0
REPLICATES = 16
MINIMUM_OVERLAP = {BASE: 0.020, BLE: 0.005, ML: SAMPLES / ADAPTIVE_RX_PROFILES[ML][0]}
POLICIES = ('fixed_round_robin', 'fixed_mixed', 'backoff')
SCENARIOS = ('healthy_CONTROL', 'intermittent_fast_outages', 'unavailable_10M')


def percentile(values, proportion):
    order = sorted(values)
    if not order:
        return None
    between = (len(order) - 1) * proportion
    left = int(between)
    right = min(left + 1, len(order) - 1)
    return order[left] + (between - left) * (order[right] - order[left])


def references(scenario, seed):
    rng = random.Random(seed)
    outage = defaultdict(list)
    if scenario == 'intermittent_fast_outages':
        for profile in (BLE, ML):
            period, length = (25, 4) if profile == BLE else (45, 28)
            offset = rng.uniform(0, period)
            for start in range(-period, int(LENGTH), period):
                begin = start + offset + rng.uniform(-0.4, 0.4)
                outage[profile].append((begin, begin + length))
    elif scenario == 'unavailable_10M':
        outage[ML] = [(0.0, LENGTH)]
    elif scenario != 'healthy_CONTROL':
        raise ValueError(f'Unknown reference scenario {scenario}')
    events = []
    for profile in (BASE, BLE, ML):
        for channel in CHANNELS:
            for _ in range(60):
                start = rng.uniform(0.0, LENGTH - 1.0)
                duration = rng.uniform(.040, .250)
                events.append((profile, channel, start, start + duration))
    return dict(outage), events


def run(policy, timing, outages):
    if policy not in POLICIES:
        raise ValueError(f'Unknown policy {policy}')
    windows = []
    attempts = defaultdict(int)
    discarded = defaultdict(int)
    backoff = defaultdict(int)
    streak = defaultdict(int)
    baseline_fallbacks = 0
    elapsed = 0.0
    batch = 0
    last_end = 0.0
    gaps = []
    failed_seconds = 0.0

    while elapsed < LENGTH:
        elapsed += timing['batch_overhead_s']
        rate_profile = BASE
        last_channel = None
        disabled = {profile for profile, end in backoff.items() if batch < end}
        failures = set()
        successes = set()

        def attempt(profile, channel):
            nonlocal elapsed, rate_profile, last_channel, failed_seconds
            rate = ADAPTIVE_RX_PROFILES[profile][0]
            if profile != rate_profile:
                elapsed += timing['profile_switch_s']
                last_channel = None
                rate_profile = profile
            if channel != last_channel:
                elapsed += timing['tune_s']
                last_channel = channel
            start = elapsed
            if start >= LENGTH:
                return None
            duration = SAMPLES / rate
            end = start + duration
            attempts[profile] += 1
            invalid = any(start < outage_end and end > outage_start
                          for outage_start, outage_end in outages.get(profile, ()))
            elapsed = end + timing['window_overhead_s']
            if invalid:
                discarded[profile] += 1
                failed_seconds += max(0.0, min(LENGTH, end) - min(LENGTH, start))
                return None
            if end > LENGTH:
                return None
            return start, end

        for index in range(ADAPTIVE_OBSERVATION_BATCH):
            if elapsed >= LENGTH:
                break
            profile = observation_profile(index, policy != 'fixed_round_robin', disabled)
            channel = CHANNELS[index % len(CHANNELS)]
            if profile != BASE:
                channel = CHANNELS[(index // 15 + (2 if profile == ML else 0)) % len(CHANNELS)]

            received = attempt(profile, channel)
            if received is None and profile != BASE and elapsed < LENGTH:
                received = attempt(profile, channel)
            if received is None and profile != BASE and elapsed < LENGTH:
                failures.add(profile)
                if policy == 'backoff':
                    disabled.add(profile)
                    streak[profile] += 1
                    backoff[profile] = batch + 2 ** min(streak[profile], 3)
                profile = BASE
                baseline_fallbacks += 1
                # A fallback in the physical engine closes the streamer and reconfigures.
                rate_profile = ''
                received = attempt(BASE, channel)
            if received is not None:
                successes.add(profile)
                start, end = received
                gaps.append(start - last_end)
                last_end = end
                windows.append((profile, channel, start, end))

        for profile in successes - failures:
            streak.pop(profile, None)
            backoff.pop(profile, None)
        batch += 1

    gaps.append(LENGTH - last_end)
    return windows, {
        'invalid_attempts': sum(discarded.values()),
        'invalid_attempts_by_profile': dict(discarded),
        'attempts_by_profile': dict(attempts),
        'failed_rx_s': failed_seconds,
        'fallbacks': baseline_fallbacks,
        'gaps_over_1ms': sum(gap > 0.001 for gap in gaps),
        'gap_p95_ms': 1000 * percentile(gaps, 0.95),
        'gap_max_ms': 1000 * max(gaps),
    }


def evaluate(windows, events):
    by_channel = defaultdict(float)
    by_profile = defaultdict(float)
    span_eligible = defaultdict(list)
    for profile, channel, start, end in windows:
        by_channel[channel] += end - start
        by_profile[profile] += end - start
        span_eligible[(profile, channel)].append((start, end))
    ends = {key: [e for _, e in times] for key, times in span_eligible.items()}
    latencies = defaultdict(list)
    trials = defaultdict(int)
    for profile, channel, start, end in events:
        trials[profile] += 1
        key = profile, channel
        times = span_eligible.get(key, [])
        i = bisect_right(ends.get(key, []), start)
        threshold = MINIMUM_OVERLAP[profile]
        for left, right in times[i:]:
            if left >= end:
                break
            overlapped = max(left, start) + threshold
            if overlapped <= min(right, end) + 1e-12:
                latencies[profile].append((overlapped - start) * 1000)
                break
    return {
        'coverage_pct': 100 * sum(by_channel.values()) / LENGTH,
        'channel_coverage_pct': {ch: 100 * by_channel[ch] / LENGTH for ch in CHANNELS},
        # Rate * time is a nominal sampled-band exposure, not a passband measurement.
        'nominal_mhz_s': sum(by_profile[p] * ADAPTIVE_RX_PROFILES[p][0] / 1e6 for p in (BASE, BLE, ML)),
        'profile_dwell_s': {p: by_profile[p] for p in (BASE, BLE, ML)},
        'eligible_events': {p: {'available': len(latencies[p]), 'total': trials[p],
                                'latency_p50_ms': percentile(latencies[p], 0.5),
                                'latency_p95_ms': percentile(latencies[p], 0.95)}
                            for p in (BASE, BLE, ML)},
    }


def load_campaign(path):
    archive = path / 'receiver-archive.json'
    summary = path / 'endurance-summary.json'
    raw_archive = archive.read_bytes()
    raw_summary = summary.read_bytes()
    receipts = json.loads(raw_archive)
    stats = receipts['timings_s']
    capture = json.loads(raw_summary)
    rf, model = capture['rf'], capture['model']
    measured = {
        'scope': 'REAL_OBSERVATIONAL_UNCONTROLLED_SINGLE_CAMPAIGN',
        'summary_sha256': hashlib.sha256(raw_summary).hexdigest(),
        'receiver_archive_sha256': hashlib.sha256(raw_archive).hexdigest(),
        'duration_s': capture['duration_s'],
        'coverage_pct': 100 * capture['effective_time_fraction'],
        'window_counts': rf['profile_windows'],
        'channel_coverage_pct': {ch: 100 * value for ch, value in capture['latest_channel_coverage'].items()},
        'profile_dwell_s': rf['sampled_by_profile_s'],
        'model_completed': model['completed'],
        'model_superseded': model['superseded'],
        'model_status_polls': capture['model_status_polls'],
        'model_end_to_end_ms': model['end_to_end_ms'],
        'fast_discarded': rf['fast_bursts_discarded'],
        'fast_recoveries': rf['fast_recoveries'],
        'profile_errors': len(rf['profile_errors']),
        'error_groups': {p: sum(error['profile'] == p for error in rf['profile_errors']) for p in (BLE, ML)},
        'gap_s': receipts['window_gap_s'],
        'batch_timings_s': receipts['batch_timings_s'],
        'profile_change_total_s': rf['profile_changes_s'],
        'complete_batch_open_uhd_total_s': sum(batch['timings_s'].get('open_uhd_s', 0)
                                               for batch in receipts['batches']),
        'complete_batch_count': receipts['batch_count'],
    }
    # Median batch lifecycle values are summed and round-robin retunes use
    # their own timing. Global window-gap quantiles include those costs.
    timing = {
        'batch_overhead_s': sum(stage['median'] for stage in receipts['batch_timings_s'].values()),
        'profile_switch_s': rf['profile_changes_s'] / stats['profile_change_s']['n'],
        'tune_s': stats['tune_s']['median'],
        'window_overhead_s': max(0.0, receipts['window_gap_s']['median'] - stats['tune_s']['median']),
    }
    return measured, timing


def read_previous_campaign(path):
    raw = path.read_bytes()
    receipt = json.loads(raw)
    return {
        'scope': 'REAL_OBSERVATIONAL_UNCONTROLLED_SINGLE_CAMPAIGN',
        'summary_sha256': hashlib.sha256(raw).hexdigest(),
        'duration_s': receipt['duration_s'],
        'profile_window_counts': receipt['rf']['profile_windows'],
        'model_completed': receipt['model']['completed'],
        'model_superseded': receipt['model'].get('superseded'),
        'model_end_to_end_ms': receipt['model']['end_to_end_ms'],
        'coverage_pct': 100 * receipt['effective_time_fraction'],
    }


def compare(timing):
    results = {}
    deltas = {}
    for scenario in SCENARIOS:
        trials = []
        for seed in range(REPLICATES):
            outage, events = references(scenario, seed)
            trial = {}
            for policy in POLICIES:
                windows, symptoms = run(policy, timing, outage)
                trial[policy] = {**symptoms, **evaluate(windows, events)}
            trials.append(trial)
        results[scenario] = trials
        def metrics(result):
            return {
                'coverage_pct': result['coverage_pct'],
                'nominal_mhz_s': result['nominal_mhz_s'],
                'invalid_attempts': result['invalid_attempts'],
                'gap_p95_ms': result['gap_p95_ms'],
                'BLE_eligible_events': result['eligible_events'][BLE]['available'],
                'ML_eligible_events': result['eligible_events'][ML]['available'],
            }
        deltas[scenario] = {
            policy: {metric: median(metrics(trial[policy])[metric] for trial in trials)
                     for metric in metrics(trials[0][policy])}
            for policy in POLICIES
        }
        deltas[scenario]['backoff_minus_fixed_mixed'] = {
            metric: median(metrics(trial['backoff'])[metric] - metrics(trial['fixed_mixed'])[metric]
                           for trial in trials)
            for metric in metrics(trials[0]['backoff'])
        }
    return results, deltas


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--campaign', required=True, type=Path)
    parser.add_argument('--reference-summary', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    measured, model_timing = load_campaign(args.campaign)
    trials, aggregate = compare(model_timing)
    output = {
        'scope': 'NUMERICAL_COUNTERFACTUAL_WITH_MEASURED_TIMING_PARAMETERS',
        'physical_campaign': measured,
        'physical_reference': read_previous_campaign(args.reference_summary) if args.reference_summary else None,
        'timing_parameters_s': model_timing,
        'duration_s': LENGTH,
        'seeds': list(range(REPLICATES)),
        'windows_per_batch': ADAPTIVE_OBSERVATION_BATCH,
        'overlap_thresholds_s': MINIMUM_OVERLAP,
        'median_results': aggregate,
        'paired_trials_in_seed_order': trials,
        'limits': [
            'The same deterministic outage trajectories and annotated opportunities are used within each pair.',
            'Reference overlap indicates input availability only. It measures neither a BLE packet decode nor AI quality.',
            'Fast profiles fail by an exogenous wall-time model; real failures can depend on configuration or hardware history.',
            'Physical timing values describe successful received windows. Here invalid bursts cost their nominal receive duration.',
            'The fixed and backoff policies share the tested 90-window batch budget, profile plan and per-slot single retry.',
            'Profile and channel presence times are sequential and use nominal sampling bandwidth, not calibrated passbands.',
            'Clipping-triggered gain reduction and processing queue dynamics are out of scope.',
        ],
    }
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(output, indent=2, allow_nan=False) + '\n')


if __name__ == '__main__':
    main()

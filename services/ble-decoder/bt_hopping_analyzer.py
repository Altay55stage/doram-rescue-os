"""Bluetooth state classification and frequency-hopping analyzer.

Distinguishes BLE advertising (3 channels), BLE data/hopping (37 channels),
Bluetooth Classic (79 x 1 MHz channels), native discovery, and confirmed
connections. Never promotes a BLE advertisement or RF burst to CONNECTED.
"""
from __future__ import annotations

from collections import Counter
import math
import statistics

BLE_ADV_CHANNELS = {37: 2_402_000_000, 38: 2_426_000_000, 39: 2_480_000_000}
BLE_ALL_CHANNELS = {
    **{ch: (2404 + 2 * ch) * 1_000_000 for ch in range(0, 11)},
    **{ch: (2406 + 2 * ch) * 1_000_000 for ch in range(11, 37)},
    **BLE_ADV_CHANNELS,
}
CLASSIC_CHANNELS = {ch: (2402 + ch) * 1_000_000 for ch in range(79)}

VALID_STATES = (
    'RF_UNIDENTIFIED',
    'BLE_ADVERTISING',
    'NATIVE_DISCOVERY',
    'DEVICE_DETECTED',
    'CONNECTION_ESTABLISHING',
    'CONNECTION_CONFIRMED',
    'BLUETOOTH_CLASSIC',
    'BLE',
    'UNKNOWN',
)


def classify_bluetooth_state(*, crc_valid_adv=False, native_discovered=False,
                             hci_state=None, classic_inquiry=False,
                             rf_energy_only=False):
    """Conservative Bluetooth state machine; never invents CONNECTION_CONFIRMED."""
    if hci_state == 'CONNECTED_CONFIRMED':
        return {'state': 'CONNECTION_CONFIRMED', 'protocol': 'BLE_OR_CLASSIC', 'evidence_level': 'HCI_CONFIRMED'}
    if hci_state == 'CONNECTING':
        return {'state': 'CONNECTION_ESTABLISHING', 'protocol': 'BLE_OR_CLASSIC', 'evidence_level': 'HCI_EVENT'}
    if classic_inquiry:
        return {'state': 'BLUETOOTH_CLASSIC', 'protocol': 'CLASSIC', 'evidence_level': 'NATIVE_OR_HCI'}
    if crc_valid_adv:
        return {'state': 'BLE_ADVERTISING', 'protocol': 'BLE', 'evidence_level': 'CRC24_VALIDATED'}
    if native_discovered:
        return {'state': 'NATIVE_DISCOVERY', 'protocol': 'BLE', 'evidence_level': 'OS_STACK'}
    if rf_energy_only:
        return {'state': 'RF_UNIDENTIFIED', 'protocol': 'UNKNOWN', 'evidence_level': 'ENERGY_ONLY'}
    return {'state': 'UNKNOWN', 'protocol': 'UNKNOWN', 'evidence_level': 'INSUFFICIENT_DATA'}


def analyze_hopping(events, *, protocol='BLE', mode='REAL', observed_channels=None):
    """Describe channel observations without attributing a physical hop sequence.

    Each event: {'timestamp_s': float, 'frequency_hz': float, 'verified': bool}
    Verification denotes protocol evidence, not just energy near a channel.
    """
    if protocol not in ('BLE', 'CLASSIC'):
        raise ValueError('protocol must be BLE or CLASSIC')
    if mode not in ('REAL', 'REPLAY', 'PUBLIC_REFERENCE', 'SIMULATED'):
        raise ValueError('Explicit provenance mode required')
    channel_map = BLE_ALL_CHANNELS if protocol == 'BLE' else CLASSIC_CHANNELS
    freq_to_ch = {f: ch for ch, f in channel_map.items()}
    total_channels = len(channel_map)
    step_hz = 2_000_000 if protocol == 'BLE' else 1_000_000

    cleaned = []
    for ev in events:
        t = float(ev['timestamp_s'])
        f = float(ev['frequency_hz'])
        if not (math.isfinite(t) and math.isfinite(f)):
            continue
        nearest_f = min(freq_to_ch, key=lambda x: abs(x - f))
        ch = freq_to_ch[nearest_f] if abs(nearest_f - f) <= step_hz * 0.45 else None
        cleaned.append({'timestamp_s': t, 'frequency_hz': f, 'channel': ch,
                        'verified': ev.get('verified') is True})
    cleaned.sort(key=lambda e: e['timestamp_s'])

    if not cleaned:
        return {
            'status': 'NO_EVENTS', 'protocol': protocol, 'mode': mode,
            'total_protocol_channels': total_channels,
            'observed_channels': [], 'channel_coverage_fraction': 0.0,
            'transitions': 0, 'hop_rate_hz_estimate': None,
            'full_hopping_validated': False,
        }

    candidate_counts = Counter(e['channel'] for e in cleaned if e['channel'] is not None)
    ch_counts = Counter(e['channel'] for e in cleaned if e['verified'] and e['channel'] is not None)
    obs_ch = sorted(ch_counts)
    intervals_s = []
    for a, b in zip(cleaned, cleaned[1:]):
        if (a['verified'] and b['verified'] and a['channel'] is not None
                and b['channel'] is not None and a['channel'] != b['channel']
                and b['timestamp_s'] > a['timestamp_s']):
            intervals_s.append(b['timestamp_s'] - a['timestamp_s'])

    transitions = len(intervals_s)
    span_s = max(0.0, cleaned[-1]['timestamp_s'] - cleaned[0]['timestamp_s'])
    adv_only = protocol == 'BLE' and bool(obs_ch) and set(obs_ch).issubset(BLE_ADV_CHANNELS)
    monitored_set = (set(observed_channels) & channel_map.keys()) if observed_channels is not None else None
    monitored_cov = len(monitored_set) / total_channels if monitored_set is not None else None
    data_ch_observed = [ch for ch in obs_ch if ch not in BLE_ADV_CHANNELS] if protocol == 'BLE' else obs_ch

    # This metric verifies the historical numerical reference only. Neither
    # common emitter identity nor continuity is supplied by these RF events.
    numerical = mode == 'SIMULATED'
    full_validated = numerical and (
        (protocol == 'BLE' and len(data_ch_observed) >= 5 and transitions >= 10)
        or (protocol == 'CLASSIC' and len(obs_ch) >= 10 and transitions >= 20)
    )
    if not obs_ch:
        status = 'NO_VERIFIED_CHANNEL_EVENTS'
    elif adv_only:
        status = 'ADV_CHANNELS_ONLY'
    else:
        status = 'HOPPING_OBSERVED' if numerical else 'VERIFIED_CHANNEL_EVENTS'

    return {
        'status': status,
        'protocol': protocol,
        'protocol_scope': 'SUPPLIED_REFERENCE_CHANNEL_GRID',
        'mode': mode,
        'event_count': len(cleaned),
        'verified_event_count': sum(ch_counts.values()),
        'total_protocol_channels': total_channels,
        'channel_spacing_hz': step_hz,
        'observed_channels': obs_ch,
        'observed_channel_counts': {str(k): v for k, v in sorted(ch_counts.items())},
        'candidate_channel_counts': {str(k): v for k, v in sorted(candidate_counts.items())},
        'observed_frequencies_hz': sorted({channel_map[c] for c in obs_ch}),
        'channel_coverage_fraction': round(len(obs_ch) / total_channels, 4),
        'monitored_channel_coverage_fraction': round(monitored_cov, 4) if monitored_cov is not None else None,
        'time_span_s': round(span_s, 6),
        'transitions': transitions,
        'transition_scope': 'CONSECUTIVE_VERIFIED_EVENTS_NOT_SAME_LINK',
        'median_transition_interval_s': round(statistics.median(intervals_s), 6) if intervals_s else None,
        'min_transition_interval_s': round(min(intervals_s), 6) if intervals_s else None,
        'hop_rate_hz_estimate': round(transitions / span_s, 3) if numerical and not adv_only and span_s > 0 and transitions > 0 else None,
        'full_hopping_validated': bool(full_validated),
        'physical_hopping_validated': False,
        'uncertainty_note': (
            'Canaux publicitaires BLE uniquement (37/38/39) : insuffisant pour valider le hopping des canaux de données.'
            if adv_only else
            'Les événements ne permettent pas d’établir une séquence de sauts sur une même liaison.'
        ),
    }

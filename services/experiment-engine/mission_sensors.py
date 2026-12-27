"""Read-only, bounded sampling of the receivers already running in DORaM."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import time


def _timestamp(value):
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return stamp if stamp.tzinfo else None
    except (AttributeError, ValueError):
        return None


def read_radio(snapshot, receiver, started, wait_s=8):
    """Wait for a capture that began after the declared pose, using no radio writes."""
    earliest = _timestamp(started)
    deadline = time.monotonic() + wait_s
    while True:
        state = snapshot()
        latest = state.get('latest') or {}
        if receiver == 'usrp':
            candidates = []
            for channel in state.get('channels', []):
                begin = _timestamp(channel.get('source_created_utc'))
                end = _timestamp(channel.get('source_ended_utc'))
                if (channel.get('mode') == 'REAL' and channel.get('status') == 'MEASURED_RF_ENERGY'
                        and begin and end and earliest <= begin <= end):
                    candidates.append((end, channel))
            if candidates:
                _, channel = max(candidates, key=lambda pair: pair[0])
                rate, count = channel.get('sample_rate_sps'), channel.get('samples')
                latest = {
                    'captured_utc': channel['source_created_utc'],
                    'ended_utc': channel['source_ended_utc'],
                    'power_relative_db': channel.get('power_dbfs_rms'),
                    'receiver_sensor': 'USRP_B200MINI',
                    'samples': count,
                    'nominal_duration_s': count / rate if count is not None and rate else None,
                    'settings': {key: channel.get(key) for key in
                                 ('frequency_hz', 'sample_rate_sps', 'gain_db', 'antenna_port')}
                                | {'rf_bandwidth_hz': channel.get('bandwidth_hz')},
                    'quality': channel.get('quality'),
                    'lo_locked': channel.get('lo_locked'),
                    'raw_iq_retention': 'NOT_RETAINED_BY_MONITOR',
                }
        captured = _timestamp(latest.get('captured_utc'))
        failed = state.get('status') in ('ERROR', 'ERROR_RETRYING', 'STOPPED', 'STOPPING')
        accepted = (not failed and captured and captured >= earliest and
                    (receiver == 'usrp' or state.get('stale') is False))
        if accepted or failed or time.monotonic() >= deadline:
            return {
                'mode': 'REAL', 'latest': latest, 'stale': not accepted,
                'measurement_started_utc': started,
                'receiver_sensor': 'USRP_B200MINI' if receiver == 'usrp' else 'PLUTO_SDR',
                'status': 'MEASURED_RF_ENERGY' if accepted else state.get('status'),
                'last_error': state.get('last_error') or (
                    None if accepted else 'Aucune acquisition commencée à cette position pendant la fenêtre.'),
            }
        time.sleep(min(0.25, max(0, deadline - time.monotonic())))


def acquire(readers):
    """Run independent adapters concurrently and retain failures per sensor."""
    values, failures = {}, {}
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix='doram-mission') as pool:
        pending = {name: pool.submit(reader) for name, reader in readers.items()}
        for name, future in pending.items():
            try:
                values[name] = future.result()
            except Exception as error:
                failures[name] = {'status': 'ERROR', 'error': str(error)[:1000]}
    return values, failures

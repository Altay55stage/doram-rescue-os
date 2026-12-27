"""Map comparison with synthetic inputs; no claim of RF validation."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/experiment-engine'))
from map_warm_cold import map_warm_cold


NOW = datetime(2026, 12, 16, tzinfo=timezone.utc)
WIFI = 'wifi:12:34:56:78:90:ab'


def observation(index, distance, *, power=-65, source_id=WIFI, **fields):
    return {
        'mode': 'REAL', 'sensor': 'WIFI', 'source_kind': 'WIFI_ACCESS_POINT',
        'source_id': source_id, 'id': str(index), 'purpose': 'VALIDATION',
        'association': 'EXACT_RADIO_IDENTITY', 'evidence_sha256': str(index),
        'frequency_hz': 5220e6, 'channel': 44, 'configuration_key': 'CoreWLAN',
        'position': {'x_m': distance, 'y_m': 0, 'accuracy_m': 1},
        'power_db': power, 'scatter_db': 1, 'power_unit': 'dBm',
        'captured_utc': (NOW + timedelta(seconds=index)).isoformat(),
        'quality': {'eligible': True},
    } | fields


def guide(*rows, mode='REAL', audit=None):
    return map_warm_cold({'mode': mode, 'events': rows, 'audit': audit or []}, now=NOW.timestamp() + 10)


class MapWarmCold(unittest.TestCase):
    def test_stronger_weaker_and_axis_change(self):
        source = guide(observation(1, 0), observation(2, 2, power=-60),
                       observation(3, 4, power=-66), observation(4, 2, power=-60))['sources'][0]
        self.assertEqual([p['tone'] for p in source['points']], ['NEUTRAL', 'HOT', 'COLD', 'HOT'])
        self.assertEqual([p['direction'] for p in source['points']], [None, 'CONTINUE', 'RETURN', 'SWITCH_AXIS'])
        self.assertEqual(source['points'][2]['comparison']['change_db'], -6)

    def test_small_changes_and_overlapping_positions_do_not_guide(self):
        points = guide(observation(1, 0), observation(2, 2, power=-63),
                       observation(3, 2.5, power=-45))['sources'][0]['points']
        self.assertEqual(points[1]['tone'], 'TEPID')
        self.assertTrue(all(p['direction'] is None for p in points))

    def test_roaming_and_configuration_changes_do_not_bridge(self):
        other = 'wifi:12:34:56:78:90:ad'
        sources = guide(observation(1, 0), observation(2, 2, source_id=other),
                        observation(3, 4, source_id=WIFI, power=-48),
                        observation(4, 6, configuration_key='new', power=-45))['sources']
        self.assertEqual([p['id'] for p in sources[0]['points']], ['4'])
        self.assertFalse(sources[1]['current'])
        self.assertIsNone(sources[0]['points'][0]['direction'])

    def test_stale_bad_freshness_or_unattributed_current_source_is_refused(self):
        out = guide(observation(-150, 0), observation(1, 2), observation(2, 4, source_id=None, association='UNKNOWN'))
        self.assertFalse(out['sources'][0]['current'])
        self.assertEqual(out['unattributed'], 1)
        out = guide(observation(1, 2), audit=[{'action': 'COLLECT', 'modules': ['WIFI'],
                                             'sensor_states': {'WIFI': {'status': 'DISCONNECTED'}}}])
        self.assertFalse(out['sources'][0]['current'])
        self.assertEqual(guide(observation(-150, 2))['sources'][0]['points'], [])

    def test_sdr_requires_attribution_dc_clearance_and_same_gain_and_antenna(self):
        def sdr(i, key):
            return observation(i, i * 2, source_id='lab:beacon', power=-65 + 6*i,
                               source_kind='CALIBRATED_LAB_BEACON', sensor='USRP_B200MINI',
                               settings={'gain_mode': 'manual', 'gain_db': key, 'antenna_port': 'RX2'},
                               antenna={'profile_id': 'reference', 'pattern': 'OMNIDIRECTIONAL', 'physically_confirmed': True},
                               power_unit='dBFS', source_attribution={'verified': True},
                               quality={'eligible': True, 'source_clear_of_dc': i != 4})
        source = guide(sdr(1, 18), sdr(2, 18), sdr(3, 20), sdr(4, 20))['sources'][0]
        self.assertEqual([p['id'] for p in source['points']], ['3'])
        self.assertFalse(source['current'])
        self.assertEqual(guide(sdr(1, 18), sdr(2, 18))['sources'][0]['points'][-1]['tone'], 'HOT')

    def test_archive_comparison_uses_capture_interval_and_explicit_replay_mode(self):
        rows = [observation(-2000, 0, mode='REPLAY'), observation(-1990, 2, mode='REPLAY', power=-55)]
        result = guide(*rows, mode='REPLAY')
        self.assertEqual(result['mode'], 'REPLAY')
        self.assertEqual(result['sources'][0]['points'][-1]['tone'], 'HOT')
        rows.append(observation(-1800, 4, mode='REPLAY', power=-59))
        self.assertEqual(len(guide(*rows, mode='REPLAY')['sources'][0]['points']), 1)

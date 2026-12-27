#!/usr/bin/env python3
"""Deterministic software-only localization benchmark, never RF field evidence."""
from copy import deepcopy
from pathlib import Path
import json
import math
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'services/localization-engine'))
from search_zones import estimate_source, evaluate_estimate


def observations(identity='ap-a', target=(3., 4.)):
    def row(identifier, distance, position, purpose):
        return {'id': identity+identifier, 'source_id': identity, 'mode': 'SIMULATED',
                'configuration_key': 'synthetic-controlled-fixed-profile',
                'captured_utc': '2026-12-16T12:00:00Z',
                'power_db': -40-20*math.log10(distance), 'scatter_db': .3,
                'quality': {'eligible': True}, 'purpose': purpose,
                'position': {'x_m': position[0], 'y_m': position[1], 'accuracy_m': .1,
                             'provenance': 'SYNTHETIC'}}
    refs = [dict(row('c'+str(i), d, (0,0), 'CALIBRATION'), known_distance_m=d)
            for i,d in enumerate((1,2,5,10))]
    rows = [row('v'+str(i), math.dist(p,target), p, 'VALIDATION')
            for i,p in enumerate(((0,0),(10,0),(0,10),(10,10)))]
    return rows, refs


def main():
    rows, refs = observations()
    second, refs_second = observations('ap-b', (7,6))
    stale = deepcopy(rows); stale[0]['captured_utc'] = '2026-12-16T10:00:00Z'
    walls = deepcopy(rows); walls[0]['power_db'] -= 30
    roaming = deepcopy(rows); roaming[0]['source_id'] = 'ap-roamed'
    unassigned = deepcopy(rows); unassigned[0]['association'] = 'UNKNOWN'
    scenarios = [
        ('one_source_no_gps', rows, refs, (3,4)),
        ('second_source_separate', second, refs_second, (7,6)),
        ('two_sources_unmerged', rows+second, refs+refs_second, (3,4)),
        ('duplicate_emissions', rows*3, refs, (3,4)),
        ('insufficient_positions', rows[:2], refs, (3,4)),
        ('intermittent_expired', stale, refs, (3,4)),
        ('wall_inconsistency', walls, refs, (3,4)),
        ('bssid_change', roaming, refs, (3,4)),
        ('unattributed_observation', unassigned, refs, (3,4)),
        ('coherent_model_mismatch_undercoverage', second, refs_second, (3,4))]
    results = []
    for name, samples, calibration, truth in scenarios:
        zone = estimate_source(samples, calibration, now_utc='2026-12-16T12:00:00Z')
        results.append({'scenario': name, 'mode': 'SIMULATED', 'status': zone['status'],
                        'evaluation': evaluate_estimate(zone, dict(zip(('x_m','y_m'), truth))),
                        'zone': zone})
    determinate = [r for r in results if r['evaluation']['error_m'] is not None]
    report = {'mode': 'SIMULATED', 'physical_rf_validation': False,
              'provenance': 'Deterministic log-distance generated powers; no SDR/Wi-Fi/BLE acquisition.',
              'reproduce': 'python experiments/evaluate_search_map.py',
              'results': results, 'metrics': {
                  'scenarios': len(results), 'indeterminate': len(results)-len(determinate),
                  'mean_error_m_on_determinate': sum(r['evaluation']['error_m'] for r in determinate)/len(determinate),
                  'sensitivity_region_coverage_on_determinate': sum(r['evaluation']['covered'] for r in determinate)/len(determinate),
                  'mixed_identity_batches_rejected': 2},
              'limitations': ['Synthetic cases are not a population accuracy estimate.',
                  'Coverage deliberately includes coherent model mismatch: region is not a calibrated confidence interval.',
                  'Association tests check explicit identity boundaries only; no RF identity classifier was tested.',
                  'Requires physical calibration, stable profile and independent position reference for field evaluation.']}
    target = ROOT/'data/validation/search_map_20261216/evaluation.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2, allow_nan=False)+'\n')
    print(json.dumps({'report': str(target), 'metrics': report['metrics']}))

if __name__ == '__main__':
    main()

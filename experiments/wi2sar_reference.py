#!/usr/bin/env python3
"""Reproduce the official Wi2SAR one-angle fixture on CPU; no radio access."""
import hashlib
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'packages/shared'))
from vendor.wi2sar_reference.data_processing import (
    load_layout, load_signals, construct_beam_pattern, read_measured_rssi_from_file,
)
from vendor.wi2sar_reference.estimator import estimate_direction


def angular_error_deg(predicted, truth):
    az, el = map(math.radians, predicted)
    ta, te = map(math.radians, truth)
    cosine = math.sin(el)*math.sin(te) + math.cos(el)*math.cos(te)*math.cos(az-ta)
    return math.degrees(math.acos(max(-1., min(1., cosine))))


def replay(root=ROOT):
    data = root / 'data/research/wi2sar'
    vendor = root / 'packages/shared/vendor/wi2sar_reference'
    provenance = json.loads((vendor / 'PROVENANCE.json').read_text())
    for name, metadata in provenance['fixtures'].items():
        if hashlib.sha256((data/name).read_bytes()).hexdigest() != metadata['sha256']:
            raise ValueError(f'Wi2SAR fixture integrity mismatch: {name}')
    layout = load_layout(str(data/'layout.yaml'))
    dataset, calibration, calibration_layout = load_signals(str(data/'sheet.tsv'), layout)
    beam = construct_beam_pattern(dataset, calibration_layout, calibration, calibration=True)
    measurements, measured_layout = read_measured_rssi_from_file(str(data/'test.tsv'), layout)
    rows = []
    for truth, rssi in measurements:
        # Truth is evaluated after inference; it is not an estimator argument.
        prediction = estimate_direction(measured_layout, rssi, beam.interpolated_beam_pattern)
        gt = [float(truth.azimuth), float(truth.elevation)] if truth is not None else None
        error = angular_error_deg([prediction['azimuth_deg'], prediction['elevation_deg']], gt) if gt else None
        rows.append({'prediction': prediction, 'truth_azimuth_elevation_deg': gt,
                     'angular_error_deg': error, 'tagged_measurements': len(rssi)})
    return {'mode':'REPLAY', 'source':'OFFICIAL_WI2SAR_ARTIFACT_FIXTURE',
            'created_utc':datetime.now(timezone.utc).isoformat(), 'provenance':provenance,
            'results':rows, 'pluto_validated':False, 'distance_estimated':False,
            'limitation':'Single official test direction, not independent DORaM field validation; no scalar-RSS AoA or person inference.',
            'spies_comparison':{'status':'NOT_COMPARABLE_DATA',
                'reason':'Fixture contains antenna-frame RSS vectors, not a time-ordered receiver trajectory with positions. No invented warm/cold score.'}}


if __name__ == '__main__':
    report = replay()
    output = ROOT/'data/research/wi2sar/replay-report.json'
    output.write_text(json.dumps(report,indent=2,allow_nan=False)+'\n')
    print(json.dumps({'report':str(output),'results':report['results'],'mode':'REPLAY'},indent=2))

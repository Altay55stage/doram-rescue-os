"""Reproduce BLE decoding from an archived Pluto capture tree; never opens RF."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/ble-decoder'))
from pluto_ble import decode_capture


def source_provenance(metadata, capture):
    source_path = metadata.with_name('capture.json')
    raw = source_path.read_bytes()
    if len(raw) > 65536:
        raise ValueError('Bounded original capture record required')
    record = json.loads(raw)
    iq_sha = record.get('iq_sha256')
    if (record.get('mode') != 'real_rx'
            or not isinstance(iq_sha, str) or len(iq_sha) != 64
            or any(c not in '0123456789abcdef' for c in iq_sha)
            or iq_sha != capture.get('iq_sha256')
            or record.get('sample_count') != capture.get('sample_count')
            or record.get('started_utc') != capture.get('captured_utc')
            or record.get('settings_check', {}).get('stable') is not True):
        raise ValueError('Matching original real_rx capture provenance required')
    settings = capture.get('settings', {})
    readback = record['device_readback']
    for key in ('frequency_hz', 'sample_rate_sps', 'rf_bandwidth_hz'):
        if float(settings[key]) != float(readback[key]):
            raise ValueError('Archive analysis/readback settings mismatch')
    if (settings.get('gain_mode') != readback.get('gain_mode')
            or float(settings['gain_db']) != float(str(readback['gain']).split()[0])):
        raise ValueError('Archive analysis/readback gain mismatch')
    return hashlib.sha256(raw).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True,
                        help='Archive root containing data/pluto/capture-*/analysis.json and iq.npy')
    parser.add_argument('--output', type=Path, required=True, help='New evidence directory')
    args = parser.parse_args()
    archive = args.archive.resolve()
    captures = sorted((archive / 'data/pluto').glob('capture-*/analysis.json'))
    if not captures or len(captures) > 20:
        parser.error('Expected 1..20 archived capture folders')
    args.output.mkdir(parents=True, exist_ok=False)
    summary = []
    for metadata in captures:
        capture = json.loads(metadata.read_text())
        record_sha = source_provenance(metadata, capture)
        capture['iq_path'] = str(metadata.with_name('iq.npy').relative_to(archive))
        # Existing adapter enforces original SHA, sample count, numeric validity,
        # coverage and a bounded offline decoder process before accepting output.
        result = decode_capture(capture, archive)
        result.update(mode='REPLAY', original_acquisition_mode='REAL',
                      source_capture_record_sha256=record_sha,
                      validation_scope='OFFLINE_REANALYSIS_OF_ARCHIVED_REAL_IQ')
        target = args.output / (metadata.parent.name + '-ble-replay.json')
        target.write_text(json.dumps(result, indent=2, allow_nan=False))
        summary.append({key: result.get(key) for key in
                        ('source_capture_id', 'source_iq_sha256', 'decoded_crc_packets', 'status')})
    record = {'mode': 'REPLAY', 'original_acquisition_mode': 'REAL',
              'radio_opened': False, 'results': summary,
              'limits': ['CRC-valid advertising does not establish a known laboratory source, '
                         'connected state, device identity, distance or human presence.']}
    (args.output / 'summary.json').write_text(json.dumps(record, indent=2))
    print(json.dumps(record, indent=2))


if __name__ == '__main__':
    main()

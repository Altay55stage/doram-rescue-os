"""Finite B200mini reference trials with the existing receive-only UHD helpers."""

import argparse
from dataclasses import replace
import fcntl
import json
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'services/sdr-engine'), str(ROOT / 'services/signal-processing')]

from b200mini_backend import (HARDWARE_LOCK, OBSERVATION_CHANNELS, SERIAL, RxConfig,
                              archive_capture, detect, receive_burst, rx_stream, utc, write_receipt)
from controlled_ble_test import event

import uhd

BEACON = ROOT / 'experiments/.build/DORaMTestBeacon.app/Contents/MacOS/DORaMTestBeacon'
MARKER = 'AC883FF8-E4E0-4F05-92ED-F77175A77329'


def configure(device, center, rate):
    device.set_rx_rate(rate, 0)
    device.set_rx_freq(uhd.types.TuneRequest(center), 0)
    deadline = time.monotonic() + 1
    while not device.get_rx_sensor('lo_locked', 0).to_bool():
        if time.monotonic() >= deadline:
            raise TimeoutError('RX LO did not lock')
        time.sleep(.025)
    settings = {'sample_rate_sps': device.get_rx_rate(0), 'frequency_hz': device.get_rx_freq(0),
                'gain_db': device.get_rx_gain(0), 'antenna_port': device.get_rx_antenna(0),
                'rf_bandwidth_hz': device.get_rx_bandwidth(0), 'gain_mode': 'manual'}
    if (settings['antenna_port'] != 'RX2' or settings['sample_rate_sps'] != rate
            or abs(settings['frequency_hz'] - center) > 100 or settings['gain_db'] != 25):
        raise RuntimeError(f'Unexpected RF readback: {settings}')
    return settings


def record(output, count, stream, settings, identity, scope):
    output.mkdir()
    receipt = {'mode': 'REAL', 'backend': 'UHD', 'receive_only': True, 'scope': scope,
               'started_utc': utc(), 'timings_s': {}, 'settings': settings, **identity}
    try:
        started = time.monotonic()
        iq = receive_burst(replace(RxConfig(), count=count), stream, uhd, settings['sample_rate_sps'], receipt)
        receipt['timings_s']['rx_s'] = time.monotonic() - started
        receipt['rx_started_utc'] = receipt['captured_utc']
        receipt['rx_continuity_verified'] = receipt['continuity_verified']
        if not receipt['continuity_verified']:
            raise RuntimeError('RX timestamps missing')
        archive_capture(output, receipt, iq, settings)
        receipt['status'] = 'COMPLETE'
    except Exception as error:
        receipt.update(status='FAILED', error=str(error))
        raise
    finally:
        write_receipt(output, receipt)
    print(scope, output.name, receipt['sample_count'], settings['sample_rate_sps'], flush=True)
    return receipt


def wifi(device, identity, output, center, rates):
    complete = []
    # Stop on the first failure. 16 MS/s of sc16 already exceeds the USB 2
    # raw line rate, before protocol overhead, so it is excluded from USB2.
    for rate in rates:
        settings = configure(device, center, rate)
        stream = rx_stream(device, uhd)
        try:
            long_count = min(rate // 2, 4_194_304)
            record(output / f'usb-{rate}', long_count, stream, settings, identity, 'RF_TRANSPORT')
            record(output / f'model-{rate}', 262144, stream, settings, identity, 'RF_AMBIENT_REFERENCE_INPUT')
            complete.append(rate)
        except (RuntimeError, ValueError, TimeoutError) as error:
            print(f'RATE_TRIAL_STOP {rate} {error}', flush=True)
            break
        finally:
            del stream
    (output / 'transport-rates.json').write_text(json.dumps({'rates_completed_sps': complete,
        'transport_stream_format': 'sc16', 'target_duration_s_per_rate': .5,
        'max_samples_per_capture': 4_194_304}) + '\n')
    if not complete:
        raise RuntimeError('No complete transport trial')


def ble(device, identity, output, channels):
    # This dedicated test advertises the user's own Mac through CoreBluetooth.
    # SDR remains RX and the test stops on EOF, error or a hard process deadline.
    receipts, phases = [], []
    run_id = uuid4().hex[:12]
    with (output / 'beacon-stderr.log').open('w') as err:
        process = subprocess.Popen([str(BEACON), '--run-controlled-source'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, text=True, bufsize=1)
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                event(process, selector, 'ready', timeout=15)
                for number, state in enumerate(('off', 'on', 'off', 'on'), 1):
                    process.stdin.write(state + '\n')
                    process.stdin.flush()
                    ack = event(process, selector, state)
                    time.sleep(1)
                    phase = {'state': state.upper(), 'start_utc': utc(), 'ack': ack}
                    phases.append(phase)
                    for channel, center in channels:
                        settings = configure(device, center, 4_000_000)
                        stream = rx_stream(device, uhd)
                        try:
                            for index in range(2):
                                folder = ROOT / 'data/b200mini' / f'lab-ble-{run_id}-{number}-{channel}-{index}'
                                record(folder, 2_000_000, stream, settings, identity, 'CONTROLLED_BLE_BEACON')
                                receipts.append(str((folder / 'capture.json').relative_to(ROOT)))
                        finally:
                            del stream
                    phase['end_utc'] = utc()
        finally:
            process.stdin.close()  # Swift helper stops advertising on EOF.
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            (output / 'beacon-manifest.json').write_text(json.dumps({
                'lab_service_uuid': MARKER, 'authorized_lab_beacon': True, 'phases': phases,
                'capture_receipts': receipts, 'reference': 'LOCAL_COREBLUETOOTH_ADVERTISING_ACK'}, indent=2) + '\n')
    if process.returncode:
        raise RuntimeError(f'Beacon process exited with status {process.returncode}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trial', choices=('wifi', 'ble'))
    parser.add_argument('output', type=Path)
    parser.add_argument('--center-hz', type=int, default=5_220_000_000)
    parser.add_argument('--rates', nargs='+', type=int, choices=(4_000_000, 8_000_000, 10_000_000, 12_000_000),
                        default=(4_000_000, 8_000_000, 10_000_000, 12_000_000))
    parser.add_argument('--reverse-channels', action='store_true')
    args = parser.parse_args()
    if list(args.rates) != sorted(set(args.rates)):
        parser.error('Request distinct rates in ascending order')
    args.output.mkdir()
    signal.alarm(90)
    with HARDWARE_LOCK.open('a+b') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identity = detect(uhd, usb_bootstrap=True)
        device = uhd.usrp.MultiUSRP(f'type=b200,serial={SERIAL}')
        try:
            device.set_rx_antenna('RX2', 0)
            device.set_rx_gain(25, 0)
            if args.trial == 'wifi':
                wifi(device, identity, args.output, args.center_hz, args.rates)
            else:
                channels = OBSERVATION_CHANNELS[::-1] if args.reverse_channels else OBSERVATION_CHANNELS
                ble(device, identity, args.output, channels)
        finally:
            del device


if __name__ == '__main__':
    main()

"""One explicit Pluto IIO buffer, with timestamped stages and no RF writes."""
import argparse
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import re
from pathlib import Path
import subprocess
import sys
import time

import numpy as np

from pluto_pyadi_probe import load_iio
from acquisition_quality import compare_readbacks, delivery_quality

SAMPLES = 65536
NETWORK_DEVICES = {'ad9361-phy', 'xadc', 'cf-ad9361-dds-core-lpc', 'cf-ad9361-lpc'}


def utc():
    return datetime.now(timezone.utc).isoformat()


def usb_state():
    cmd = ['/usr/sbin/ioreg', '-p', 'IOUSB', '-w0'] if sys.platform == 'darwin' else ['lsusb']
    try:
        lines = subprocess.check_output(cmd, timeout=3, text=True).splitlines()
    except (OSError, subprocess.SubprocessError) as error:
        return {'status': 'UNKNOWN', 'error': str(error)}
    matches = [line.strip() for line in lines if 'pluto' in line.lower() or '0456:b673' in line.lower()]
    identities = [match.group(1) for line in matches
                  if (match := re.search(r'\bid (0x[0-9a-f]+)', line, re.I))]
    return {'status': 'PRESENT' if matches else 'ABSENT', 'devices': matches, 'registry_ids': identities}


def network_route(uri, expected_interface=None):
    """Verify that the explicitly configured IPv4 target uses the expected link."""
    host = str(ipaddress.IPv4Address(uri.removeprefix('ip:')))
    if sys.platform == 'darwin':
        command = ['/sbin/route', '-n', 'get', host]
        pattern = r'^\s*interface:\s+(\S+)'
    else:
        command = ['ip', '-4', 'route', 'get', host]
        pattern = r'\bdev\s+(\S+)'
    route = subprocess.check_output(command, timeout=1, text=True, stderr=subprocess.STDOUT)
    match = re.search(pattern, route, re.M)
    if not match or (expected_interface and match[1] != expected_interface):
        raise RuntimeError(f'Route IIO absente ou hors de l’interface attendue {expected_interface or "locale"}')
    return {'address': host, 'interface': match[1]}


def readback(phy):
    rx = phy.find_channel('voltage0', False)
    lo = phy.find_channel('altvoltage0', True)
    return {
        'frequency_hz': lo.attrs['frequency'].value,
        'sample_rate_sps': rx.attrs['sampling_frequency'].value,
        'rf_bandwidth_hz': rx.attrs['rf_bandwidth'].value,
        'gain_mode': rx.attrs['gain_control_mode'].value,
        'gain': rx.attrs['hardwaregain'].value,
    }


def assert_usb_link(before, observed):
    if observed['status'] != 'PRESENT':
        raise RuntimeError('Présence USB non confirmée')
    if before.get('registry_ids') and before['registry_ids'] != observed.get('registry_ids'):
        raise RuntimeError('Identité USB modifiée pendant l’opération')


def run(folder, capture=False, *, uri='usb:', interface=None, loader=load_iio, inventory=usb_state,
        route=network_route):
    path = folder / 'stages.jsonl'

    def log(stage, **fields):
        with path.open('a') as output:
            output.write(json.dumps({'utc': utc(), 'stage': stage, **fields}) + '\n')

    before_usb = inventory()
    log('USB_BEFORE', usb=before_usb)
    ctx = phy = adc = channels = buffer = None
    network = uri.startswith('ip:')
    result = {'mode': 'REAL', 'operation': 'CAPTURE' if capture else 'DIAGNOSTIC',
              'transport': 'IP' if network else 'USB', 'configured_uri': uri, 'usb_before': before_usb}
    status = 1
    try:
        assert_usb_link(before_usb, before_usb)
        if network:
            result['network_before'] = route(uri, interface)
            log('NETWORK_BEFORE', **result['network_before'])
        elif uri != 'usb:':
            raise ValueError('Transport Pluto : usb: ou ip: avec une adresse IPv4 explicite')
        iio = loader()
        log('LIBRARY_LOADED', version=list(iio.version))
        selected = uri
        if not network:
            uris = [item for item in iio.scan_contexts() if item.startswith('usb:')]
            log('IIO_DISCOVERED', uris=uris)
            if len(uris) != 1:
                raise RuntimeError('Un seul contexte USB IIO est requis')
            selected = uris[0]
        result['uri'] = selected
        ctx = iio.Context(selected)
        ctx.set_timeout(2500)
        devices = [device.name or device.id for device in ctx.devices] if network else None
        log('CONTEXT_OPENED', uri=selected, devices=len(ctx.devices), device_names=devices)
        result.update(device_count=len(ctx.devices), device_names=devices)
        if network and (set(devices) != NETWORK_DEVICES or len(devices) != len(NETWORK_DEVICES)):
            raise RuntimeError(f'Contexte IIO réseau différent de la Pluto attendue : {devices}')
        phy = ctx.find_device('ad9361-phy')
        adc = ctx.find_device('cf-ad9361-lpc')
        if phy is None or adc is None:
            raise RuntimeError('Périphériques RX Pluto absents du contexte IIO')
        before = readback(phy)
        log('RF_BEFORE', settings=before)
        result['device_readback'] = before
        if capture:
            if network and (float(before['frequency_hz']), float(before['sample_rate_sps']),
                            float(before['rf_bandwidth_hz']), before['gain_mode']) != (
                                2400000000, 30720000, 18000000, 'slow_attack'):
                raise RuntimeError('Le profil RF relu diffère du profil réseau autorisé')
            channels = [adc.find_channel(name, False) for name in ('voltage0', 'voltage1')]
            if any(channel is None for channel in channels):
                raise RuntimeError('Canaux I/Q absents')
            formats = [{key: getattr(channel.data_format, key) for key in
                        ('bits', 'length', 'shift', 'is_be', 'is_signed')} for channel in channels]
            if (formats[0] != formats[1] or not formats[0]['is_signed']
                    or formats[0]['length'] != 16 or not 2 <= formats[0]['bits'] <= 16):
                raise RuntimeError(f'Format ADC incompatible : {formats}')
            for channel in channels:
                channel.enabled = True
            del channel
            if network:
                assert_usb_link(before_usb, inventory())
                route(uri, result['network_before']['interface'])
            adc.set_kernel_buffers_count(1)
            log('BUFFER_REQUESTED', samples=SAMPLES, sample_size_bytes=adc.sample_size)
            buffer = iio.Buffer(adc, SAMPLES, False)
            log('BUFFER_CREATED', bytes=len(buffer))
            started_utc, started = utc(), time.monotonic()
            # pylibiio.Buffer.refill discards the returned byte count. Use the
            # same binding to retain it and reject partial deliveries.
            received_bytes = iio._buffer_refill(buffer._buffer)
            elapsed = time.monotonic() - started
            result.update(started_utc=started_utc, wall_time_s=elapsed, transferred_bytes=received_bytes)
            log('BUFFER_REFILLED', bytes=received_bytes, wall_s=elapsed)
            if received_bytes != len(buffer):
                raise RuntimeError(f'Transfert partiel : {received_bytes} / {len(buffer)} octets')
            i, q = (np.frombuffer(ch.read(buffer), dtype=np.int16) for ch in channels)
            if i.size != SAMPLES or q.size != SAMPLES:
                raise RuntimeError(f'Livraison I/Q incomplète : I={i.size}, Q={q.size}')
            values = (i.astype(np.float32) + 1j * q.astype(np.float32)) / (2 ** (formats[0]['bits'] - 1))
            if not np.any(values):
                raise RuntimeError('Tampon I/Q entièrement nul')
            buffer = None
            log('BUFFER_RELEASED')
            np.save(folder / 'iq.npy', values.astype(np.complex64), allow_pickle=False)
            sha = hashlib.sha256((folder / 'iq.npy').read_bytes()).hexdigest()
            log('IQ_SAVED', samples=SAMPLES, sha256=sha)
            result.update(mode='real_rx', sample_count=SAMPLES, started_utc=started_utc,
                          wall_time_s=elapsed, transferred_bytes=received_bytes, sample_format=formats,
                          iq_sha256=sha, delivery_quality=delivery_quality(SAMPLES, SAMPLES),
                          nominal_sample_duration_s=SAMPLES/float(before['sample_rate_sps']))
            if network:
                assert_usb_link(before_usb, inventory())
            after = readback(phy)
            log('RF_AFTER', settings=after)
            result.update(device_readback_after=after, settings_check=compare_readbacks(before, after))
            if not result['settings_check']['stable']:
                raise RuntimeError('Paramètres RF instables entre les deux lectures')
        status = 0
    except Exception as error:
        result.update(error=str(error), error_type=type(error).__name__)
        log('ERROR', error=str(error), error_type=type(error).__name__)
    finally:
        buffer = channels = adc = phy = ctx = None
        log('IIO_RELEASED')
        result['usb_after'] = inventory()
        log('USB_AFTER', usb=result['usb_after'])
        try:
            assert_usb_link(before_usb, result['usb_after'])
        except RuntimeError as error:
            result.setdefault('error', str(error))
            status = 1
        if network and status == 0:
            try:
                result['network_after'] = route(uri, result['network_before']['interface'])
                log('NETWORK_AFTER', **result['network_after'])
            except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
                result.update(error=str(error), error_type=type(error).__name__)
                log('ERROR', error=str(error), error_type=type(error).__name__)
                status = 1
        result.update(status='FAILED' if status else 'COMPLETE', ended_utc=utc())
        pending = folder / 'capture.part'
        pending.write_text(json.dumps(result, indent=2, allow_nan=False))
        pending.replace(folder / 'capture.json')
    return status


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--capture', action='store_true')
    parser.add_argument('--uri', default='usb:')
    parser.add_argument('--interface')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    sys.exit(run(args.output, args.capture, uri=args.uri, interface=args.interface))

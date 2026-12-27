"""DORaM USRP B200mini receive-only backend (UHD 4.x).

No transmission is configured. Importing this module does not open hardware.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, asdict, replace
from datetime import datetime, timezone
import fcntl
import hashlib
from pathlib import Path
from typing import Any
import json
import os
import time

import numpy as np

SERIAL = os.environ.get('DORAM_B200MINI_SERIAL', 'DORAM_UNCONFIGURED')
OBSERVATION_CHANNELS = ((37, 2_402_000_000), (38, 2_426_000_000), (39, 2_480_000_000))
OBSERVATION_BATCH = 60
ADAPTIVE_OBSERVATION_BATCH = 90
BASELINE_IQ_EVERY_ENV = 'DORAM_B200MINI_BASELINE_IQ_EVERY'


def baseline_iq_every(value):
    """Parse the interval for retaining raw I/Q per baseline channel."""
    try:
        interval = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f'{BASELINE_IQ_EVERY_ENV} doit être un entier de 1 à 90') from error
    if not 1 <= interval <= ADAPTIVE_OBSERVATION_BATCH:
        raise ValueError(f'{BASELINE_IQ_EVERY_ENV} doit être un entier de 1 à 90')
    return interval


def utc():
    return datetime.now(timezone.utc).isoformat()


def timed(timings, name, operation, *args):
    log_open = name in ('discovery_s', 'open_uhd_s')
    if log_open:
        print(f'{utc()} {name} begin', flush=True)
    started = time.monotonic()
    try:
        return operation(*args)
    finally:
        timings[name] = time.monotonic() - started
        if log_open:
            print(f'{utc()} {name} end ({timings[name]:.6f} s)', flush=True)
USB2_RATE_LIMIT = 1_000_000
ADAPTIVE_RX_PROFILES = {
    'BASELINE': (1_000_000, 'sc16'),
    'BLE_4M': (4_000_000, 'sc8'),
    'TORCHSIG_10M': (10_000_000, 'sc8'),
}
HARDWARE_LOCK = Path(__file__).resolve().parent / 'data/b200mini/acquisition.lock'


def observation_profile(index, enabled, disabled):
    # Keep compatible tiles adjacent and reserve 24 of each 30 slots for baseline RX.
    slot = index % 30
    profile = ('BLE_4M' if 4 <= slot <= 5 else
               'TORCHSIG_10M' if 11 <= slot <= 14 else 'BASELINE')
    return profile if enabled and profile not in disabled else 'BASELINE'


@dataclass(frozen=True)
class RxConfig:
    serial: str = SERIAL
    center_hz: float = 2_450_000_000.0
    sample_rate: float = 1_000_000.0
    gain_db: float = 30.0
    antenna: str = "RX2"
    count: int = 65_536

    def validate(self) -> None:
        if not (50e6 <= self.center_hz <= 6e9):
            raise ValueError("Center frequency outside probed RX range 50 MHz–6 GHz")
        if not (100e3 <= self.sample_rate <= 2e6):
            raise ValueError("Conservative USB 2.0 sample-rate limit: 0.1–2 MS/s")
        if not (0 <= self.gain_db <= 76):
            raise ValueError("RX gain must be between 0 and 76 dB")
        if self.antenna not in ("RX2", "TX/RX"):
            raise ValueError("Unsupported RX antenna")
        if not (4096 <= self.count <= 262144):
            raise ValueError("Sample count must be between 4096 and 262144")


def acquire(config: RxConfig, device: Any = None) -> np.ndarray:
    """Return a new complex64 I/Q capture. Device injection supports tests."""
    config.validate()
    if device is None:
        if config.serial == 'DORAM_UNCONFIGURED':
            raise ValueError('Set DORAM_B200MINI_SERIAL first')
        import uhd  # deferred; unavailable on non-SDR machines
        device = uhd.usrp.MultiUSRP(f"type=b200,serial={config.serial}")
    device.set_rx_antenna(config.antenna, 0)
    samples = device.recv_num_samps(
        num_samps=config.count,
        freq=config.center_hz,
        rate=config.sample_rate,
        channels=[0],
        gain=config.gain_db,
    )
    iq = np.asarray(samples).reshape(-1).astype(np.complex64, copy=False)
    if len(iq) != config.count or not np.isfinite(iq).all():
        raise RuntimeError(f"Invalid I/Q capture: {len(iq)} of {config.count} samples")
    return iq.copy()


def detect(uhd, *, usb_bootstrap=False):
    """Discover the exact B200mini without opening a stream."""
    if SERIAL == 'DORAM_UNCONFIGURED':
        raise FileNotFoundError('Set DORAM_B200MINI_SERIAL first')
    hint = f'type=b200,serial={SERIAL}'
    if usb_bootstrap:
        hint += ',vid=2500,pid=0021'
    for address in uhd.find(uhd.types.DeviceAddr(hint)):
        fields = address.to_dict()
        if fields.get('serial') == SERIAL and fields.get('product') == 'B200mini':
            return {'serial': SERIAL, 'product': fields['product'], 'uhd_version': uhd.get_version_string()}
    raise FileNotFoundError(f'USRP B200mini {SERIAL} introuvable par UHD')


def configure_rx(config, device, rate_limit=USB2_RATE_LIMIT):
    replace(config, sample_rate=min(config.sample_rate, USB2_RATE_LIMIT)).validate()
    if config.serial != SERIAL or config.antenna != 'RX2' or not 1e5 <= config.sample_rate <= rate_limit:
        raise ValueError('Profil réception B200mini RX2 non autorisé')
    if 'RX2' not in device.get_rx_antennas(0):
        raise RuntimeError('Le port RX2 est indisponible')
    device.set_rx_rate(config.sample_rate, 0)
    device.set_rx_gain(config.gain_db, 0)
    device.set_rx_antenna('RX2', 0)



def tune_rx(config, device, uhd, timings, rate_limit=USB2_RATE_LIMIT, *, retune=True):
    if retune:
        timed(timings, 'tune_s', device.set_rx_freq, uhd.types.TuneRequest(config.center_hz), 0)
    started = time.monotonic()
    settings = {'frequency_hz': float(device.get_rx_freq(0)),
                'sample_rate_sps': float(device.get_rx_rate(0)),
                'gain_db': float(device.get_rx_gain(0)),
                'rf_bandwidth_hz': float(device.get_rx_bandwidth(0)),
                'antenna_port': device.get_rx_antenna(0), 'gain_mode': 'manual'}
    numerics = [settings[key] for key in ('frequency_hz', 'sample_rate_sps', 'gain_db', 'rf_bandwidth_hz')]
    if (not np.isfinite(numerics).all() or not 0 < settings['sample_rate_sps'] <= rate_limit
            or abs(settings['sample_rate_sps'] - config.sample_rate) > 1
            or settings['antenna_port'] != 'RX2' or min(settings['frequency_hz'], settings['rf_bandwidth_hz']) <= 0):
        raise RuntimeError(f'Réglages RX relus incompatibles : {settings}')
    timings['readback_s'] = time.monotonic() - started
    started = time.monotonic()
    if 'lo_locked' in device.get_rx_sensor_names(0):
        deadline = time.monotonic() + 1
        while not device.get_rx_sensor('lo_locked', 0).to_bool():
            if time.monotonic() >= deadline:
                raise RuntimeError('Oscillateur RX non verrouillé')
            time.sleep(.025)
    timings['lo_lock_s'] = time.monotonic() - started
    return settings


class InvalidRxSamples(RuntimeError):
    """A complete UHD delivery carried zero or non-finite I/Q."""


def rx_stream(device, uhd, wire='sc16'):
    args = uhd.usrp.StreamArgs('fc32', wire)
    args.channels = [0]
    return device.get_rx_stream(args)


def receive_burst(config, stream, uhd, rate, receipt):
    command = uhd.types.StreamCMD(uhd.types.StreamMode.num_done)
    command.num_samps = config.count
    command.stream_now = True
    metadata = uhd.types.RXMetadata()
    iq = np.empty((1, config.count), np.complex64)
    received = 0
    device_start = None
    all_reads_timestamped = True
    receipt['captured_utc'] = utc()
    try:
        stream.issue_stream_cmd(command)
        deadline = time.monotonic() + 3
        while received < config.count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f'Délai RX dépassé après {received} échantillons')
            count = stream.recv(iq[:, received:], metadata, min(.5, remaining))
            if metadata.error_code != uhd.types.RXMetadataErrorCode.none:
                raise RuntimeError(f'Erreur UHD RX après {received} échantillons : {metadata.strerror()}')
            if not 0 < count <= config.count - received:
                raise RuntimeError(f'Livraison UHD incomplète à {received} échantillons')
            if getattr(metadata, 'has_time_spec', False):
                device_time = metadata.time_spec.get_real_secs()
                if received == 0:
                    device_start = device_time
                if device_start is not None and abs(device_time - device_start - received / rate) > 2 / rate:
                    raise RuntimeError(f'Lacune dans le tampon UHD après {received} échantillons')
            else:
                all_reads_timestamped = False
            received += count
    finally:
        if received != config.count:
            try:
                stream.issue_stream_cmd(uhd.types.StreamCMD(uhd.types.StreamMode.stop_cont))
            except RuntimeError:
                pass  # The device can already be disconnected.
    receipt['rx_ended_utc'] = utc()
    receipt['device_first_sample_s'] = device_start
    receipt['continuity_verified'] = all_reads_timestamped
    if not np.isfinite(iq).all() or not np.any(iq):
        raise InvalidRxSamples('Tampon RX vide ou invalide')
    return iq[0]


def acquire_with_readback(config, device, uhd):
    """One finite RX burst."""
    timings, receipt = {}, {}
    timed(timings, 'configure_s', configure_rx, config, device)
    settings = tune_rx(config, device, uhd, timings)
    stream = rx_stream(device, uhd)
    return receive_burst(config, stream, uhd, settings['sample_rate_sps'], receipt), settings


def archive_capture(output, receipt, iq, settings, *, retain_iq=True):
    from spectral_events import analyze_temporal

    output.mkdir(parents=True, exist_ok=True)
    timings = receipt['timings_s']
    iq_path = output / 'iq.npy'
    digest = samples_digest = None
    if retain_iq:
        timed(timings, 'iq_write_s', lambda: np.save(iq_path, iq, allow_pickle=False))
        digest = timed(timings, 'sha256_s', lambda: hashlib.sha256(iq_path.read_bytes()).hexdigest())
    else:
        samples_digest = timed(timings, 'samples_sha256_s', lambda: hashlib.sha256(iq.tobytes()).hexdigest())
    rate, center = settings['sample_rate_sps'], settings['frequency_hz']
    fft = timed(timings, 'fft_s', spectrum, iq, rate, center)
    power = np.asarray(fft['power_relative_db'])
    relative = power - power.max()
    peak_bins = np.arange(0, relative.size, 8) + np.argmax(relative.reshape(-1, 8), axis=1)
    rail = .98 if settings.get('wire_format') == 'sc8' else .999
    rails = float(np.mean((abs(iq.real) >= rail) | (abs(iq.imag) >= rail)))
    temporal = timed(timings, 'waterfall_s', lambda: analyze_temporal(
        iq, rate, center, settings['rf_bandwidth_hz'], max_time_rows=32, max_frequency_bins=96))
    receipt.update(settings=settings, sample_count=int(iq.size), iq_sha256=digest,
                   iq_retained=retain_iq, iq_samples_sha256=samples_digest,
                   nominal_duration_s=iq.size / rate, transport='UHD', antenna=settings['antenna_port'],
                   iq_payload_bytes=int(iq.nbytes), iq_file_bytes=iq_path.stat().st_size if retain_iq else 0,
                   nominal_sc16_bytes=int(iq.size * 4),
                   nominal_wire_payload_bytes=int(iq.size * (2 if settings.get('wire_format') == 'sc8' else 4)))
    summary = {**receipt, 'noise_floor_relative_db': float(np.percentile(relative, 20)),
               'quality': {'clipping_detected': rails > .001, 'near_scale_limit_fraction': rails,
                           'uhd_metadata_errors': 0, 'continuity_verified': receipt['continuity_verified']},
               'spectrum': {'frequency_hz': np.asarray(fft['frequency_hz'])[peak_bins].tolist(),
                            'power_relative_db': relative[peak_bins].tolist()},
               'temporal': temporal, 'candidates': []}
    if not retain_iq:
        from live_rf_analysis import analyze_b200_window

        summary['acquisition_analysis'] = timed(
            timings, 'live_analysis_s', lambda: analyze_b200_window(
                iq, settings, captured_utc=receipt['captured_utc'], iq_sha256=None,
                iq_samples_sha256=samples_digest, temporal=temporal))
    timed(timings, 'analysis_write_s', lambda: (output / 'analysis.json').write_text(
        json.dumps(summary, allow_nan=False)))


def write_receipt(output, receipt):
    receipt['ended_utc'] = utc()
    pending = output / 'capture.part'
    pending.write_text(json.dumps(receipt, indent=2, allow_nan=False))
    pending.replace(output / 'capture.json')



def archive_observation_window(folder, receipt, iq, settings, *, retain_iq=True):
    archive_capture(folder, receipt, iq, settings, retain_iq=retain_iq)
    receipt['status'] = 'COMPLETE'
    write_receipt(folder, receipt)


def run_controlled(output, action, config, loader=None, *, usb_bootstrap=False, windows=OBSERVATION_BATCH,
                   adaptive=False, disabled_profiles=(), retain_baseline_every=1, batch_number=0):
    """Persist proof from the isolated DORaM worker, with no synthetic fallback."""
    import importlib

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    timings = {}
    receipt = {'operation': action.upper(), 'mode': 'REAL', 'backend': 'UHD', 'serial': SERIAL,
               'receive_only': True, 'started_utc': utc(), 'timings_s': timings, 'window_count': 0}
    device = stream = None
    try:
        if action not in ('diagnose', 'capture', 'observe'):
            raise ValueError('Action UHD inconnue')
        retain_baseline_every = baseline_iq_every(retain_baseline_every) if adaptive else 1
        uhd = timed(timings, 'uhd_import_s', loader or (lambda: importlib.import_module('uhd')))
        receipt.update(timed(timings, 'discovery_s', lambda: detect(uhd, usb_bootstrap=usb_bootstrap)),
                       connected=True)
        if action == 'capture':
            receipt['requested_settings'] = asdict(config)
            device = timed(timings, 'open_uhd_s', uhd.usrp.MultiUSRP, f'type=b200,serial={SERIAL}')
            timed(timings, 'configure_s', configure_rx, config, device)
            settings = tune_rx(config, device, uhd, timings)
            stream = timed(timings, 'streamer_s', rx_stream, device, uhd)
            iq = timed(timings, 'rx_s', receive_burst, config, stream, uhd, settings['sample_rate_sps'], receipt)
            stream = device = None
            archive_capture(output, receipt, iq, settings)
        if action == 'observe':
            limit = ADAPTIVE_OBSERVATION_BATCH if adaptive else OBSERVATION_BATCH
            if not 1 <= windows <= limit:
                raise ValueError('Nombre de fenêtres hors limite')
            device = timed(timings, 'open_uhd_s', uhd.usrp.MultiUSRP, f'type=b200,serial={SERIAL}')
            timed(timings, 'configure_s', configure_rx, config, device)
            disabled = set(disabled_profiles)
            profile_errors = []
            receipt.update(adaptive=adaptive, profile_errors=profile_errors,
                           retain_baseline_every=retain_baseline_every)
            active_config = ('BASELINE', config.gain_db)
            tuned_center = None
            adaptive_gain = config.gain_db

            def receive_window(profile, channel, center, window):
                nonlocal stream, active_config, tuned_center
                rate, wire = ADAPTIVE_RX_PROFILES[profile] if adaptive else (config.sample_rate, 'sc16')
                selected = replace(config, center_hz=center, sample_rate=rate, gain_db=adaptive_gain)
                step = window['timings_s']
                if active_config != (profile, adaptive_gain):
                    stream = None
                    active_config = None
                    tuned_center = None
                    timed(step, 'profile_change_s', configure_rx, selected, device, rate)
                    active_config = (profile, adaptive_gain)
                settings = tune_rx(selected, device, uhd, step, rate, retune=center != tuned_center)
                tuned_center = center
                settings.update(profile=profile, wire_format=wire)
                if stream is None:
                    stream = timed(step, 'streamer_s', rx_stream, device, uhd, wire)
                try:
                    iq = timed(step, 'rx_s', receive_burst, selected, stream, uhd,
                               settings['sample_rate_sps'], window)
                except InvalidRxSamples as error:
                    if profile == 'BASELINE':
                        raise
                    # This burst was fully consumed. Retry once without changing the tuned profile.
                    window['discarded_fast_burst'] = {'profile': profile, 'utc': utc(), 'error': str(error),
                                                      'duration_s': step.pop('rx_s')}
                    iq = timed(step, 'rx_s', receive_burst, selected, stream, uhd,
                               settings['sample_rate_sps'], window)
                window.update(channel=channel, requested_settings=asdict(selected))
                return iq, settings
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix='doram-rx-archive') as archive:
                pending = None
                try:
                    for index in range(windows):
                        # Surface an already failed archival write before issuing more RX.
                        if pending is not None and pending.done():
                            finished, pending = pending, None
                            finished.result()
                            receipt['window_count'] += 1
                        channel, center = OBSERVATION_CHANNELS[index % len(OBSERVATION_CHANNELS)]
                        profile = observation_profile(index, adaptive, disabled)
                        if profile != 'BASELINE':
                            channel, center = OBSERVATION_CHANNELS[(index // 15 + (2 if profile == 'TORCHSIG_10M' else 0)) % 3]
                        step = {}
                        window = {**receipt, 'profile_errors': list(profile_errors),
                                  'operation': 'CAPTURE', 'started_utc': utc(), 'timings_s': step,
                                  'batch_id': output.name, 'window_index': index, 'channel': channel,
                                  'requested_profile': profile}
                        try:
                            iq, settings = receive_window(profile, channel, center, window)
                        except (OSError, RuntimeError) as error:
                            if profile == 'BASELINE':
                                raise
                            disabled.add(profile)
                            profile_errors.append({'index': index, 'profile': profile, 'utc': utc(), 'error': str(error)})
                            window['fallback'] = profile_errors[-1]
                            stream = active_config = None
                            tuned_center = None
                            iq, settings = receive_window('BASELINE', channel, center, window)
                        previous_gain = adaptive_gain
                        if adaptive:
                            near_rail = np.mean((abs(iq.real) >= .95) | (abs(iq.imag) >= .95))
                            if near_rail > .001:
                                adaptive_gain = max(0, adaptive_gain - 5)
                        # Keep at most one archival buffer plus the current RX buffer.
                        if pending is not None:
                            finished, pending = pending, None
                            finished.result()
                            receipt['window_count'] += 1
                        folder = output.parent / f'controlled-{output.name.removeprefix("batch-")}-{index:02d}'
                        # Offset the selection across batches and retain baseline on all three channels.
                        channel_ordinal = index // len(OBSERVATION_CHANNELS)
                        retain_iq = (settings['profile'] != 'BASELINE' or 'fallback' in window
                                     or (channel_ordinal + batch_number) % retain_baseline_every == 0
                                     or adaptive_gain != previous_gain)
                        retention = {} if retain_iq else {'retain_iq': False}
                        pending = archive.submit(archive_observation_window, folder, window, iq, settings, **retention)
                finally:
                    if pending is not None:
                        pending.result()
                        receipt['window_count'] += 1
        receipt['status'] = 'COMPLETE'
    except KeyboardInterrupt:
        receipt.update(status='CANCELLED', error='Opération UHD annulée')
    except Exception as error:
        receipt.update(status='FAILED', error=str(error), error_type=type(error).__name__)
    finally:
        released = time.monotonic()
        stream = device = None
        timings['release_s'] = time.monotonic() - released
        write_receipt(output, receipt)
    return receipt


def spectrum(iq: np.ndarray, sample_rate: float, center_hz: float, nfft: int = 4096) -> dict:
    """Welch-like averaged periodogram in relative dB (not calibrated dBm)."""
    iq = np.asarray(iq, dtype=np.complex64).reshape(-1)
    if len(iq) < nfft or nfft <= 0 or sample_rate <= 0:
        raise ValueError("Not enough data or invalid FFT/rate")
    count = len(iq) // nfft
    frames = iq[:count * nfft].reshape(count, nfft)
    window = np.hanning(nfft)
    fft = np.fft.fftshift(np.fft.fft(frames * window, axis=1), axes=1)
    psd = np.mean(np.abs(fft) ** 2, axis=0)
    freqs = center_hz + np.fft.fftshift(np.fft.fftfreq(nfft, 1 / sample_rate))
    return {
        "frequency_hz": freqs.tolist(),
        "power_relative_db": (10 * np.log10(np.maximum(psd, 1e-30))).tolist(),
        "dc_fraction_percent": float(100 * abs(np.mean(iq)) ** 2 / max(float(np.mean(abs(iq) ** 2)), 1e-30)),
        "rms_amplitude": float(np.sqrt(np.mean(abs(iq) ** 2))),
        "calibrated_dbm": False,
    }


def capture_to_disk(config: RxConfig, directory: str | Path = 'data/validation/b200mini') -> dict:
    """Capture and save .npy and analysis JSON; returns file paths and metadata."""
    HARDWARE_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with HARDWARE_LOCK.open('a+b') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        iq = acquire(config)
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime('%Y%m%dT%H%M%S')
    stem = f"b200mini_{stamp}_{int(config.center_hz)}Hz"
    iq_path = out / f'{stem}.npy'
    spec_path = out / f'{stem}.json'
    np.save(iq_path, iq)
    summary = {
        "device": "B200mini", "backend": "uhd", "receive_only": True,
        "config": asdict(config), "samples": len(iq),
        "spectrum": spectrum(iq, config.sample_rate, config.center_hz),
    }
    spec_path.write_text(json.dumps(summary), encoding='utf-8')
    return {"iq_file": str(iq_path), "spectrum_file": str(spec_path), "sample_count": len(iq)}


if __name__ == '__main__':
    import argparse
    p = argparse.ArgumentParser(description='Safe receive-only B200mini capture')
    p.add_argument('--serial', default=SERIAL)
    p.add_argument('--freq-mhz', type=float, default=2450)
    p.add_argument('--rate', type=float, default=1e6)
    p.add_argument('--gain', type=float, default=30)
    p.add_argument('--antenna', default='RX2', choices=['RX2', 'TX/RX'])
    p.add_argument('--samples', type=int, default=65536)
    p.add_argument('--output', default='data/validation/b200mini')
    p.add_argument('--operation', choices=('diagnose', 'capture', 'observe'))
    p.add_argument('--windows', type=int, default=OBSERVATION_BATCH)
    p.add_argument('--usb-bootstrap', action='store_true')
    p.add_argument('--adaptive', action='store_true')
    p.add_argument('--retain-baseline-every', type=baseline_iq_every, default=1)
    p.add_argument('--batch-number', type=int, default=0)
    p.add_argument('--disable-profile', choices=('BLE_4M', 'TORCHSIG_10M'), action='append', default=[])
    args = p.parse_args()
    cfg = RxConfig(serial=args.serial, center_hz=args.freq_mhz * 1e6,
                   sample_rate=args.rate, gain_db=args.gain,
                   antenna=args.antenna, count=args.samples)
    if args.operation:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent / 'services/sdr-engine'))
        receipt = run_controlled(args.output, args.operation, cfg, usb_bootstrap=args.usb_bootstrap, windows=args.windows,
                                 adaptive=args.adaptive, disabled_profiles=args.disable_profile,
                                 retain_baseline_every=args.retain_baseline_every, batch_number=args.batch_number)
        print(json.dumps(receipt, indent=2))
        sys.exit(receipt['status'] != 'COMPLETE')
    print(json.dumps(capture_to_disk(cfg, args.output), indent=2))

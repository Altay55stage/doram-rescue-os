"""One receive-only pyadi capture; preserves RF settings, external timeout required.

No constructor at import time. Buffer/channel setup is allowed, but LO, rate,
FIR, analog bandwidth, gain and transmit properties are never assigned.
"""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import gc
import hashlib
import importlib.metadata
from importlib import import_module
import json
from pathlib import Path
import sys
from threading import Lock
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'services/sdr-engine'))
from acquisition_quality import compare_readbacks, delivery_quality


class IioLibraryError(ImportError):
    """The Python binding could not load its native library."""


_LOAD_LOCK = Lock()
_preloaded_libiio = None


def load_iio():
    """Prefer a regular import; recover the known macOS pylibiio symbol error."""
    global _preloaded_libiio
    with _LOAD_LOCK:
        try:
            return import_module('iio')
        except AttributeError as error:
            if sys.platform != 'darwin' or 'dlsym(RTLD_DEFAULT, iio_get_backends_count)' not in str(error):
                raise IioLibraryError(f'Import iio failed: {error}') from error
        except (ImportError, OSError) as error:
            raise IioLibraryError(f'Import iio failed: {error}') from error

        # The launcher may call the environment’s Python by absolute path
        # while CONDA_PREFIX still points at the base environment.
        lib_dir = Path(sys.prefix) / 'lib'
        path = next((candidate.resolve() for name in ('libiio.0.dylib', 'libiio.0.26.dylib')
                     if (candidate := lib_dir / name).is_file()), None)
        if path is None:
            raise IioLibraryError(f'Cannot resolve iio_get_backends_count: no libiio 0.x dylib in {lib_dir}')
        try:
            library = ctypes.CDLL(str(path), mode=ctypes.RTLD_GLOBAL)
            getattr(library, 'iio_get_backends_count')
            binding = import_module('iio')
            _preloaded_libiio = library
            return binding
        except (AttributeError, ImportError, OSError) as error:
            raise IioLibraryError(f'Import iio after preloading {path} failed: {error}') from error


def load_pyadi():
    iio = load_iio()
    return import_module('adi'), iio


def check_context(uri=None):
    """Verify library, discovery and context enumeration without a buffer."""
    result = {'kind': 'IIO_USB_CONTEXT_CHECK', 'timestamp_utc': datetime.now(timezone.utc).isoformat(),
              'python_executable': sys.executable, 'python_prefix': sys.prefix,
              'library': {'status': 'NOT_RUN'}, 'discovery': {'status': 'NOT_RUN'},
              'context': {'status': 'NOT_RUN'}}
    try:
        iio = load_iio()
    except IioLibraryError as error:
        result['library'] = {'status': 'LIBRARY_ERROR', 'error': str(error)}
        return result

    result['library'] = {'status': 'LOADED', 'native_version': list(iio.version),
                         'preloaded_path': getattr(_preloaded_libiio, '_name', None)}
    try:
        usb_uris = sorted(candidate for candidate in iio.scan_contexts() if candidate.startswith('usb:'))
    except OSError as error:
        result['discovery'] = {'status': 'DISCOVERY_ERROR', 'error': str(error), 'errno': error.errno}
        return result

    result['discovery'] = {'status': 'USB_FOUND' if usb_uris else 'NO_USB_CONTEXT', 'uris': usb_uris}
    if uri is None:
        if len(usb_uris) != 1:
            if usb_uris:
                result['context']['status'] = 'USB_SELECTION_REQUIRED'
            return result
        uri = usb_uris[0]

    try:
        context = iio.Context(uri)
        try:
            count = len(context.devices)
        finally:
            del context
    except OSError as error:
        result['context'] = {'status': 'USB_OPEN_ERROR', 'uri': uri,
                             'error': str(error), 'errno': error.errno}
    else:
        result['context'] = {'status': 'OPENED', 'uri': uri, 'device_count': count}
    return result


def loaded_images():
    """Actual dynamic loader images, when supported; never inferred install paths."""
    if sys.platform != 'darwin':
        return {'status': 'UNAVAILABLE', 'paths': []}
    lib = ctypes.CDLL(None)
    count = lib._dyld_image_count
    count.restype = ctypes.c_uint32
    name = lib._dyld_get_image_name
    name.argtypes = [ctypes.c_uint32]
    name.restype = ctypes.c_char_p
    paths = [name(i).decode() for i in range(count())]
    return {'status': 'DYLD_LOADED_IMAGES', 'paths': [p for p in paths if
            any(term in p.lower() for term in ('iio', 'ad9361', 'libusb', 'gnuradio'))]}


def dependency_evidence():
    adi, iio = load_pyadi()
    versions = {}
    for package in ('pyadi-iio', 'pylibiio', 'numpy'):
        versions[package] = importlib.metadata.version(package)
    major, minor = ctypes.c_uint(), ctypes.c_uint()
    tag = ctypes.create_string_buffer(8)
    iio._lib.iio_library_get_version(ctypes.byref(major), ctypes.byref(minor), tag)
    from gnuradio import gr, iio as gr_iio
    return {'packages': versions, 'python_executable': sys.executable,
            'gnuradio_version': gr.version(), 'gnuradio_iio_module': gr_iio.__file__,
            'adi_module': adi.__file__, 'iio_module': iio.__file__,
            'libiio_binding_path': iio._lib._name or getattr(_preloaded_libiio, '_name', None),
            'libiio_c_version': f'{major.value}.{minor.value}',
            'libiio_c_git_tag': tag.value.decode(), 'loaded_images': loaded_images()}


def capture(uri, samples, folder, *, loader=None, readback=None):
    """Capture with separate before/after contexts; injectable only for tests."""
    if not isinstance(uri, str) or not uri:
        raise ValueError('Explicit URI from the preceding GNU Radio capture required')
    if type(samples) is not int or not 65536 <= samples <= 4_000_000:
        raise ValueError('Expected 65536..4000000 samples')
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    if readback is None:
        from pluto_rx_probe import read_settings
        readback = read_settings
    adi, _ = (loader or load_pyadi)()
    before = readback(uri)
    radio = None
    try:
        radio = adi.Pluto(uri=uri)
        radio.rx_buffer_size = samples  # Host buffer length only, no RF setting.
        formats = []
        for channel in ('voltage0', 'voltage1'):
            df = radio._rxadc.find_channel(channel).data_format
            formats.append({key: getattr(df, key) for key in
                            ('bits', 'length', 'shift', 'is_signed', 'is_be')})
        if any(not f['is_signed'] or not 2 <= f['bits'] <= 16 for f in formats):
            raise RuntimeError('Unsupported ADC format; scale cannot be established')
        if formats[0] != formats[1]:
            raise RuntimeError('I/Q formats differ; scale cannot be established')
        started_utc = datetime.now(timezone.utc).isoformat()
        started = time.monotonic()
        raw = np.asarray(radio.rx(), dtype=np.complex64)
        elapsed = time.monotonic() - started
    finally:
        if radio is not None:
            # Buffer must die before its owning context (upstream compat notes).
            radio.rx_destroy_buffer()
            radio.close()
            radio = None
        gc.collect()
    after = readback(uri)
    if raw.ndim != 1 or raw.size != samples or not np.isfinite(raw).all() or not np.any(raw):
        raise RuntimeError('Incomplete, zero or nonfinite pyadi capture')
    # pylibiio Channel.read performs local sample conversion; pyadi raw output
    # is the resulting signed ADC code. Record actual IIO format, not a guessed
    # constant 2048. Relative normalization is not an absolute power calibration.
    divisor = float(2 ** (formats[0]['bits'] - 1))
    values = raw / divisor
    path = folder / 'iq.npy'
    np.save(path, values.astype(np.complex64), allow_pickle=False)
    raw_path = folder / 'adc-codes.npy'
    np.save(raw_path, raw, allow_pickle=False)
    result = {'mode': 'real_rx', 'backend': 'PYADI_IIO', 'started_utc': started_utc,
              'ended_utc': datetime.now(timezone.utc).isoformat(), 'uri': uri,
              'settings_preserved': True, 'rate_lo_filters_preserved': True,
              'device_readback': before, 'device_readback_after': after,
              'settings_check': compare_readbacks(before, after),
              'delivery_quality': delivery_quality(samples, int(raw.size)),
              'sample_count': int(raw.size), 'wall_time_s': elapsed,
              'nominal_sample_duration_s': raw.size / float(before['sample_rate_sps']),
              'sample_format': formats, 'normalization_divisor': divisor,
              'power_unit': 'ADC_FULL_SCALE_RELATIVE_NOT_DBM',
              'mean_sample_power_db_relative': float(10*np.log10(np.mean(np.abs(values)**2))),
              'peak_component_absolute': float(max(np.abs(values.real).max(), np.abs(values.imag).max())),
              'near_scale_limit_fraction': float(np.mean((np.abs(values.real)>=.999)|(np.abs(values.imag)>=.999))),
              'iq_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
              'adc_codes_sha256': hashlib.sha256(raw_path.read_bytes()).hexdigest(),
              'runtime': dependency_evidence(),
              'limitations': ['Sequential captures do not contain the same RF events.',
                              'No hardware sample counter; RF continuity and USB loss unknown.',
                              'ADC normalization is not dBm calibration or proof of cross-backend power agreement.']}
    (folder/'capture.json').write_text(json.dumps(result, indent=2, allow_nan=False))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-context', action='store_true',
                        help='Discover USB IIO and enumerate one context, without acquiring samples')
    parser.add_argument('--uri', help='Explicit IIO URI; optional for a single discovered USB context')
    parser.add_argument('--samples', type=int)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.check_context:
        if args.samples is not None or args.output is not None:
            parser.error('--check-context does not accept capture options')
        if args.uri is not None and (not args.uri.startswith('usb:') or len(args.uri) <= 4 or not args.uri.isascii()):
            parser.error('--check-context requires a USB IIO URI')
        receipt = check_context(args.uri)
        print(json.dumps(receipt, indent=2))
        return 0 if receipt['context']['status'] == 'OPENED' else 2
    if not args.uri or args.output is None:
        parser.error('capture requires --uri and --output')
    samples = args.samples if args.samples is not None else 1_048_576
    print(json.dumps(capture(args.uri, samples, args.output), indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

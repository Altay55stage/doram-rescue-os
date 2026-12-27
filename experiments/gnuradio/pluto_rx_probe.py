"""Short receive-only Pluto capture. Run as a subprocess with an external timeout."""
import argparse
import ctypes as C
import ctypes.util
import json
from datetime import datetime, timezone
from pathlib import Path
import time
import sys
import gc

import numpy as np
from gnuradio import blocks, gr, iio

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/sdr-engine"))
from acquisition_quality import compare_readbacks, delivery_quality


def read_settings(uri):
    """Read device values without changing rate, filters, gain or frequency."""
    library = C.util.find_library('iio')
    if not library:
        library = next((str(path) for name in ('libiio.0.dylib', 'libiio.so.0')
                        if (path := Path(sys.prefix) / 'lib' / name).is_file()), None)
    if not library:
        raise RuntimeError('libiio not found for settings readback')
    lib = C.CDLL(library)
    def bind(name, result, arguments):
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
        return function
    pointer, string = C.c_void_p, C.c_char_p
    create = bind('iio_create_context_from_uri', pointer, [string])
    destroy = bind('iio_context_destroy', None, [pointer])
    find = bind('iio_context_find_device', pointer, [pointer, string])
    channel = bind('iio_device_find_channel', pointer, [pointer, string, C.c_bool])
    read = bind('iio_channel_attr_read', C.c_ssize_t, [pointer, string, pointer, C.c_size_t])
    context = create(uri.encode())
    if not context:
        raise RuntimeError('Cannot open IIO context for readback')
    try:
        phy = find(context, b'ad9361-phy')
        if not phy:
            raise RuntimeError('ad9361-phy missing')
        settings = {}
        for key, name, output, attribute in [
            ('sample_rate_sps', 'voltage0', False, 'sampling_frequency'),
            ('rf_bandwidth_hz', 'voltage0', False, 'rf_bandwidth'),
            ('gain', 'voltage0', False, 'hardwaregain'),
            ('gain_mode', 'voltage0', False, 'gain_control_mode'),
            ('frequency_hz', 'altvoltage0', True, 'frequency'),
        ]:
            item = channel(phy, name.encode(), output)
            buffer = C.create_string_buffer(1024)
            result = read(item, attribute.encode(), buffer, len(buffer)) if item else -1
            if result < 0:
                raise RuntimeError(f'Cannot read {key}: {result}')
            settings[key] = buffer.value.decode().strip()
        return settings
    finally:
        destroy(context)
        # On this macOS/libusb setup an immediately reopened context can fail
        # although discovery/readback succeeds. Allow one bounded hand-off after
        # destruction; this is neither a reconnect loop nor an RF reconfiguration.
        if sys.platform == 'darwin' and uri.startswith('usb:'):
            time.sleep(.25)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--uri', default='')
    parser.add_argument('--frequency', type=int, default=2437000000)
    parser.add_argument('--rate', type=int, default=4000000)
    parser.add_argument('--gain', type=float, default=30)
    parser.add_argument('--samples', type=int, default=1048576)
    parser.add_argument('--configure', action='store_true',
                        help='Change RX settings; omit for a first capture preserving device defaults')
    parser.add_argument('--manual-gain', type=float,
                        help='Only switch RX to this manual gain; preserve rate, LO and filters')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not 65536 <= args.samples <= 4000000:
        parser.error('samples must be between 65536 and 4000000')
    if not 1000000 <= args.rate <= 4000000:
        parser.error('initial probe rate must be between 1 and 4 MS/s')
    if not 2400000000 <= args.frequency <= 2483500000:
        parser.error('this initial probe is restricted to the 2.4 GHz band')
    if not 0 <= args.gain <= 60:
        parser.error('gain must be between 0 and 60 dB')
    if args.manual_gain is not None and not 0 <= args.manual_gain <= 60:
        parser.error('manual-gain must be between 0 and 60 dB')
    if args.configure and args.manual_gain is not None:
        parser.error('choose configure or manual-gain, not both')

    uri = args.uri or iio.get_pluto_uri()
    if not uri:
        raise RuntimeError('No Pluto IIO URI discovered')
    timestamp = datetime.now(timezone.utc).isoformat()
    settings = read_settings(uri)
    gain_change = (args.manual_gain is not None and
                   (settings['gain_mode'] != 'manual' or
                    abs(float(settings['gain'].split()[0]) - args.manual_gain) > .01))
    source = iio.fmcomms2_source_fc32(uri, [True, True], 32768)
    if args.configure:
        source.set_frequency(args.frequency)
        source.set_samplerate(args.rate)
        source.set_gain_mode(0, 'manual')
        source.set_gain(0, args.gain)
        source.set_quadrature(True)
        source.set_rfdc(True)
        source.set_bbdc(True)
        source.set_filter_params('Auto', '', 0, 0)
    elif gain_change:
        source.set_gain_mode(0, 'manual')
        source.set_gain(0, args.manual_gain)
    if args.configure or gain_change:
        # USB IIO contexts are exclusive on this Mac: release the setter context
        # before opening an independent readback context.
        del source
        gc.collect()
        settings = read_settings(uri)
        source = iio.fmcomms2_source_fc32(uri, [True, True], 32768)
    graph = gr.top_block('DORaM Pluto receive-only probe')
    head = blocks.head(gr.sizeof_gr_complex, args.samples)
    sink = blocks.vector_sink_c()
    graph.connect(source, head, sink)
    started = time.monotonic()
    rx_started_utc = datetime.now(timezone.utc).isoformat()
    try:
        graph.start()
        graph.wait()
    finally:
        graph.stop()
        graph.wait()
    rx_ended_utc = datetime.now(timezone.utc).isoformat()
    elapsed = time.monotonic() - started
    samples = np.asarray(sink.data(), dtype=np.complex64)
    # The USB IIO context is exclusive on this Mac. Disconnect and destroy all
    # flowgraph-owned source references before an independent post-readback.
    graph.disconnect_all()
    del graph, head, sink, source
    gc.collect()
    settings_after = read_settings(uri)
    settings_check = compare_readbacks(settings, settings_after)
    delivery = delivery_quality(args.samples, int(samples.size))
    if samples.size != args.samples or not np.isfinite(samples).all():
        raise RuntimeError('Incomplete or non-finite capture')
    if not np.any(samples):
        raise RuntimeError('Capture contains only zeros')
    # Discard initial samples for descriptive statistics; raw capture is preserved.
    stable = samples[32768:]
    power = np.mean(np.abs(stable) ** 2, dtype=np.float64)
    report = {
        'mode': 'real_rx', 'started_utc': timestamp, 'uri': uri,
        'rx_started_utc': rx_started_utc, 'rx_ended_utc': rx_ended_utc,
        'settings_preserved': not args.configure and not gain_change,
        'rate_lo_filters_preserved': not args.configure, 'device_readback': settings,
        'device_readback_after': settings_after, 'settings_check': settings_check,
        'delivery_quality': delivery,
        'frequency_hz_requested': args.frequency if args.configure else None,
        'sample_rate_sps_requested': args.rate if args.configure else None,
        'manual_gain_db_requested': args.gain if args.configure else args.manual_gain,
        'sample_count': int(samples.size),
        'nominal_sample_duration_s': samples.size / int(settings['sample_rate_sps']),
        'wall_time_s': elapsed,
        'mean_sample_power_db_relative': float(10 * np.log10(max(power, 1e-30))),
        'peak_component_absolute': float(max(np.max(np.abs(stable.real)), np.max(np.abs(stable.imag)))),
        'near_scale_limit_fraction': float(np.mean((np.abs(stable.real) >= 0.999) |
                                                   (np.abs(stable.imag) >= 0.999))),
        'nonzero_fraction': float(np.count_nonzero(stable) / stable.size),
        'limitations': [
            'No protocol decoding or device/person identification.',
            'Power is relative to IIO sample scaling, not calibrated dBm or adapter RSSI.',
            'Readback compares endpoints only; automatic gain or transient settings may vary during acquisition.',
            'Readback is the device-reported configuration, not an independent RF calibration.',
            'No continuity or absence-of-overflow claim from this short capture.',
            'The observed band depends on device readback; USB transfer continuity is unverified.',
        ],
    }
    args.output.mkdir(parents=True, exist_ok=True)
    np.save(args.output / 'iq.npy', samples, allow_pickle=False)
    (args.output / 'capture.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()

"""Run the actual generated recording flowgraph, alone, and retain RF/GUI evidence.

Explicit hardware experiment: stop the web SDR observer first. The default
generated projection preserves read-back RF settings and removes RX setters.
No transmit block is used; existing historical GRC files are kept unchanged.
"""
import argparse
import ast
import math
import ctypes as C
import ctypes.util
import gc
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from datetime import datetime, timezone

import numpy as np


def restore_settings(uri, settings):
    library = ctypes.util.find_library('iio') or str(Path(sys.prefix) / 'lib/libiio.0.dylib')
    lib = C.CDLL(library)
    def bind(name, result, arguments):
        fn = getattr(lib, name); fn.restype = result; fn.argtypes = arguments
        return fn
    ptr, string = C.c_void_p, C.c_char_p
    create = bind('iio_create_context_from_uri', ptr, [string])
    destroy = bind('iio_context_destroy', None, [ptr])
    device = bind('iio_context_find_device', ptr, [ptr, string])
    channel = bind('iio_device_find_channel', ptr, [ptr, string, C.c_bool])
    write = bind('iio_channel_attr_write', C.c_ssize_t, [ptr, string, string])
    context = create(uri.encode())
    if not context:
        raise RuntimeError('Cannot restore RX settings: IIO unavailable')
    try:
        phy = device(context, b'ad9361-phy')
        for key, name, output, attr in (
            ('sample_rate_sps', 'voltage0', False, 'sampling_frequency'),
            ('rf_bandwidth_hz', 'voltage0', False, 'rf_bandwidth'),
            ('frequency_hz', 'altvoltage0', True, 'frequency'),
            ('gain_mode', 'voltage0', False, 'gain_control_mode'),
            ('gain', 'voltage0', False, 'hardwaregain')):
            if key == 'gain' and settings['gain_mode'] != 'manual':
                continue
            value = str(settings[key]).split()[0]
            item = channel(phy, name.encode(), output)
            if not item or write(item, attr.encode(), value.encode()) < 0:
                raise RuntimeError('RX restoration failed: ' + key)
    finally:
        destroy(context)


def _load_runtime():
    sys.path.insert(0, str(Path(__file__).parent))
    from pluto_rx_probe import read_settings
    from gnuradio import iio
    from PyQt5 import Qt
    return read_settings, iio, Qt


def preserve_generated_source(source, settings, uri):
    """Project the known GNU Radio generated schema into a read-only RF graph.

    This is not a general Python sanitizer. Reject unknown source references and
    changed constructor schemas rather than guessing how another driver works.
    GUI axes use actual readbacks; the original generated file is archived too.
    """
    values = {'samp_rate': int(settings['sample_rate_sps']),
              'center_hz': int(settings['frequency_hz']),
              'rx_gain_db': float(str(settings['gain']).split()[0]), 'iio_uri': uri}
    if (not uri or not all(math.isfinite(values[key]) and values[key] > 0
                           for key in ('samp_rate', 'center_hz'))
            or not math.isfinite(values['rx_gain_db'])):
        raise ValueError('Invalid device settings for preserved GRC projection')
    tree = ast.parse(source)
    variables = set()
    removed = []
    source_assignments = 0

    def receiver(node):
        return (isinstance(node, ast.Attribute) and node.attr == 'pluto_rx'
                and isinstance(node.value, ast.Name) and node.value.id == 'self')

    class Preserve(ast.NodeTransformer):
        def visit_Assign(self, node):
            nonlocal source_assignments
            if any(receiver(target) for target in node.targets):
                call = node.value
                if (len(node.targets) != 1 or not isinstance(call, ast.Call)
                        or not isinstance(call.func, ast.Attribute)
                        or not isinstance(call.func.value, ast.Name)
                        or call.func.value.id != 'iio' or call.func.attr != 'fmcomms2_source_fc32'
                        or len(call.args) != 3 or call.keywords
                        or ast.dump(call.args[0]) not in (
                            ast.dump(ast.parse('iio_uri', mode='eval').body),
                            ast.dump(ast.parse('iio_uri if iio_uri else iio.get_pluto_uri()', mode='eval').body))
                        or ast.literal_eval(call.args[1]) != [True, True]
                        or ast.literal_eval(call.args[2]) != 32768):
                    raise ValueError('Unknown generated Pluto source constructor schema')
                call.args[0] = ast.Name(id='iio_uri', ctx=ast.Load())
                source_assignments += 1
                return node
            names = [target.id for target in node.targets if isinstance(target, ast.Name)]
            for key in values.keys() & set(names):
                # Only the canonical chained initialisation is accepted.
                if (len(node.targets) != 2 or not isinstance(node.targets[0], ast.Attribute)
                        or node.targets[0].attr != key):
                    raise ValueError('Unknown generated variable assignment schema: ' + key)
                node.value = ast.Constant(values[key])
                variables.add(key)
            return self.generic_visit(node)

        def visit_Expr(self, node):
            call = node.value
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and receiver(call.func.value) and call.func.attr.startswith('set_')):
                removed.append({'method': call.func.attr, 'line': node.lineno})
                return ast.copy_location(ast.Pass(), node)
            return self.generic_visit(node)

        def visit_Constant(self, node):
            if isinstance(node.value, str):
                node.value = node.value.replace('Partial 4 MHz', 'Preserved RF profile').replace('4 MHz', 'preserved RF profile')
            return node

    tree = Preserve().visit(tree)
    ast.fix_missing_locations(tree)
    if variables != set(values) or source_assignments != 1 or not removed:
        raise ValueError('Incomplete or unknown generated GRC schema')
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and receiver(node.value):
            raise ValueError('Unexpected remaining Pluto receiver access: ' + node.attr)
    projected = ast.unparse(tree) + '\n'
    receipt = {'policy': 'PRESERVE_RF_NO_SETTERS', 'parameters': values,
               'removed_rx_calls': removed, 'original_sha256': hashlib.sha256(source.encode()).hexdigest(),
               'projected_sha256': hashlib.sha256(projected.encode()).hexdigest(),
               'reason': 'Preserve the verified device profile; avoid failed BB rate reconfiguration.'}
    return projected, receipt


def _compile_flowgraph(folder, root, settings, uri, *, allow_reconfigure=False):
    try:
        compiled = subprocess.run([str(Path(sys.prefix) / 'bin/grcc'), '-o', str(folder),
                                   str(root / 'experiments/gnuradio/pluto_rx_recording.grc')],
                                  capture_output=True, text=True, timeout=30, check=True)
    except subprocess.CalledProcessError as error:
        (folder / 'compiler.log').write_text((error.stdout or '') + (error.stderr or ''))
        raise
    (folder / 'compiler.log').write_text(compiled.stdout + compiled.stderr)
    generated = folder / 'pluto_rx_recording.py'
    if not allow_reconfigure:
        original = generated.read_text()
        projected, receipt = preserve_generated_source(original, settings, uri)
        (folder / 'pluto_rx_recording_configuring.py').write_text(original)
        generated.write_text(projected)
        (folder / 'preserved-profile-projection.json').write_text(json.dumps(receipt, indent=2))
    spec = importlib.util.spec_from_file_location('validated_grc_recording', generated)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.pluto_rx_recording


def validate_recording(folder, *, runtime_loader=None, graph_compiler=None, restore=None,
                       allow_reconfigure=False, lock_path=None):
    """Return saved startup/capture/cleanup evidence; RF preservation is default.

    ``allow_reconfigure=True`` is a legacy explicit Python API for separately
    authorised experiments; the CLI deliberately exposes no such option.

    This must run in a separate process with an external timeout. Native driver
    crashes/kill cannot execute Python finally; the STARTING record is written
    before imports so interrupted runs remain identifiable without a false pass.
    """
    import traceback
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=False)
    root = Path(__file__).resolve().parents[2]
    record = {'mode': 'REAL', 'kind': 'STANDALONE_GRC_RECORDING',
              'created_utc': datetime.now(timezone.utc).isoformat(),
              'before': None, 'restored': False, 'settings_preserved': False,
              'rf_policy': 'EXPLICIT_RECONFIGURATION' if allow_reconfigure else 'PRESERVE_RF_NO_SETTERS',
              'status': 'STARTING', 'stage': 'IMPORTING_RUNTIME',
              'gui_visual_validation': 'NOT_DEMONSTRATED',
              'limitations': ['No independent ADC sample counter; RF continuity/overflow absence unverified.',
                              'Partial band only; no Wi-Fi/Bluetooth identification or calibrated dBm.',
                              'Qt sink item consumption does not prove a readable spectrum/waterfall display.']}
    target = folder / 'validation.json'
    def save():
        temporary = folder / 'validation.json.tmp'
        temporary.write_text(json.dumps(record, indent=2, allow_nan=False))
        temporary.replace(target)
    save()
    graph = None
    app = None
    uri = None
    before = None
    read_settings = None
    process_lock = None
    old_cwd = Path.cwd()
    started = time.monotonic()
    try:
        record['stage'] = 'ACQUIRING_LOCK'
        lock_path = Path(lock_path or root / 'data/pluto/acquisition.lock')
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        process_lock = lock_path.open('a+b')
        fcntl.flock(process_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record['acquisition_lock'] = str(lock_path)
        record['stage'] = 'IMPORTING_RUNTIME'
        read_settings, iio, Qt = (runtime_loader or _load_runtime)()
        record['stage'] = 'DISCOVERING_DEVICE'
        uri = iio.get_pluto_uri()
        if not uri:
            raise RuntimeError('No Pluto IIO URI discovered')
        record['uri'] = str(uri)
        record['stage'] = 'READING_INITIAL_SETTINGS'
        before = read_settings(uri)
        record['before'] = before
        save()
        record['stage'] = 'COMPILING_FLOWGRAPH'
        factory = ((graph_compiler(folder, root) if graph_compiler is not None else
                    _compile_flowgraph(folder, root, before, uri, allow_reconfigure=allow_reconfigure)))
        os.chdir(folder)
        app = Qt.QApplication.instance() or Qt.QApplication([])
        record['stage'] = 'CONSTRUCTING_FLOWGRAPH'
        save()
        graph = factory()
        # Bound the GUI panes so the waterfall is not below the screenshot's
        # scroll viewport. Display timing follows the actual device sample clock.
        graph.spectrum.enable_control_panel(False)
        graph.waterfall.set_time_per_fft(2048 / float(before['sample_rate_sps']))
        graph.waterfall.set_update_time(.01)
        graph._spectrum_win.setFixedHeight(350)
        graph._waterfall_win.setFixedHeight(350)
        record['gui_display'] = {'pane_height_px': 350, 'waterfall_time_per_fft_s': 2048 / float(before['sample_rate_sps'])}
        graph.resize(1100, 900)
        graph.show()
        record['stage'] = 'RUNNING_FLOWGRAPH'
        save()
        graph.start()
        def finish():
            try:
                record['screenshot_saved'] = bool(graph.grab().save(str(folder / 'spectrum_waterfall.png')))
                record['waterfall_screenshot_saved'] = bool(graph._waterfall_win.grab().save(str(folder / 'waterfall.png')))
            except Exception as error:
                record['screenshot_error'] = str(error)
            finally:
                try:
                    graph.stop()
                except Exception as error:
                    record['timer_stop_error'] = str(error)
                app.quit()
        Qt.QTimer.singleShot(5000, finish)
        app.exec_()
        graph.stop()
        graph.wait()
        record['stage'] = 'CHECKING_CAPTURE'
        record['consumed_samples'] = {'spectrum': int(graph.spectrum.nitems_read(0)),
                                      'waterfall': int(graph.waterfall.nitems_read(0)),
                                      'file': int(graph.iq_file.nitems_read(0))}
        path = Path(graph.output_path).resolve()
        if path.parent != folder or not path.is_file() or path.stat().st_size > 64*1024*1024:
            raise RuntimeError('Flowgraph output path or size invalid')
        graph.iq_file.close()
        values = np.fromfile(path, dtype=np.complex64)
        record.update(sample_count=int(values.size), iq_path=str(path),
                      iq_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                      nonzero=bool(np.any(values)), finite=bool(np.isfinite(values).all()),
                      peak_component=float(max(np.abs(values.real).max(), np.abs(values.imag).max())) if values.size and np.isfinite(values).all() else None,
                      near_scale_limit_fraction=float(np.mean((np.abs(values.real)>=.999)|(np.abs(values.imag)>=.999))) if values.size else None)
        expected = int(graph.record_samples)
        if values.size != expected or not record['finite'] or not record['nonzero']:
            raise RuntimeError('Incomplete, nonfinite or zero flowgraph output')
        # Qt FFT sinks may retain an incomplete final FFT/window. That bounded
        # tail is a GUI framing effect, not an ADC/USB sample-loss measurement.
        if record['consumed_samples']['file'] != expected or any(
                not expected - 2048 <= record['consumed_samples'][key] <= expected
                for key in ('spectrum', 'waterfall')):
            raise RuntimeError('Recording count or Qt FFT consumption is inconsistent')
        record['gui_tail_samples'] = {key: expected - record['consumed_samples'][key]
                                      for key in ('spectrum', 'waterfall')}
        record['gui_tail_interpretation'] = 'Incomplete final FFT/window, not measured RF loss'
        record['status'] = 'RECORDED'
    except Exception as error:
        # Preserve text, never the exception/traceback object: a constructor's
        # traceback can retain its partially built IIO source and USB context.
        record.update(status='FAILED', error=str(error), traceback=traceback.format_exc())
    finally:
        os.chdir(old_cwd)
        cleanup_errors = []
        if graph is not None:
            for method in ('stop', 'wait', 'disconnect_all', 'close'):
                try:
                    getattr(graph, method)()
                except Exception as error:
                    cleanup_errors.append({'method': method, 'error': str(error)})
            graph = None
        gc.collect()
        if cleanup_errors:
            record['cleanup_errors'] = cleanup_errors
            record['status'] = 'FAILED'
        # Default preservation never rewrites RF parameters, including cleanup.
        # The explicit legacy API branch retains restoration for old experiments.
        if uri and before is not None and read_settings is not None:
            try:
                record['applied_readback_after_graph'] = read_settings(uri)
                record['settings_preserved'] = record['applied_readback_after_graph'] == before
                if not allow_reconfigure and not record['settings_preserved']:
                    record['status'] = 'FAILED'
                    record['settings_error'] = 'RF readbacks changed despite preserved-profile policy'
            except Exception as error:
                record['applied_readback_error'] = str(error)
                record['status'] = 'FAILED'
            if allow_reconfigure:
                try:
                    (restore or restore_settings)(uri, before)
                    record['restored_readback'] = read_settings(uri)
                    record['restored'] = record['restored_readback'] == before
                except Exception as error:
                    record['restoration_error'] = str(error)
                    record['status'] = 'FAILED'
            else:
                record['restoration_not_attempted'] = 'Preserve policy: no RF writes, including restoration.'
        else:
            record['restoration_not_attempted'] = 'No initial settings and/or no IIO URI; restoration target unknown.'
        if app is not None:
            try:
                app.quit()
            except Exception as error:
                record['application_cleanup_error'] = str(error)
        if process_lock is not None:
            process_lock.close()
        record['wall_time_s'] = time.monotonic() - started
        record['completed_utc'] = datetime.now(timezone.utc).isoformat()
        save()
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    record = validate_recording(args.output)
    print(json.dumps(record, indent=2, allow_nan=False))
    return 0 if record['status'] == 'RECORDED' and record['settings_preserved'] else 2


if __name__ == '__main__':
    raise SystemExit(main())

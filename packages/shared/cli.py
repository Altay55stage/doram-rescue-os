"""One-command operations for the local receive-only research platform."""
import argparse
import importlib.util
import json
import os
import platform
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser

from runtime import ROOT, DATA, RUNS, REPORTS, digest, utc, write_json, capture_config

PID_FILE = DATA / 'server.json'


def usb_inventory():
    """Current USB bus only; no RF driver is opened and no cached mount proves USB."""
    command = ['ioreg', '-p', 'IOUSB', '-w0'] if platform.system() == 'Darwin' else ['lsusb']
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=4)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'state': 'UNKNOWN', 'error': str(error), 'pluto': False, 'usrp': False}
    output = result.stdout
    return {'state': 'OBSERVED' if result.returncode == 0 else 'UNKNOWN', 'checked_utc': utc(),
            'method': command, 'pluto': 'PlutoSDR' in output or '0456:b673' in output.lower(),
            'usrp': 'USRP' in output or '2500:0020' in output.lower(), 'output': output[-12000:]}


def auto_receiver():
    if importlib.util.find_spec('numpy'):
        sys.path[:0] = [str(ROOT), str(ROOT / 'services' / 'sdr-engine')]
        from controlled_b200mini import b200mini_usb_identity
        if b200mini_usb_identity()['status'] in ('PRESENT', 'BOOTSTRAP'):
            return 'b200mini'
    inventory = usb_inventory()
    return ('usrp' if os.environ.get('DORAM_B200MINI_SERIAL') and inventory['usrp']
            and not inventory['pluto'] else 'pluto')


def live_lab(port):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/lab', timeout=3) as response:
            return json.load(response)
    except (OSError, ValueError):
        return {'radio': {'status': 'UNAVAILABLE', 'running': False, 'stale': True},
                'limitations': ['Backend absent ; aucune observation actuelle disponible.']}


def jsonprint(value):
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def run_tests():
    test_env = dict(os.environ, DORAM_B200MINI_SERIAL='0000000')
    result = 0
    for folder in ('application/tests', 'dashboard/tests', 'tests'):
        result |= subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', str(ROOT / folder), '-v'], cwd=ROOT, env=test_env).returncode
    result |= subprocess.run([sys.executable, '-m', 'compileall', '-q', str(ROOT / 'apps'), str(ROOT / 'services'), str(ROOT / 'packages')], cwd=ROOT).returncode
    node = shutil.which('node')
    if node:
        for path in sorted((ROOT / 'tests').glob('test_*.cjs')):
            result |= subprocess.run([node, str(path)], cwd=ROOT).returncode
    else:
        print('Node absent : tests JavaScript non exécutés.', file=sys.stderr)
        result |= 1
    return result


def verify_history():
    manifest = json.loads((ROOT / 'docs' / 'HISTORICAL_MANIFEST.json').read_text())
    failures = []
    # Legacy source can evolve; original captures, results and reports must not change.
    historical = [entry for entry in manifest['files'] if entry['path'].startswith(('donnees_originales/', 'application/results_', 'application/observatory_runs/', 'rapports/'))]
    for entry in historical:
        path = ROOT / entry['path']
        if not path.is_file() or digest(path) != entry['sha256']:
            failures.append(entry['path'])
    jsonprint({'checked': len(historical), 'modified_or_missing': failures, 'backup': manifest['backup']})
    return bool(failures)


def main():
    parser = argparse.ArgumentParser(description='DORaM ULTIMATE — plateforme SDR locale, réception seule')
    parser.add_argument('command', choices=('setup', 'doctor', 'test', 'demo', 'start', 'benchmark', 'report', 'stop', 'verify-history', 'validate'))
    parser.add_argument('--profile', choices=('autonomous',), default='autonomous', help='Profil de validation scientifique autonome')
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--native-only', action='store_true', help='Démarre en pause. Démarrer active le Wi-Fi et le BLE, sans acquisition SDR.')
    parser.add_argument('--receiver', choices=('auto', 'usrp', 'pluto', 'b200mini'), default=os.environ.get('DORAM_RECEIVER', 'auto'))
    parser.add_argument('--mode', choices=('REAL', 'SIMULATED', 'REPLAY'), help='Provenance explicite du rapport ou de la démonstration')
    parser.add_argument('--port', type=int, default=int(os.environ.get('DORAM_PORT', '8765')))
    parser.add_argument('--run-id')
    parser.add_argument('--mobile-ip', default=os.environ.get('DORAM_MOBILE_IP'),
                        help='Adresse IPv4 privée explicite pour accès téléphone HTTPS, désactivé par défaut')
    parser.add_argument('--mobile-port', type=int, default=8766)
    parser.add_argument('--discover', action='store_true', help='Découvrir les USRP USB sans acquisition RF')
    parser.add_argument('--install', action='store_true', help='Installer NumPy uniquement dans .venv isolé si nécessaire')
    args = parser.parse_args()
    if args.receiver == 'auto' and args.command in ('start', 'doctor'):
        args.receiver = auto_receiver()
    os.umask(0o077)
    if args.command == 'setup':
        if importlib.util.find_spec('numpy'):
            jsonprint({'ready': True, 'python': sys.executable, 'dependencies': 'NumPy disponible', 'uhd': 'optionnel en démo; utiliser environnement doram existant pour réception'})
            return 0
        if not args.install:
            print('NumPy absent. Utiliser conda activate doram ou ./doram setup --install pour créer .venv isolé.')
            return 1
        subprocess.run([sys.executable, '-m', 'venv', str(ROOT / '.venv')], check=True)
        subprocess.run([str(ROOT / '.venv/bin/python'), '-m', 'pip', 'install', '-r', str(ROOT / 'requirements.txt')], check=True)
        return 0
    if args.command == 'doctor':
        from hardware_manager import doctor
        jsonprint({**doctor(discover=args.discover), 'usb_inventory': usb_inventory(),
                   'selected_receiver': args.receiver, 'backend': live_lab(args.port).get('radio'),
                   'note': 'Pluto utilise IIO ; USRP B200mini utilise UHD. Les images UHD ne sont pas un prérequis Pluto.'})
        return 0
    if args.command == 'verify-history':
        return int(verify_history())
    if args.command == 'validate':
        sys.path.insert(0, str(ROOT / 'services/experiment-engine'))
        from autonomous_validation import run_autonomous_profile
        result = run_autonomous_profile(ROOT)
        jsonprint(result)
        return 0
    if args.command == 'test':
        return run_tests()
    if args.command == 'benchmark':
        from detection_engine import benchmark
        result = benchmark(seed=20261105, trials=25)
        import uuid
        result['id'] = 'benchmark_' + uuid.uuid4().hex
        result['created_utc'] = utc()
        (DATA / 'experiments').mkdir(exist_ok=True)
        write_json(DATA / 'experiments' / (result['id'] + '.json'), result)
        write_json(DATA / 'benchmark.json', result)
        jsonprint(result)
        return 0
    if args.command == 'report':
        if not args.run_id:
            from rescue_workflow import RescueWorkflow
            jsonprint(RescueWorkflow(ROOT).report(live_lab(args.port), args.mode or 'REAL'))
            return 0
        from report_engine import generate_report
        candidates = sorted(RUNS.glob('*/record.json'))
        record_file = RUNS / args.run_id / 'record.json' if args.run_id else (candidates[-1] if candidates else None)
        if record_file is None or not record_file.is_file():
            print('Aucune acquisition. Exécuter ./doram demo ou une capture depuis le site.')
            return 1
        if not record_file.resolve().is_relative_to(RUNS.resolve()):
            raise ValueError('Identifiant de campagne invalide')
        record = json.loads(record_file.read_text())
        folder = REPORTS / (record_file.parent.name + '_' + str(time.time_ns()))
        folder.mkdir(mode=0o700)
        jsonprint({'files': [str(p) for p in generate_report(record, folder)]})
        return 0
    if args.command == 'demo':
        from rescue_workflow import RescueWorkflow
        mode = args.mode or 'SIMULATED'
        if mode == 'REAL':
            raise ValueError('Démo : choisir SIMULATED ou REPLAY ; le direct reste dans ./doram start')
        record = RescueWorkflow(ROOT).demo(mode, live_lab(args.port).get('radio', {}).get('latest') if mode == 'REPLAY' else None)
        jsonprint({'id': record['id'], 'mode': record['mode'], 'report': record['report'], 'limitations': record.get('limitations')})
        print('Démonstration enregistrée. Interface : http://127.0.0.1:' + str(args.port) + '/rescue-os.html')
        return 0
    if args.command == 'stop':
        if not PID_FILE.is_file():
            print('Aucun serveur géré par ./doram start.')
            return 0
        state = json.loads(PID_FILE.read_text())
        # Verify the process command and startup metadata before signaling a PID.
        status = subprocess.run(['ps', '-p', str(state['pid']), '-o', 'command='], capture_output=True, text=True)
        if status.returncode or str(ROOT / 'packages' / 'shared' / 'cli.py') not in status.stdout or 'start' not in status.stdout:
            print('PID ancien ou différent; aucun signal envoyé.')
            PID_FILE.unlink(missing_ok=True)
            return 1
        try:
            os.kill(state['pid'], signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                running = json.loads(PID_FILE.read_text())
            except FileNotFoundError:
                break
            if running.get('pid') != state['pid']:
                break
            time.sleep(.1)
        else:
            print('Arrêt demandé. Le serveur termine encore ses écritures.', file=sys.stderr)
            return 1
        print('Serveur arrêté.')
        return 0
    if args.command == 'start':
        sys.path.insert(0, str(ROOT / 'apps' / 'api'))
        import server as backend
        from server import LocalServer, Handler, JOBS, POOL, log, stop_background_services
        url = f'http://127.0.0.1:{args.port}'
        try:
            server = LocalServer(('127.0.0.1', args.port), Handler)
        except OSError as error:
            if PID_FILE.is_file():
                saved = json.loads(PID_FILE.read_text())
                identity = subprocess.run(['ps', '-p', str(saved.get('pid', 0)), '-o', 'command='], capture_output=True, text=True)
                if saved.get('port') == args.port and str(ROOT / 'packages' / 'shared' / 'cli.py') in identity.stdout:
                    try:
                        with urllib.request.urlopen(url + '/api/status', timeout=2) as response:
                            running = json.load(response)
                            healthy = running.get('capabilities', {}).get('sdr_receive_only') is True
                        if healthy:
                            if bool(running['capabilities'].get('native_only')) != args.native_only:
                                print('Mode différent sur le serveur actif. Utiliser ./doram stop avant de le relancer.', file=sys.stderr)
                                return 1
                            active_receiver = running.get('active_receiver', 'usrp')
                            if not args.native_only and active_receiver != args.receiver:
                                print('Un autre récepteur est sélectionné. Utiliser ./doram stop avant de le relancer.', file=sys.stderr)
                                return 1
                            print('DORaM est déjà actif : ' + url)
                            if args.mobile_ip:
                                print('Pour activer l’accès mobile, relancer le serveur avec --mobile-ip après ./doram stop.', file=sys.stderr)
                                return 1
                            if not args.no_browser:
                                webbrowser.open(url + '/rescue-os.html')
                            return 0
                    except (OSError, ValueError):
                        pass
            print(f'Port {args.port} indisponible : {error}. Utiliser --port ou ./doram stop.', file=sys.stderr)
            return 1
        write_json(PID_FILE, {'pid': os.getpid(), 'port': args.port, 'created_utc': utc()})
        mobile = None
        def stop(signum, frame):
            for job in JOBS.values():
                job['stop_event'].set()
            stop_background_services(wait=False)
            # shutdown must run outside serve_forever thread.
            threading.Thread(target=server.shutdown, daemon=True).start()
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        if not args.no_browser:
            threading.Timer(.6, lambda: webbrowser.open(url + '/rescue-os.html')).start()
        backend.NATIVE_ONLY = args.native_only
        backend.ACTIVE_RECEIVER = args.receiver
        backend.receiver_positioning().start()
        log('DORaM ULTIMATE : ' + url + ' · CTRL+C pour arrêter · SDR en réception seule')
        try:
            if args.mobile_ip:
                from secure_mobile import start_mobile
                mobile = start_mobile(ROOT, args.mobile_ip, port=args.mobile_port, upstream_port=args.port)
                print('Accès mobile local HTTPS : ' + mobile.url, flush=True)
                print('Certificat SHA-256 : ' + mobile.certificate_fingerprint, flush=True)
                print('Certificat public : ' + str(mobile.certificate_path), flush=True)
                # Keep the pairing code out of application journals and reports.
                if sys.stdout.isatty():
                    print('Code téléphone (une utilisation, 10 min) : ' + mobile.pairing_code, flush=True)
                else:
                    print('Code non affiché hors terminal interactif. Relancer dans un terminal pour appairer le téléphone.', flush=True)
            server.serve_forever(poll_interval=.2)
        finally:
            if mobile is not None:
                mobile.stop()
            for job in JOBS.values():
                job['stop_event'].set()
            stop_background_services()
            server.server_close()
            POOL.shutdown(wait=True, cancel_futures=True)
            if PID_FILE.exists() and json.loads(PID_FILE.read_text()).get('pid') == os.getpid():
                PID_FILE.unlink()
        return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, RuntimeError, ImportError, OSError) as error:
        print('[DORaM] ' + str(error), file=sys.stderr)
        raise SystemExit(1)

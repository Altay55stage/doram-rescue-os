"""Opt-in TLS LAN gateway. The radio API remains bound to loopback."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import hashlib
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import ipaddress
import re
from pathlib import Path
import secrets
import shutil
import ssl
import subprocess
import threading
import time
from urllib.parse import parse_qs, urlsplit

MAX_BODY = 1024 * 1024
MAX_RESPONSE = 32 * 1024 * 1024
COOKIE = 'doram_mobile'


def private_ipv4(value, *, allow_loopback=False):
    address = ipaddress.ip_address(value)
    ranges = ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')
    allowed = address.version == 4 and any(address in ipaddress.ip_network(r) for r in ranges)
    if allow_loopback and address == ipaddress.ip_address('127.0.0.1'):
        allowed = True
    if not allowed:
        raise ValueError('Adresse IPv4 privée explicite requise (10/8, 172.16/12 ou 192.168/16)')
    return str(address)


def certificate(root, address):
    """Generate a certificate for this exact IP, without downloading or installing trust."""
    openssl = shutil.which('openssl')
    if not openssl:
        raise RuntimeError('openssl absent : accès mobile TLS indisponible')
    folder = Path(root) / 'data' / 'mobile_tls' / address
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    key, cert = folder / 'key.pem', folder / 'cert.pem'
    # Reuse only a matching unexpired certificate. No passive trust installation.
    valid = False
    if key.is_file() and cert.is_file():
        check = subprocess.run([openssl, 'x509', '-in', str(cert), '-noout', '-checkend', '86400'],
                               capture_output=True, timeout=5)
        san = subprocess.run([openssl, 'x509', '-in', str(cert), '-noout', '-text'],
                             capture_output=True, text=True, timeout=5)
        valid = check.returncode == 0 and re.search(r'IP Address:' + re.escape(address) + r'(?:\s|,|$)', san.stdout) is not None
    if not valid:
        config = folder / 'openssl.cnf'
        config.write_text('[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n'
                          '[dn]\nCN=DORaM local mobile\n[ext]\n'
                          f'subjectAltName=IP:{address}\nbasicConstraints=critical,CA:FALSE\n'
                          'keyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n')
        subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-sha256', '-nodes',
                        '-days', '30', '-keyout', str(key), '-out', str(cert), '-config', str(config)],
                       check=True, capture_output=True, timeout=20)
    key.chmod(0o600)
    cert.chmod(0o600)
    der = ssl.PEM_cert_to_DER_cert(cert.read_text())
    return cert, key, hashlib.sha256(der).hexdigest()


class Gateway(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 8
    allow_reuse_address = True

    def __init__(self, address, upstream_port, *, test_loopback=False):
        private_ipv4(address[0], allow_loopback=test_loopback)
        if not 1 <= upstream_port <= 65535 or not (1 <= address[1] <= 65535 or test_loopback and address[1] == 0):
            raise ValueError('Port invalide')
        self.upstream_port = upstream_port
        self.pairing_code = secrets.token_urlsafe(16)
        self.pairing_deadline = time.monotonic() + 600
        self.sessions = {}
        self.attempts = deque(maxlen=32)
        self.state_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(address, Handler)
        self.host = f'{address[0]}:{self.server_port}'
        self.origin = 'https://' + self.host

    def get_request(self):
        connection, address = self.socket.accept()
        connection.settimeout(5)
        try:
            return self.tls_context.wrap_socket(connection, server_side=True), address
        except BaseException:
            connection.close()
            raise

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = 'DORaM-Mobile'
    sys_version = ''
    protocol_version = 'HTTP/1.0'

    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_message(self, *_):
        # Never log cookies, form contents, URLs or pairing secrets.
        pass

    def reply(self, status, data=b'', kind='text/plain; charset=utf-8', headers=()):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def boundary(self):
        parts = urlsplit(self.path)
        if parts.scheme or parts.netloc or not self.path.startswith('/') or self.path.startswith('//'):
            self.reply(400, b'Requete relative requise')
            return False
        if len(self.headers.get_all('Host', [])) != 1 or self.headers.get('Host') != self.server.host:
            self.reply(403, b'Hote refuse')
            return False
        origin = self.headers.get('Origin')
        if origin is not None and origin != self.server.origin:
            self.reply(403, b'Origine refusee')
            return False
        if self.headers.get('Sec-Fetch-Site') == 'cross-site':
            self.reply(403, b'Requete intersite refusee')
            return False
        if self.command == 'POST' and origin != self.server.origin:
            self.reply(403, b'Origine explicite requise')
            return False
        if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) > 1:
            self.reply(400, b'Encodage refuse')
            return False
        return True

    def authenticated(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get('Cookie', ''))
            token = cookie[COOKIE].value
        except (KeyError, ValueError, CookieError):
            return False
        now = time.monotonic()
        with self.server.state_lock:
            self.server.sessions = {key: expiry for key, expiry in self.server.sessions.items() if expiry > now}
            return token in self.server.sessions

    def body(self, maximum=MAX_BODY):
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            raise ValueError('Longueur invalide') from None
        if not 0 <= length <= maximum:
            raise ValueError('Corps trop volumineux')
        data = self.rfile.read(length)
        if len(data) != length:
            raise ValueError('Corps incomplet')
        return data

    def login(self):
        page = b'''<!doctype html><html lang="fr"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>DORaM : connexion locale</title><h1>DORaM Rescue OS</h1><p>Connexion locale chiffree. Saisissez le code affiche sur le Mac. Le code expire apres dix minutes et ne fonctionne qu'une fois.</p><form action="/mobile/pair" method="post"><label>Code de connexion <input name="code" type="password" required maxlength="64" autocomplete="one-time-code"></label><button>Connecter ce telephone</button></form></html>'''
        self.reply(200, page, 'text/html; charset=utf-8')

    def do_GET(self):
        if not self.boundary():
            return
        if not self.authenticated():
            if urlsplit(self.path).path.startswith('/api/'):
                return self.reply(401, b'{"error":"Session mobile requise"}', 'application/json')
            return self.login()
        self.proxy()

    def do_POST(self):
        if not self.boundary():
            return
        try:
            if self.path == '/mobile/pair':
                now = time.monotonic()
                with self.server.state_lock:
                    attempts = self.server.attempts
                    while attempts and attempts[0] < now - 60:
                        attempts.popleft()
                    if len(attempts) >= 10:
                        return self.reply(429, b'Trop de tentatives ; attendre une minute')
                    attempts.append(now)
                    if self.headers.get('Content-Type', '').split(';')[0] != 'application/x-www-form-urlencoded':
                        return self.reply(415, b'Formulaire requis')
                    params = parse_qs(self.body(256).decode('utf-8'), max_num_fields=2)
                    code = params.get('code', [''])[0]
                    if (not self.server.pairing_code or now > self.server.pairing_deadline or
                            not secrets.compare_digest(code, self.server.pairing_code)):
                        return self.reply(403, b'Code invalide ou expire ; relancer acces mobile sur Mac')
                    token = secrets.token_urlsafe(32)
                    self.server.sessions[token] = now + 8 * 3600
                    self.server.pairing_code = None
                return self.reply(303, headers=[('Location', '/rescue-os.html'),
                    ('Set-Cookie', f'{COOKIE}={token}; Path=/; Max-Age=28800; HttpOnly; Secure; SameSite=Strict')])
            if not self.authenticated():
                return self.reply(401, b'Session mobile requise')
            self.proxy(self.body())
        except (ValueError, UnicodeError) as error:
            self.reply(400, str(error).encode())

    def proxy(self, body=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.upstream_port, timeout=30)
        try:
            headers = {'Host': f'127.0.0.1:{self.server.upstream_port}',
                       'Origin': f'http://127.0.0.1:{self.server.upstream_port}',
                       'Sec-Fetch-Site': 'same-origin'}
            for name in ('Content-Type', 'Accept', 'Range'):
                if self.headers.get(name):
                    headers[name] = self.headers[name]
            connection.request(self.command, self.path, body=body, headers=headers)
            response = connection.getresponse()
            expected = response.length
            data = response.read(MAX_RESPONSE + 1)
            if len(data) > MAX_RESPONSE:
                return self.reply(502, b'Reponse trop volumineuse pour acces mobile')
            if expected is not None and len(data) != expected:
                return self.reply(502, b'Reponse locale incomplete ; aucune mesure actuelle')
        except (OSError, http.client.HTTPException):
            return self.reply(502, b'Backend local indisponible ; aucune mesure actuelle')
        finally:
            connection.close()

        try:
            self.send_response(response.status)
            allowed = {'content-type', 'content-disposition', 'content-security-policy', 'x-content-type-options',
                       'accept-ranges', 'content-range'}
            for name, value in response.getheaders():
                if name.lower() in allowed:
                    self.send_header(name, value)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            # The downstream peer can disappear after headers are sent.
            self.close_connection = True


@dataclass
class MobileAccess:
    server: Gateway
    thread: threading.Thread
    pairing_code: str
    certificate_path: Path
    certificate_fingerprint: str

    @property
    def url(self):
        return self.server.origin

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


def start_mobile(root, bind_ip, port=8766, upstream_port=8765, *, _test_loopback=False):
    address = private_ipv4(bind_ip, allow_loopback=_test_loopback)
    cert, key, fingerprint = certificate(root, address)
    server = Gateway((address, port), upstream_port, test_loopback=_test_loopback)
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        server.tls_context = context
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .2},
                                  name='doram-mobile-tls', daemon=True)
        thread.start()
        return MobileAccess(server, thread, server.pairing_code, cert, fingerprint)
    except BaseException:
        server.server_close()
        raise

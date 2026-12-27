"""TLS/pairing/CSRF gateway tests use loopback fixtures, never expose a LAN socket."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
from pathlib import Path
import shutil
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/mobile-access'))
from secure_mobile import private_ipv4, start_mobile


class Backend(BaseHTTPRequestHandler):
    seen = []
    def log_message(self, *_): pass
    def do_GET(self): self.respond()
    def do_POST(self): self.respond()
    def respond(self):
        if self.path == '/api/truncated':
            payload = b'{"ok":true}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload) + 10))
            self.end_headers()
            self.wfile.write(payload)
            return
        data = self.rfile.read(int(self.headers.get('Content-Length', '0')))
        self.seen.append({'host': self.headers.get('Host'), 'origin':self.headers.get('Origin'),
                          'cookie':self.headers.get('Cookie'), 'body':data.decode(), 'path':self.path})
        payload=json.dumps(self.seen[-1]).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(payload)))
        self.end_headers();self.wfile.write(payload)


class Mobile(unittest.TestCase):
    def test_only_explicit_private_ipv4(self):
        for value in ('0.0.0.0','127.0.0.1','169.254.1.1','8.8.8.8','100.64.0.1','::1','localhost','224.1.1.1','192.0.2.1'):
            with self.subTest(value=value), self.assertRaises(ValueError): private_ipv4(value)
        for value in ('10.0.0.2','172.16.0.2','172.31.255.254','192.168.1.2'):
            self.assertEqual(private_ipv4(value),value)

    @unittest.skipUnless(shutil.which('openssl'), 'openssl required for local TLS fixture')
    def test_tls_pairing_authenticated_proxy_and_boundary(self):
        with tempfile.TemporaryDirectory() as temporary:
            backend=ThreadingHTTPServer(('127.0.0.1',0),Backend)
            worker=threading.Thread(target=backend.serve_forever,daemon=True);worker.start()
            access=start_mobile(temporary,'127.0.0.1',port=0,upstream_port=backend.server_port,_test_loopback=True)
            context=ssl.create_default_context(cafile=str(access.certificate_path))
            def call(method,path='/',body=None,headers=None):
                connection=http.client.HTTPSConnection('127.0.0.1',access.server.server_port,context=context,timeout=5)
                connection.request(method,path,body=body,headers=headers or {})
                response=connection.getresponse();data=response.read();out=(response.status,dict(response.getheaders()),data)
                connection.close();return out
            try:
                self.assertEqual(access.certificate_path.stat().st_mode & 0o777,0o600)
                status,headers,data=call('GET')
                self.assertEqual(status,200);self.assertIn(b'/mobile/pair',data)
                self.assertNotIn(access.pairing_code.encode(),data)
                self.assertEqual(call('GET','/api/lab')[0],401)
                self.assertEqual(call('GET',headers={'Host':'evil.test'})[0],403)
                self.assertEqual(call('GET',headers={'Origin':'https://evil.test'})[0],403)
                self.assertEqual(call('GET',headers={'Sec-Fetch-Site':'cross-site'})[0],403)
                self.assertEqual(call('POST','/mobile/pair',b'code=x',{'Content-Type':'application/x-www-form-urlencoded'})[0],403)
                pairing_headers={'Origin':access.url,'Content-Type':'application/x-www-form-urlencoded'}
                status,headers,_=call('POST','/mobile/pair',urlencode({'code':access.pairing_code}),pairing_headers)
                self.assertEqual(status,303)
                cookie=headers['Set-Cookie'];self.assertIn('HttpOnly',cookie);self.assertIn('Secure',cookie);self.assertIn('SameSite=Strict',cookie)
                authenticated={'Cookie':cookie.split(';')[0]}
                status,_,data=call('GET','/api/lab',headers=authenticated)
                self.assertEqual(status,200);record=json.loads(data)
                self.assertEqual(record['host'],f'127.0.0.1:{backend.server_port}')
                self.assertEqual(record['origin'],f'http://127.0.0.1:{backend.server_port}')
                self.assertIsNone(record['cookie'])
                status, _, data = call('GET', '/api/truncated', headers=authenticated)
                self.assertEqual(status, 502)
                self.assertIn(b'Reponse locale incomplete', data)
                self.assertEqual(call('POST','/api/control',b'{}',authenticated)[0],403)
                status,_,data=call('POST','/api/control',b'{}',{**authenticated,'Origin':access.url,'Content-Type':'application/json'})
                self.assertEqual(status,200);self.assertEqual(json.loads(data)['body'],'{}')
                self.assertEqual(call('POST','/mobile/pair',urlencode({'code':access.pairing_code}),pairing_headers)[0],403)
                self.assertEqual(call('POST','/api/control',headers={**authenticated,'Origin':access.url,'Content-Length':'1048577'})[0],400)
                self.assertEqual(call('GET','http://evil.test/api',headers=authenticated)[0],400)
                with access.server.state_lock:
                    access.server.sessions={key:time.monotonic()-1 for key in access.server.sessions}
                self.assertEqual(call('GET','/api/lab',headers=authenticated)[0],401)
                self.assertEqual(len(access.certificate_fingerprint),64)
            finally:
                access.stop();backend.shutdown();backend.server_close();worker.join(timeout=2)

    @unittest.skipUnless(shutil.which('openssl'), 'openssl required for local TLS fixture')
    def test_pairing_expiry_rate_limit_and_backend_down(self):
        with tempfile.TemporaryDirectory() as temporary:
            access=start_mobile(temporary,'127.0.0.1',port=0,upstream_port=1,_test_loopback=True)
            context=ssl.create_default_context(cafile=str(access.certificate_path))
            def call(code):
                connection=http.client.HTTPSConnection('127.0.0.1',access.server.server_port,context=context,timeout=5)
                connection.request('POST','/mobile/pair',urlencode({'code':code}),{'Origin':access.url,'Content-Type':'application/x-www-form-urlencoded'})
                response=connection.getresponse();response.read();status=response.status;connection.close();return status
            try:
                access.server.pairing_deadline=time.monotonic()-1
                self.assertEqual(call(access.pairing_code),403)
                access.server.pairing_deadline=time.monotonic()+60
                for _ in range(9):self.assertEqual(call('wrong'),403)
                self.assertEqual(call(access.pairing_code),429)
                access.server.attempts.clear()
                connection=http.client.HTTPSConnection('127.0.0.1',access.server.server_port,context=context,timeout=5)
                connection.request('POST','/mobile/pair',urlencode({'code':access.pairing_code}),{'Origin':access.url,'Content-Type':'application/x-www-form-urlencoded'})
                response=connection.getresponse();cookie=response.getheader('Set-Cookie').split(';')[0];response.read();connection.close()
                connection=http.client.HTTPSConnection('127.0.0.1',access.server.server_port,context=context,timeout=5)
                connection.request('GET','/api/lab',headers={'Cookie':cookie})
                response=connection.getresponse();self.assertEqual(response.status,502);self.assertIn(b'Backend local indisponible',response.read());connection.close()
            finally:access.stop()


    @unittest.skipUnless(shutil.which('openssl'), 'openssl required for local TLS fixture')
    def test_gateway_with_actual_application_handler_without_rf(self):
        sys.path.insert(0,str(ROOT/'apps/api'))
        import server as application
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(application,'start_background_services',side_effect=AssertionError('RF forbidden')), \
             mock.patch.object(application,'lab_snapshot',return_value={'radio':{'status':'UNAVAILABLE','stale':True},'fixture':'NO_RF'}), \
             mock.patch.object(application,'rescue_workflow') as workflow:
            workflow.return_value.snapshot.return_value={'demo':None,'report':None}
            backend=application.LocalServer(('127.0.0.1',0),application.Handler)
            worker=threading.Thread(target=backend.serve_forever,daemon=True);worker.start()
            access=start_mobile(temporary,'127.0.0.1',port=0,upstream_port=backend.server_port,_test_loopback=True)
            context=ssl.create_default_context(cafile=str(access.certificate_path))
            def call(method,path,body=None,headers=None):
                connection=http.client.HTTPSConnection('127.0.0.1',access.server.server_port,context=context,timeout=5)
                connection.request(method,path,body=body,headers=headers or {})
                response=connection.getresponse();data=response.read();out=(response.status,dict(response.getheaders()),data)
                connection.close();return out
            try:
                self.assertEqual(call('GET','/api/rescue-os')[0],401)
                status,_,data=call('GET','/rescue-os.js')
                self.assertEqual(status,200);self.assertIn(b'form action=',data) # login, no JS exposed
                status,headers,_=call('POST','/mobile/pair',urlencode({'code':access.pairing_code}),
                    {'Origin':access.url,'Content-Type':'application/x-www-form-urlencoded'})
                self.assertEqual(status,303)
                authenticated={'Cookie':headers['Set-Cookie'].split(';')[0]}
                for path,marker in (('/rescue-os.html',b'DORaM Rescue OS'),('/rescue-os.js',b'/api/rescue-os'),
                                    ('/rescue-os.css',b'body'),('/simple.html',b'html')):
                    with self.subTest(path=path):
                        status,headers,data=call('GET',path,headers=authenticated)
                        self.assertEqual(status,200);self.assertIn(marker,data)
                        self.assertIn("script-src 'self'",headers['Content-Security-Policy'])
                status,_,data=call('GET','/api/rescue-os',headers=authenticated)
                self.assertEqual(status,200);self.assertEqual(json.loads(data)['lab']['fixture'],'NO_RF')
                status,_,data=call('GET','/api/status',headers=authenticated)
                self.assertEqual(status,200);self.assertTrue(json.loads(data)['capabilities']['sdr_receive_only'])
                self.assertEqual(call('GET','/api/status',headers={**authenticated,'Origin':'https://foreign.invalid'})[0],403)
                application.start_background_services.assert_not_called()
            finally:
                access.stop();backend.shutdown();backend.server_close();worker.join(timeout=2)


if __name__=='__main__':unittest.main()

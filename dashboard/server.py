#!/usr/bin/env python3
"""DORaM Observatory: local, read-only RF research dashboard + bounded receive-only acquisition.
No device identification, distance, bearing, tracking, decoding, or TX is inferred.
"""
import csv, json, os, sys, time, threading, traceback, hashlib
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone
import numpy as np
ROOT=Path(__file__).resolve().parent.parent
APP=ROOT/'application'; STATIC=Path(__file__).parent/'static'
sys.path.insert(0,str(APP/'src'))
from doram import capture,spectrum,detect_three,synthetic
RUNS=APP/'observatory_runs'; RUNS.mkdir(exist_ok=True)
LOCK=threading.Lock()
BANDS={'fm':[(99.8e6,'FM 99.8 MHz'),(100e6,'FM 100 MHz'),(100.2e6,'FM 100.2 MHz')], 'wifi':[(2412e6,'Wi-Fi Ch 1'),(2437e6,'Wi-Fi Ch 6'),(2462e6,'Wi-Fi Ch 11')], 'ble':[(2402e6,'BLE 37'),(2426e6,'BLE 38'),(2480e6,'BLE 39')]}
STATE={'active':False,'last_error':None,'last_run':None}
def ident(o): return {k:o.get(k) for k in ('id','created','mode','antenna','group','gain_db','samples','notes')}
def collect_runs():
    arr=[]
    for d in sorted(RUNS.glob('*'),reverse=True)[:70]:
        p=d/'record.json'
        if p.is_file():
            try: arr.append(json.loads(p.read_text()))
            except Exception: pass
    return arr

def historic():
    out=[]
    for dirname in ['results_v05','results_v04','results','results_v03']:
        base=APP/dirname
        if not base.is_dir(): continue
        for f in sorted(base.glob('*/summary.json'),reverse=True)[:6]:
            try:
                summary=json.loads(f.read_text())
                p=f.parent/'protocol.json'
                settings=json.loads(p.read_text()) if p.exists() else {}
                out.append({'folder':str(f.parent.relative_to(ROOT)),'mode':settings.get('mode','UNKNOWN'),'name':f.parent.name,'summary':summary})
            except Exception: pass
    return out[:18]

def jsonwrite(f,obj): f.write_text(json.dumps(obj,ensure_ascii=False,indent=2))
def run_scan(group,antenna,gain,demo):
    if group not in BANDS: raise ValueError('Invalid group')
    if not 0<=gain<=50: raise ValueError('Gain outside range 0..50 dB')
    if not isinstance(antenna,str) or not (1<=len(antenna)<=75): raise ValueError('Antenna label required')
    now=datetime.now(timezone.utc)
    identi=now.strftime('%Y%m%dT%H%M%S%fZ')+'_'+('DEMO' if demo else 'RX')
    folder=RUNS/identi;folder.mkdir()
    rows=[]
    # Keep near-center rejection and preserve per-capture settings; max 750k samples all frequencies.
    for frequency,name in BANDS[group]:
        rate=1_000_000.0; n=250_000
        iq=synthetic(rate,n) if demo else capture(rate,frequency,gain,'RX2',n)
        if len(iq)!=n: raise RuntimeError(f'Incomplete capture: {len(iq)}/{n}')
        iq=np.asarray(iq,dtype=np.complex64)
        iq.tofile(folder/(str(int(frequency))+'.iq.complex64'))
        offsets,db=spectrum(iq,rate)
        masks,local,floor=detect_three(db)
        valid=(np.abs(offsets)>20_000)&(np.abs(offsets)<0.44*rate)
        residual=np.where(valid,db-local,-1e9)
        order=np.argsort(residual)[::-1][:5]
        peaks=[{'mhz':round((frequency+float(offsets[i]))/1e6,5),'above_local_noise_db':round(float(residual[i]),2)} for i in order]
        rows.append({'label':name,'frequency_mhz':frequency/1e6,'max_excess_db':round(float(np.max(residual)),2),'noise_median_relative_db':round(float(floor),2),'rms':round(float(np.sqrt(np.mean(np.abs(iq)**2))),7),'zero_fraction':round(float(np.mean(iq==0)),5),'flagged_bins':{k:int(np.sum(v&valid)) for k,v in masks.items()},'peaks':peaks,'data':'RF energy only — not identified device or protocol'})
    obj={'id':identi,'created':now.isoformat(),'mode':'SIMULATION' if demo else 'RECEPTION_PASSIVE','antenna':antenna,'antenna_characterized':False,'group':group,'gain_db':gain,'samples':250000*len(rows),'sample_rate_sps':1e6,'duration_s_per_frequency':.25,'notes':'RSSI/dB relative not calibrated; scan is sequential, not simultaneous; no device/position/bearing inferred.','rows':rows}
    jsonwrite(folder/'record.json',obj)
    jsonwrite(folder/'manifest.json',{'id':identi,'sha256':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.glob('*.complex64')}})
    return obj

class Handler(SimpleHTTPRequestHandler):
    def __init__(self,*args,**kwargs): super().__init__(*args,directory=str(STATIC),**kwargs)
    def log_message(self,fmt,*args): print('[DORaM]',fmt%args)
    def respond(self,obj,status=200):
        payload=json.dumps(obj,ensure_ascii=False,allow_nan=False).encode()
        self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(payload)));self.end_headers();self.wfile.write(payload)
    def do_GET(self):
        path=urlparse(self.path).path
        if path=='/api/status':return self.respond({'status':STATE,'runs':collect_runs()[:20],'history':historic(),'bands':BANDS})
        if path=='/api/capabilities':return self.respond({'actual':['USB UHD SDR RX samples','FFT','relative energy','three spectral heuristics','historical imports'],'not_available':['phone identity','phone distance','bearing from a single omnidirectional antenna','live 3D human image','Wi-Fi CSI from this RF spectrum alone','Wi-Fi/BLE protocol decoding']})
        if path.startswith('/api/run/'):
            run_id=path.split('/')[-1]
            if not run_id.isascii() or not all(c.isalnum() or c in '_-' for c in run_id):return self.respond({'error':'bad id'},400)
            p=RUNS/run_id/'record.json'
            if not p.exists():return self.respond({'error':'not found'},404)
            return self.respond(json.loads(p.read_text()))
        return super().do_GET()
    def do_POST(self):
        if urlparse(self.path).path!='/api/scan':return self.respond({'error':'not found'},404)
        if self.headers.get('Origin') not in (None,'http://127.0.0.1:8765','http://localhost:8765'):return self.respond({'error':'Origin rejected'},403)
        try:
            ln=int(self.headers.get('Content-Length','0'))
            if ln<1 or ln>4096:return self.respond({'error':'Request too large/empty'},400)
            obj=json.loads(self.rfile.read(ln))
            if not LOCK.acquire(False):return self.respond({'error':'Another scan is running'},409)
            try:
                STATE['active']=True;STATE['last_error']=None
                group=obj.get('group','wifi'); gain=float(obj.get('gain',20)); ant=obj.get('antenna','ANTENNE_NON_CARACTERISEE');demo=obj.get('demo',True)
                if type(demo) is not bool: raise ValueError('demo must be boolean')
                result=run_scan(group,ant,gain,demo)
                STATE['last_run']=result['id']
            finally:
                STATE['active']=False;LOCK.release()
            return self.respond({'ok':True,'run':result})
        except Exception as e:
            STATE['last_error']=str(e)
            return self.respond({'ok':False,'error':str(e),'detail':'Check terminal log and UHD_IMAGES_DIR; no RF transmission was made.'},500)

if __name__=='__main__':
    os.environ.setdefault('UHD_IMAGES_DIR','/opt/homebrew/opt/uhd/share/uhd/images')
    server=ThreadingHTTPServer(('127.0.0.1',8765),Handler)
    print('DORaM Observatory — http://127.0.0.1:8765 — local only, receive only',flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass

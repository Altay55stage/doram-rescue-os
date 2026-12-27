"""Optional GNU Radio 802.11a/g receive-only offline metadata decoder.

Uses only the RX half of bastibl/gr-ieee802-11's canonical wifi_phy_hier.grc.
No RF hardware is initialized; no payload, address, SSID or private content is
persisted. A validated frame establishes a protocol, not a phone or person.
"""
from __future__ import annotations
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[2]
PREFIX=ROOT/'.local'/'radio-modules'


def environment():
    env=dict(os.environ)
    env['PYTHONPATH']=str(PREFIX/'python')+os.pathsep+env.get('PYTHONPATH','')
    for key in ('DYLD_FALLBACK_LIBRARY_PATH','LD_LIBRARY_PATH'):
        env[key]=str(PREFIX/'lib')+os.pathsep+str(Path(sys.prefix)/'lib')+os.pathsep+env.get(key,'')
    return env


def doctor():
    code='import json;from gnuradio import gr;import ieee802_11,foo;print(json.dumps({"gr":gr.version(),"ieee802_11":ieee802_11.__file__,"foo":foo.__file__,"sync_short":hasattr(ieee802_11,"sync_short")}))'
    try:
        check=subprocess.run([sys.executable,'-c',code],env=environment(),capture_output=True,text=True,timeout=15)
        info=json.loads(check.stdout.strip().splitlines()[-1]) if check.returncode==0 else {}
        ready=check.returncode==0 and info.get('sync_short') is True
        error=None if ready else check.stderr[-3000:]
    except (OSError,subprocess.SubprocessError,ValueError,IndexError) as exc:
        ready=False; info={}; error=str(exc)
    receipt=ROOT/'.local'/'receipts'/'wifi-build.json'
    return {'available':ready,'status':'READY_OFFLINE_RX' if ready else 'UNAVAILABLE',
            'prefix':str(PREFIX),'runtime':info,'error':error,
            'build_receipt':str(receipt) if receipt.is_file() else None,
            'supported_protocols':['IEEE802.11a/g OFDM legacy frames'],
            'required_sample_rate_sps':20_000_000,'hardware_test':'NOT_VALIDATED',
            'device_type':'UNKNOWN','distance_m':None,
            'limits':['Offline frame metadata decoding is not physical device classification.',
                      '1 MS/s slices cannot decode a full 20 MHz 802.11a/g channel.',
                      'No decoding guarantee for 802.11b, HT/VHT/HE/EHT frames, weak signals or missed bursts.']}


def frame_summary(frame):
    """Consume only frame-control bytes; never return addresses or payload."""
    if len(frame)<2:
        return None
    control=int(frame[0])|(int(frame[1])<<8)
    if control&3:
        return None
    kind=(control>>2)&3;subtype=(control>>4)&15
    names={0:'MANAGEMENT',1:'CONTROL',2:'DATA',3:'EXTENSION'}
    role='UNKNOWN'
    if kind==0 and subtype==8:
        role='ACCESS_POINT_ROLE_ADVERTISED'
    elif kind==0 and subtype==4:
        role='STATION_ROLE_ADVERTISED'
    return {'protocol':'IEEE802.11_OFDM_CRC_VALIDATED','frame_type':names[kind],
            'subtype':subtype,'advertised_role':role,'device_type':'UNKNOWN',
            'distance_m':None,'payload_saved':False,'identifiers_saved':False}


def decode_file(path, sample_rate_sps, frequency_hz, timeout_s=30, mode='UNKNOWN'):
    """Run bounded offline decoding in a separate process, return aggregate types."""
    for name,value in (('sample_rate_sps',sample_rate_sps),('frequency_hz',frequency_hz),('timeout_s',timeout_s)):
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<=0:
            raise ValueError(name+' must be positive finite')
    if abs(sample_rate_sps-20_000_000)>1:
        raise ValueError('20 MS/s full-channel capture required; narrowband energy scans cannot be decoded')
    if mode not in ('REAL','SIMULATED','UNKNOWN'):
        raise ValueError('explicit REAL/SIMULATED/UNKNOWN provenance required')
    source=Path(path).resolve()
    if not source.is_file() or source.stat().st_size%8 or source.stat().st_size<8192:
        raise ValueError('complete little-endian complex64 IQ file required')
    if source.stat().st_size>512*1024*1024:
        raise ValueError('offline decoder input limited to 512 MiB per invocation')
    if not 1<=timeout_s<=120:
        raise ValueError('timeout_s must be from 1 to 120 seconds')
    with tempfile.TemporaryDirectory(prefix='doram-wifi-') as directory:
        output=Path(directory)/'result.json'
        command=[sys.executable,str(Path(__file__).resolve()),'--worker',str(source),str(output),str(frequency_hz)]
        try:
            result=subprocess.run(command,env=environment(),capture_output=True,text=True,timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError('Offline decoder timed out; worker stopped, raw capture unchanged') from exc
        if result.returncode or not output.is_file():
            raise RuntimeError('Offline decoder unavailable or failed: '+result.stderr[-2000:])
        record=json.loads(output.read_text())
        record['mode']=mode
        record['status']='PROTOCOL_OBSERVED' if record['decoded_frames'] else 'NO_VALIDATED_FRAMES'
        record['frequency_hz']=frequency_hz
        record['sample_rate_sps']=sample_rate_sps
        record['device_type']='UNKNOWN';record['distance_m']=None
        record['limits']=['Zero validated frames does not prove no radio or device is present.',
                          'CRC-validated 802.11 frames establish protocol only, not unique physical-device identity.',
                          'Reported access-point/station roles are frame semantics, not verified device models.']
        return record


def _worker(source, output, frequency):
    sys.path.insert(0,str(PREFIX/'python'))
    from gnuradio import gr,blocks,fft
    import pmt
    import ieee802_11 as wifi
    from collections import Counter
    class MetadataSink(gr.basic_block):
        def __init__(self):
            gr.basic_block.__init__(self,name='DORaM metadata only',in_sig=None,out_sig=None)
            self.counts=Counter();self.roles=Counter();self.total=0
            self.message_port_register_in(pmt.intern('in'))
            self.set_msg_handler(pmt.intern('in'),self.receive)
        def receive(self,message):
            payload=pmt.cdr(message)
            if not pmt.is_blob(payload):return
            # The decoder emits CRC-checked MAC bytes; inspect only frame control.
            # Other bytes exist transiently in memory and are discarded here.
            view=pmt.to_python(payload)
            summary=frame_summary(view)
            if summary:
                self.total+=1
                self.counts[summary['frame_type']+':'+str(summary['subtype'])]+=1
                self.roles[summary['advertised_role']]+=1
    top=gr.top_block('DORaM receive-only offline 802.11 decoder')
    src=blocks.file_source(gr.sizeof_gr_complex,source,False)
    delay16=blocks.delay(gr.sizeof_gr_complex,16)
    conjugate=blocks.conjugate_cc();multiply=blocks.multiply_cc()
    correlation=blocks.moving_average_cc(48,1,4000)
    magnitude=blocks.complex_to_mag(1)
    power=blocks.complex_to_mag_squared(1)
    power_average=blocks.moving_average_ff(64,1,4000)
    divide=blocks.divide_ff()
    short=wifi.sync_short(.56,2,False,False)
    delay320=blocks.delay(gr.sizeof_gr_complex,320)
    long=wifi.sync_long(320,False,False)
    vector=blocks.stream_to_vector(gr.sizeof_gr_complex,64)
    transform=fft.fft_vcc(64,True,[1.0]*64,True,1)
    equalizer=wifi.frame_equalizer(wifi.LS,frequency,20e6,False,False)
    decoder=wifi.decode_mac(False,False)
    sink=MetadataSink()
    top.connect(src,delay16,conjugate,(multiply,1))
    top.connect(src,(multiply,0));top.connect(multiply,correlation,magnitude,(divide,0))
    top.connect(src,power,power_average,(divide,1))
    top.connect(delay16,(short,0));top.connect(correlation,(short,1));top.connect(divide,(short,2))
    top.connect(short,(long,0));top.connect(short,delay320,(long,1))
    top.connect(long,vector,transform,equalizer,decoder)
    top.msg_connect(decoder,'out',sink,'in')
    top.run()
    result={'decoded_frames':sink.total,'frame_types':dict(sink.counts),
            'advertised_roles':dict(sink.roles),'payload_saved':False,'identifiers_saved':False,
            'decoder':'bastibl/gr-ieee802-11 maint-3.10 RX chain'}
    Path(output).write_text(json.dumps(result,allow_nan=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--worker',nargs=3,metavar=('SOURCE','OUTPUT','FREQUENCY_HZ'))
    args=parser.parse_args()
    if args.worker:_worker(args.worker[0],args.worker[1],float(args.worker[2]))
    else:print(json.dumps(doctor(),indent=2))

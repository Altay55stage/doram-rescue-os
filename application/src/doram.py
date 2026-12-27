#!/usr/bin/env python3
"""DORaM laboratory prototype: receive-only B200mini spectrum and detector comparison."""
import argparse, csv, json, sys, traceback
from datetime import datetime, timezone
from pathlib import Path
import numpy as np


def spectrum(samples, rate, nfft=2048):
    """Average windowed FFT power; relative dBFS-ish, not calibrated dBm."""
    count = len(samples) // nfft
    if count < 2:
        raise ValueError('Not enough I/Q samples')
    frames = np.asarray(samples[:count*nfft]).reshape(count, nfft)
    window = np.hanning(nfft).astype(np.float32)
    ft = np.fft.fftshift(np.fft.fft(frames * window, axis=1), axes=1)
    power = np.mean(np.abs(ft)**2, axis=0) / (np.sum(window)**2)
    db = 10*np.log10(np.maximum(power, 1e-20))
    freq = np.fft.fftshift(np.fft.fftfreq(nfft, 1/rate))
    return freq, db


def moving_median(x, width=101):
    width = min(width, len(x) if len(x)%2 else len(x)-1)
    pad = width//2
    xx = np.pad(x, pad, mode='edge')
    return np.array([np.median(xx[i:i+width]) for i in range(len(x))])


def detect_three(db):
    """Independent heuristics; not validated as smartphone detectors."""
    floor = float(np.median(db))
    fixed = db > floor + 12.0
    local = moving_median(db, 101)
    adaptive = db > local + 10.0
    residual = db - local
    mad = float(np.median(np.abs(residual - np.median(residual))))
    robust_sigma = max(1.4826*mad, 0.75)
    statistical = residual > max(6.0, 5.0*robust_sigma)
    return {'fixed_12db':fixed,'adaptive_10db':adaptive,'robust_5sigma':statistical}, local, floor


def synthetic(rate, n):
    """Offline demonstration, deliberately not real RF evidence."""
    rng = np.random.default_rng(20261105)
    t = np.arange(n)/rate
    noise = (rng.normal(size=n)+1j*rng.normal(size=n)).astype(np.complex64)*0.012
    tone1 = 0.065*np.exp(2j*np.pi*123000*t)
    tone2 = 0.030*np.exp(-2j*np.pi*215000*t)
    return (noise+tone1+tone2).astype(np.complex64)


def capture(rate, freq, gain, antenna, n):
    try:
        import uhd
    except ImportError as e:
        raise RuntimeError('Module UHD absent. Active conda env: conda activate doram') from e
    radio = uhd.usrp.MultiUSRP('type=b200')
    available = radio.get_rx_antennas(0)
    if antenna not in available:
        raise ValueError(f'Antenne {antenna} unavailable; allowed: {available}')
    radio.set_rx_antenna(antenna, 0)
    # recv_num_samps sets rate, freq and gain. It does not transmit.
    data = radio.recv_num_samps(int(n), float(freq), float(rate), [0], float(gain))
    data = np.asarray(data).reshape(-1).astype(np.complex64,copy=False)
    if len(data)!=n:
        raise RuntimeError(f'Only {len(data)}/{n} samples received')
    return data


def main():
    p=argparse.ArgumentParser(description='DORaM receive-only experiment with 3 detector benchmarks')
    p.add_argument('--demo',action='store_true',help='Use reproducible synthetic data, NO RF capture')
    p.add_argument('--freq',type=float,default=100e6,help='Center frequency Hz; default 100 MHz')
    p.add_argument('--rate',type=float,default=1e6,help='Sampling rate samples/sec')
    p.add_argument('--gain',type=float,default=20.0,help='Receive gain dB')
    p.add_argument('--antenna',choices=['RX2','TX/RX'],default='RX2')
    p.add_argument('--duration',type=float,default=0.25,help='Capture duration seconds (max 2)')
    p.add_argument('--output',default='results')
    p.add_argument('--antenna-note',default='non renseignee')
    a=p.parse_args()
    if not (50e6 <= a.freq <=6e9 and 0.2e6<=a.rate<=4e6 and 0<=a.gain<=76 and 0.05<=a.duration<=2):
        p.error('Unsafe/unexpected settings: freq 50MHz-6GHz, rate 0.2-4Msps, gain 0-76, duration 0.05-2s')
    n=int(a.rate*a.duration)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    run=Path(a.output)/f'{stamp}_{"DEMO" if a.demo else "RX"}'
    run.mkdir(parents=True,exist_ok=False)
    settings={'experiment_id':run.name,'utc':datetime.now(timezone.utc).isoformat(), 'mode':'DEMO_SYNTHETIC' if a.demo else 'REAL_RECEIVE_ONLY', 'frequency_hz':a.freq,'sample_rate_sps':a.rate,'gain_db_setting':a.gain,'antenna_port':a.antenna,'antenna_note':a.antenna_note,'duration_s':a.duration,'samples_requested':n,'hardware':'USRP B200mini (expected)' if not a.demo else 'none (synthetic)', 'algorithm_status':'UNVALIDATED_HEURISTICS', 'measurement_units':'relative power (not calibrated dBm)','no_transmission':True}
    (run/'settings.json').write_text(json.dumps(settings,indent=2,ensure_ascii=False))
    print(f'\n[DORaM] {settings["mode"]} | {n:,} samples | {a.freq/1e6:.3f} MHz | {a.antenna}')
    try:
        iq=synthetic(a.rate,n) if a.demo else capture(a.rate,a.freq,a.gain,a.antenna,n)
        iq.tofile(run/'capture_iq_complex64.bin')
        offsets,db=spectrum(iq,a.rate)
        methods,baseline,floor=detect_three(db)
        with (run/'spectrum.csv').open('w',newline='') as file:
            writer=csv.writer(file)
            writer.writerow(['frequency_hz','relative_power_db','local_noise_floor_db',*methods.keys()])
            for i,f in enumerate(offsets):
                writer.writerow([round(a.freq+float(f),3), round(float(db[i]),4),round(float(baseline[i]),4),*[int(m[i]) for m in methods.values()]])
        summary={'median_spectrum_relative_db':round(floor,2),'sample_rms':float(np.sqrt(np.mean(np.abs(iq)**2))), 'algorithm_flagged_bins':{k:int(v.sum()) for k,v in methods.items()}, 'interpretation':'Flagged spectral bins are not smartphones and do not establish distance or identity.'}
        (run/'summary.json').write_text(json.dumps(summary,indent=2))
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        fig,ax=plt.subplots(figsize=(11,5))
        x=(a.freq+offsets)/1e6
        ax.plot(x,db,label='Received spectrum (relative) ',lw=.9)
        ax.plot(x,baseline,label='Local noise estimate',lw=.8)
        ax.set_xlabel('Frequency (MHz)');ax.set_ylabel('Relative power (dB; uncalibrated)')
        ax.set_title('DORaM / '+settings['mode']+' / Three detector comparisons')
        for k,m in methods.items():
            if m.any(): ax.scatter(x[m],db[m],s=8,label=f'{k}: {int(m.sum())} bins')
        ax.legend(fontsize=8);fig.tight_layout();fig.savefig(run/'spectrum.png',dpi=140);plt.close(fig)
        text=f'''# DORaM — compte rendu automatique\n\n**Identifiant** : {run.name}\n\n**Nature** : {settings['mode']} — aucune émission radio\n\n**Configuration** : fréquence centrale {a.freq/1e6:.3f} MHz ; débit {a.rate/1e6:g} MS/s ; gain RX {a.gain} dB ; port {a.antenna} ; durée {a.duration}s.\n\n**Échantillons** : {len(iq)} complex64 ; acquisition {'simulée' if a.demo else 'réelle'}.\n\n**Antenne** : {a.antenna_note}. Les mesures ne valent pas calibration d'antenne.\n\n## Résultats de comparaison (exploratoires)\n\n| Méthode | Nombre de bins signalés |\n|---|---:|\n'''
        text+=''.join(f'| {k} | {int(m.sum())} |\n' for k,m in methods.items())
        text+='''\n## Limites et validation\n\nCes trois méthodes utilisent les mêmes échantillons. Le nombre de bins signalés n'est PAS un taux de détection, et ne permet pas de choisir la meilleure méthode. Il faut des signaux de référence connus, essais à blanc, essais répétés, et métriques de précision/rappel/faux positifs. Les mesures spectrales sont relatives, sans calibration dBm. Aucune identité, distance ou position de smartphone n'est déduite.\n\n## Fichiers\n\n- `settings.json` : paramètres et traçabilité\n- `capture_iq_complex64.bin` : échantillons I/Q bruts (complex64, little-endian natif)\n- `spectrum.csv` : spectre et résultats des trois méthodes\n- `spectrum.png` : graphique\n- `summary.json` : résumé machine\n'''
        (run/'report.md').write_text(text)
        print('[OK] Acquisition, comparaison et documentation terminées.')
        print('[DOSSIER]',run.resolve())
        print('[MÉTHODES]',summary['algorithm_flagged_bins'])
    except Exception as err:
        (run/'error.txt').write_text(traceback.format_exc())
        print('[ERREUR]',str(err),file=sys.stderr)
        print('[DIAGNOSTIC]',(run/'error.txt').resolve(),file=sys.stderr)
        sys.exit(1)

if __name__=='__main__': main()

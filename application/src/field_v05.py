#!/usr/bin/env python3
"""DORaM v0.5 controlled receive-only 2.4 GHz campaign.

The B200mini never transmits. A Wi-Fi/BLE label is an operator-supplied
condition; a spectrum cannot identify a device or decode a protocol.
"""
import argparse, csv, hashlib, json, os, sys, traceback
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
from doram import capture, synthetic, spectrum, detect_three

FREQS = {"wifi": [2412e6, 2437e6, 2462e6],
         "ble": [2402e6, 2426e6, 2480e6]}
CONDITIONS = ("control", "test")

def quality(iq):
    arr=np.asarray(iq)
    if len(arr)==0: raise ValueError('Empty capture')
    amplitude=np.abs(arr)
    return {"samples":int(len(arr)), "rms":float(np.sqrt(np.mean(amplitude.astype(np.float64)**2))),
            "max_amplitude":float(np.max(amplitude)),
            "exact_zero_fraction_observation_only":float(np.mean(arr==0)),
            "near_fullscale_fraction":float(np.mean(amplitude>=0.95)),
            "uhd_rx_metadata": "NOT_EXPOSED_BY_RECV_NUM_SAMPS",
            "usb_loss_verified":False}

def evaluate(iq, rate):
    offs,db=spectrum(iq,rate)
    masks,local,floor=detect_three(db)
    # DC spur and Nyquist transition zones excluded from summary
    eligible=(np.abs(offs)>20e3)&(np.abs(offs)<0.44*rate)
    excess=db-local
    return {"median_relative_db":float(floor),
            "max_excess_db":float(np.max(excess[eligible])),
            "mean_positive_excess_db":float(np.mean(np.maximum(excess[eligible],0))),
            "flagged_bins":{k:int(np.sum(mask & eligible)) for k,mask in masks.items()},
            "eligible_bins":int(eligible.sum()),
            "dominant_offset_hz":float(offs[np.flatnonzero(eligible)[np.argmax(excess[eligible])]])}, offs, db, local

def compare(rows):
    grouped=defaultdict(dict)
    for r in rows: grouped[(r['band'],r['frequency_hz'],r['repeat'])][r['condition']]=r
    paired=[]
    for (band,freq,rep),conds in grouped.items():
        if set(conds)!=set(CONDITIONS):continue
        a,b=conds['control'],conds['test']
        paired.append({'band':band,'frequency_hz':freq,'repeat':rep,
                       'test_minus_control_max_excess_db':round(b['analysis']['max_excess_db']-a['analysis']['max_excess_db'],3),
                       'test_minus_control_mean_positive_excess_db':round(b['analysis']['mean_positive_excess_db']-a['analysis']['mean_positive_excess_db'],4),
                       'fixed_bins_delta':b['analysis']['flagged_bins']['fixed_12db']-a['analysis']['flagged_bins']['fixed_12db'],
                       'adaptive_bins_delta':b['analysis']['flagged_bins']['adaptive_10db']-a['analysis']['flagged_bins']['adaptive_10db'],
                       'robust_bins_delta':b['analysis']['flagged_bins']['robust_5sigma']-a['analysis']['flagged_bins']['robust_5sigma']})
    return paired

def main():
    p=argparse.ArgumentParser(description='DORaM 2.4 GHz receive-only controlled study')
    p.add_argument('--demo',action='store_true',help='Reproducible synthetic runs, no hardware')
    p.add_argument('--noninteractive',action='store_true',help='Only permitted with --demo')
    p.add_argument('--bands', choices=['wifi','ble','both'],default='both')
    p.add_argument('--repeats',type=int,default=2)
    p.add_argument('--gain',type=float,default=20)
    p.add_argument('--rate',type=float,default=1e6)
    p.add_argument('--duration',type=float,default=.25)
    p.add_argument('--antenna-label',default='GRANDE_ANTENNE_NON_CARACTERISEE')
    p.add_argument('--output',default='results_v05')
    a=p.parse_args()
    if a.noninteractive and not a.demo:p.error('--noninteractive only permitted for simulation')
    if not (1<=a.repeats<=3 and 0<=a.gain<=60 and .5e6<=a.rate<=2e6 and .1<=a.duration<=.5):p.error('Parameters outside controlled bounds')
    if not a.antenna_label.strip():p.error('An antenna label is required')
    bands=list(FREQS) if a.bands=='both' else [a.bands]
    out=Path(a.output); out.mkdir(parents=True,exist_ok=True)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    run=out/(stamp+('_SYNTHETIC' if a.demo else '_PASSIVE_RX'))
    run.mkdir()
    settings={'version':'0.5','mode':'SIMULATED' if a.demo else 'REAL_RECEIVE_ONLY',
              'source_condition_is_operator_label_not_protocol_identification':True,
              'bands':bands,'frequencies_hz':{k:FREQS[k] for k in bands},
              'conditions':CONDITIONS,'repeats':a.repeats,'gain_db':a.gain,
              'rate_sps':a.rate,'duration_s':a.duration,'antenna_port':'RX2',
              'antenna_label':a.antenna_label,'antenna_characterized':False,
              'radio_transmit_enabled':False,
              'metadata_limitation':'recv_num_samps hides detailed UHD RX overflow metadata'}
    (run/'protocol.json').write_text(json.dumps(settings,indent=2,ensure_ascii=False))
    rows=[]; total=len(bands)*3*a.repeats*2
    try:
        for band in bands:
            for condition in CONDITIONS:
                if not a.demo:
                    print(f'\n[{band.upper()} / {condition.upper()}] Configure ton appareil de TEST uniquement.')
                    if condition=='control':
                        print('Témoin : ne déclenche aucune émission volontaire depuis ton appareil de test.')
                    elif band=='wifi':
                        print('Wi-Fi : utilise ton propre point d’accès/appareil Wi-Fi avec activité autorisée ; aucune injection.')
                    else:
                        print('BLE : utilise un appareil BLE de test qui diffuse volontairement des annonces ; aucune injection.')
                    answer=input('Une fois la condition prête, tape PRET (ou ANNULER) : ').strip().upper()
                    if answer!='PRET':raise RuntimeError('Acquisition annulée par utilisateur')
                for f in FREQS[band]:
                    for repeat in range(1,a.repeats+1):
                        idx=len(rows)+1
                        print(f'[{idx}/{total}] {band} / {condition} / {f/1e6:.3f} MHz / répétition {repeat}',flush=True)
                        if a.demo:
                            n=int(a.rate*a.duration); iq=synthetic(a.rate,n)
                            # Same baseline for controls and test; inject a deterministic tone only in synthetic TEST.
                            if condition=='test':
                                t=np.arange(n,dtype=np.float64)/a.rate
                                iq=(iq + (.022*np.exp(2j*np.pi*140e3*t))).astype(np.complex64)
                        else:
                            iq=capture(a.rate,f,a.gain,'RX2',int(a.rate*a.duration))
                        name=f'{band}_{condition}_{int(f/1e6)}MHz_r{repeat}'
                        fn=name+'.complex64'; iq.tofile(run/fn)
                        analysis,offs,db,local=evaluate(iq,a.rate)
                        row={'id':name,'band':band,'condition':condition,'frequency_hz':f,'repeat':repeat,
                             'gain_db':a.gain,'antenna_label':a.antenna_label,
                             'raw_file':fn,'sha256':hashlib.sha256(iq.tobytes()).hexdigest(),
                             'quality':quality(iq),'analysis':analysis}
                        rows.append(row)
                        (run/(name+'.json')).write_text(json.dumps(row,indent=2,ensure_ascii=False))
                        if repeat==1:
                            with (run/(name+'_spectrum.csv')).open('w',newline='') as csvfile:
                                w=csv.writer(csvfile);w.writerow(['freq_hz','power_relative_db','local_baseline_relative_db'])
                                w.writerows(zip(f+offs,np.round(db,5),np.round(local,5)))
        pairs=compare(rows)
        (run/'paired.json').write_text(json.dumps(pairs,indent=2,ensure_ascii=False))
        with (run/'comparison.csv').open('w',newline='') as fp:
            w=csv.DictWriter(fp,fieldnames=['band','frequency_hz','repeat','test_minus_control_max_excess_db','test_minus_control_mean_positive_excess_db','fixed_bins_delta','adaptive_bins_delta','robust_bins_delta']);w.writeheader();w.writerows(pairs)
        summary={'captures':len(rows),'expected_captures':total,'paired_comparisons':len(pairs),
                 'mean_test_minus_control_max_excess_db':float(np.mean([r['test_minus_control_max_excess_db'] for r in pairs])) if pairs else None,
                 'no_protocol_decoding':True,'no_smartphone_identification':True,
                 'no_distance_estimation':True,'rx_metadata_not_available':True,
                 'conclusion':'Difference between operator-labelled conditions is not proof of Wi-Fi/BLE origin. Validate with controlled source and repeated randomized trials.'}
        (run/'summary.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False))
        try:
            import matplotlib;matplotlib.use('Agg')
            import matplotlib.pyplot as plt
            fig,ax=plt.subplots(figsize=(10,5));xs=np.arange(len(pairs))
            ax.bar(xs,[r['test_minus_control_max_excess_db'] for r in pairs])
            ax.set_xticks(xs,[f"{r['band']}\n{r['frequency_hz']/1e6:g} MHz\nR{r['repeat']}" for r in pairs],rotation=45,ha='right',fontsize=8)
            ax.axhline(0,color='black',lw=.8);ax.set_ylabel('Test – témoin, pic relatif (dB)')
            ax.set_title('DORaM v0.5 — différences exploratoires, non identifiantes')
            fig.tight_layout();fig.savefig(run/'comparison.png',dpi=145);plt.close(fig)
        except ImportError:
            print('[AVERTISSEMENT] matplotlib absent : comparaison CSV et JSON disponibles')
        report=f"""# DORaM v0.5 — rapport automatique

- **Mode** : {settings['mode']}
- **Antenne** : {a.antenna_label} (RX2 ; caractéristiques RF non vérifiées)
- **Captures** : {len(rows)}/{total}
- **Paires témoin / test** : {len(pairs)}
- **Fréquences** : {', '.join(str(int(f/1e6))+' MHz' for band in bands for f in FREQS[band])}
- **Gain / taux / durée** : {a.gain} dB ; {a.rate/1e6:g} MS/s ; {a.duration} s
- **Émission par B200mini** : aucune

## Limites

Les mentions Wi-Fi et BLE décrivent des *conditions de test*, pas des protocoles reconnus.
La puissance est relative, pas calibrée en dBm. Le spectre n'identifie pas un smartphone.
Les échantillons nuls ne constituent pas une erreur USB prouvée.
Cette API UHD ne fournit pas ici de métadonnées détaillées de débordement.
Les différences entre conditions ne prouvent pas que l'appareil de test est l'origine du signal.

## À faire ensuite

Caractériser les antennes et les fréquences, capturer davantage de témoins, varier aléatoirement les conditions,
mesurer les faux positifs et ajouter une instrumentation UHD avec métadonnées RX.
"""
        (run/'report.md').write_text(report)
        print('\n[OK] DORaM v0.5 terminé.');print('[RÉSULTATS]',run.resolve())
    except Exception:
        (run/'error.txt').write_text(traceback.format_exc());print('[ERREUR] Voir',run/'error.txt',file=sys.stderr);raise

if __name__=='__main__':main()

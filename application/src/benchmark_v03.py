#!/usr/bin/env python3
"""DORaM v0.3: receive-only RF diagnostic matrix; never transmits."""
import argparse, csv, hashlib, json, os, sys, traceback
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
from doram import capture, synthetic, spectrum, detect_three

CENTERS = [99.8e6, 100e6, 100.2e6]
GAINS = [10.0, 20.0, 30.0]

def analyze_iq(iq, center, rate, nfft=2048):
    offsets, db = spectrum(iq, rate, nfft)
    methods, baseline, floor = detect_three(db)
    # Remove the central DC/LO artefact region and band edges when choosing candidate peaks.
    valid = (np.abs(offsets) > 15e3) & (np.abs(offsets) < rate * .45)
    peaks = np.where(valid)[0]
    selected = sorted(peaks, key=lambda i: db[i] - baseline[i], reverse=True)[:5]
    return {
        'center_hz': center,
        'peak_candidates': [{'frequency_hz':round(float(center+offsets[i]),1),
                             'offset_hz':round(float(offsets[i]),1),
                             'excess_over_local_median_db':round(float(db[i]-baseline[i]),2),
                             'relative_power_db':round(float(db[i]),2)} for i in selected],
        'median_relative_db':round(float(floor),3),
        'rms':float(np.sqrt(np.mean(np.abs(iq.astype(np.complex128))**2))),
        'exact_zero_fraction':float(np.mean(iq == 0)),
        'flagged_bins':{k:int(v.sum()) for k,v in methods.items()},
        'dc_region_excluded_hz':15000,
        'quantized_zero_observation': bool(np.mean(iq == 0) > 0.001)
    }

def run_benchmark(output, demo=False, repeats=2, rate=1e6, duration=.25):
    if not 1 <= repeats <= 5 or not .05 <= duration <= 1.0:
        raise ValueError('Invalid repeats/duration')
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    root=Path(output)/f'{stamp}_V03_{"DEMO" if demo else "RX"}'
    root.mkdir(parents=True,exist_ok=False)
    config={'version':'0.3','mode':'SIMULATION' if demo else 'RECEIVE_ONLY',
            'centers_hz':CENTERS,'gains_db':GAINS,'repeats':repeats,
            'sample_rate_sps':rate,'duration_s':duration,'antenna':'RX2', 'antenna_label':__import__('os').environ.get('DORAM_ANTENNA_LABEL','NON_RENSEIGNEE'),
            'antenna_characterized':False,'antenna_label':os.environ.get('DORAM_ANTENNA_LABEL','NON_RENSEIGNEE'),'transmit_enabled':False,
            'units':'relative dB, not calibrated dBm',
            'status':'DIAGNOSTIC_NOT_LOCALIZATION'}
    (root/'protocol.json').write_text(json.dumps(config,indent=2))
    rows=[]
    try:
        for ic,center in enumerate(CENTERS):
            for gain in GAINS:
                for repeat in range(1,repeats+1):
                    name=f'c{center/1e6:.1f}MHz_g{int(gain):02d}_r{repeat}'
                    print(f'[TEST {len(rows)+1}/{len(CENTERS)*len(GAINS)*repeats}] {name}',flush=True)
                    iq=(synthetic(rate,int(rate*duration)) * (10**((gain-20)/40))).astype(np.complex64) if demo else capture(rate,center,gain,'RX2',int(rate*duration))
                    iq.tofile(root/f'{name}.complex64')
                    result=analyze_iq(iq,center,rate)
                    result.update({'id':name,'gain_db':gain,'repeat':repeat,'samples':len(iq),
                                   'raw_sha256':hashlib.sha256(iq.tobytes()).hexdigest(),
                                   'iq_file':f'{name}.complex64'})
                    rows.append(result)
                    (root/f'{name}.json').write_text(json.dumps(result,indent=2))
        # Peaks are candidates only, not automatically classified as stations / smartphones.
        with (root/'comparison.csv').open('w',newline='') as f:
            w=csv.writer(f)
            w.writerow(['capture','center_MHz','gain_dB','repeat','relative_median_dB','rms','exact_zero_fraction',
                        'fixed_bins','adaptive_bins','robust_bins','candidate_1_MHz','candidate_1_excess_dB'])
            for r in rows:
                p=r['peak_candidates'][0] if r['peak_candidates'] else {}
                w.writerow([r['id'],r['center_hz']/1e6,r['gain_db'],r['repeat'],r['median_relative_db'],
                            r['rms'],r['exact_zero_fraction'],*[r['flagged_bins'][k] for k in ('fixed_12db','adaptive_10db','robust_5sigma')],
                            p.get('frequency_hz',0)/1e6, p.get('excess_over_local_median_db','')])
        from collections import defaultdict
        grouped=defaultdict(list)
        for r in rows: grouped[r['center_hz']].append(r)
        # Peak near 99.8838 MHz from first field acquisition: is it present at all centers?
        target=99.8838e6
        tracking={}
        for center, rr in grouped.items():
            target_deltas=[]
            for r in rr:
                matches=[p for p in r['peak_candidates'] if abs(p['frequency_hz']-target)<10_000]
                if matches: target_deltas.append(matches[0]['excess_over_local_median_db'])
            tracking[f'{center/1e6:.1f}_MHz']={'captures_with_candidate_within_10kHz':len(target_deltas),
                                               'total_captures':len(rr)}
        result={'configuration':config,'captures':len(rows),'captures_with_exact_zeros_over_threshold':sum(r['quantized_zero_observation'] for r in rows),
                'candidate_99_8838MHz_tracking':tracking,
                'note':'Top-five candidate list is only a preliminary screen; absence here is not proof that signal vanished.',
                'no_validation_of_external_source':True}
        (root/'summary.json').write_text(json.dumps(result,indent=2))
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        fig,axs=plt.subplots(3,1,figsize=(12,10),sharex=True)
        for i,center in enumerate(CENTERS):
            for r in grouped[center]:
                iq=np.fromfile(root/r['iq_file'],dtype=np.complex64)
                f, db=spectrum(iq,rate)
                axs[i].plot((center+f)/1e6,db,alpha=.5,lw=.65,label=f"g{int(r['gain_db'])} r{r['repeat']}")
            axs[i].set_title(f'{center/1e6:.1f} MHz centre (non calibre)')
            axs[i].set_ylabel('dB relatif')
            axs[i].axvline(center/1e6,ls='--',lw=.7,color='black',alpha=.5)
            axs[i].axvline(target/1e6,ls=':',lw=1,color='gray',alpha=.8)
            axs[i].legend(fontsize=7,ncol=6)
        axs[-1].set_xlabel('Frequence RF (MHz)')
        fig.tight_layout();fig.savefig(root/'comparison.png',dpi=130);plt.close(fig)
        report=f'''# DORaM v0.3 — Benchmark de réception SDR\n\n- Mode : **{config['mode']}**, aucune émission.\n- Captures : **{len(rows)}**, centres **99,8 / 100,0 / 100,2 MHz**, gains **10 / 20 / 30 dB**, **{repeats} répétitions**.\n- RX2 : antenne **{config['antenna_label']}** non caractérisée ; relevés **relatifs**, non calibrés.\n- Aucune conclusion sur un smartphone ou une position.\n- Zéros exacts > 0,1 % : **{result['captures_with_exact_zeros_over_threshold']}** captures. Ce n'est PAS un indicateur de perte USB. Les métadonnées de flux UHD ne sont pas collectées par ce prototype.\n\n## Protocole et interprétation\n\n1. Changer le centre RF pour distinguer une fréquence RF fixe d'un artefact de centre.\n2. Changer le gain RX pour observer bruit et saturation sans modifier la position de l'antenne.\n3. Répéter les essais pour estimer la variabilité.\n4. Comparer trois détecteurs sans confondre bins signalés et vrais positifs.\n5. Les 15 kHz centraux sont exclus de la recherche automatique de pics suspects DC/LO.\n\n## Suivi exploratoire d'un candidat proche de 99,8838 MHz\n\n| Fréquence centrale | Captures avec pic parmi les cinq candidats (±10 kHz) | Total |\n|---|---:|---:|\n'''
        for center, entry in tracking.items():
            report+=f"| {center} | {entry['captures_with_candidate_within_10kHz']} | {entry['total_captures']} |\n"
        report+='''\n**Important :** cette heuristique peut rater un vrai signal ; aucun classement fiable d'origine n'est automatique. Pour une preuve, reprendre les spectres et organiser un essai témoin avec une source RF autorisée et connue. Les variations de puissance ne constituent pas une distance.\n\n## Sorties\n\n- `protocol.json` : paramètres complets\n- `*.complex64` : acquisitions brutes\n- `*.json` : résultats et hash SHA256 de chaque capture\n- `comparison.csv` : tableau pour analyse\n- `comparison.png` : spectres comparés\n- `summary.json` : contrôles qualité\n'''
        (root/'report.md').write_text(report)
        print('\n[OK] Benchmark termine :',root.resolve())
        print('[QUALITE] Captures avec zéros exacts > 0,1 % (pas une preuve de pertes USB):',result['captures_with_exact_zeros_over_threshold'])
        return root
    except Exception:
        (root/'error.txt').write_text(traceback.format_exc())
        raise

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--demo',action='store_true')
    p.add_argument('--repeats',type=int,default=2)
    p.add_argument('--duration',type=float,default=.25)
    p.add_argument('--output',default='results')
    a=p.parse_args()
    run_benchmark(a.output,a.demo,a.repeats,duration=a.duration)
if __name__=='__main__': main()

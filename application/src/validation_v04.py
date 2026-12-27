#!/usr/bin/env python3
"""Offline, repeatable synthetic-validation suite for three RF spectral heuristics.
No UHD initialization and no RF transmit. Distinguishes known synthetic ground truth
from unlabelled historical SDR captures. Results are not phone-classification metrics.
"""
import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
from doram import detect_three, spectrum

METHODS = ('fixed_12db', 'adaptive_10db', 'robust_5sigma')
AMPLITUDES_DB = (7.0, 11.0, 16.0)
NFFT = 512
RATE = 1_000_000


def clusters(mask):
    idx = np.flatnonzero(mask)
    if not len(idx):
        return []
    breaks = np.flatnonzero(np.diff(idx) > 1)
    return [g for g in np.split(idx, breaks + 1) if len(g)]


def synthetic_spectrum(seed, strength_db=0, signal_present=False):
    """Create a smooth, nonflat baseline and a known narrowband synthetic peak.

    Input represents log-power in dB, not a calibrated RF measurement.
    """
    rng = np.random.default_rng(seed)
    axis = np.linspace(-1, 1, NFFT)
    baseline = -103 + 2.4 * np.cos(np.pi * axis) + 1.5 * axis
    db = baseline + rng.normal(0, 1.4, size=NFFT)
    index = int(rng.integers(105, NFFT - 105))
    if abs(index - NFFT // 2) < 18:
        index += 45
    if signal_present:
        db += strength_db * np.exp(-0.5 * ((np.arange(NFFT) - index) / 1.15) ** 2)
    return db, index


def score_one(mask, target=None):
    # Remove DC-centre and filter rolloff, just as we do for real spectra.
    good = np.ones(len(mask), dtype=bool)
    good[:25] = False
    good[-25:] = False
    good[len(mask)//2-8:len(mask)//2+9] = False
    mask = np.asarray(mask, dtype=bool) & good
    parts = clusters(mask)
    true_hit = bool(target is not None and any(np.any(np.abs(part - target) <= 2) for part in parts))
    false_events = sum(not (target is not None and np.any(np.abs(part - target) <= 2)) for part in parts)
    return true_hit, false_events


def run_synthetic(output, trials=25, seed=20261105):
    if trials < 5 or trials > 1000:
        raise ValueError('trials must be between 5 and 1000')
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    allrows = []
    for strength in AMPLITUDES_DB:
        for kind in ('signal', 'noise_only'):
            for trial in range(trials):
                db, idx = synthetic_spectrum(seed + int(strength)*100000 + trial + (0 if kind == 'signal' else 10000), strength, kind == 'signal')
                masks, _, _ = detect_three(db)
                for method in METHODS:
                    hit, fps = score_one(masks[method], idx if kind == 'signal' else None)
                    allrows.append({'strength_db': strength, 'kind': kind, 'trial': trial, 'method': method,
                                    'true_positive': int(hit), 'false_positive_events': fps,
                                    'signal_bin': idx if kind == 'signal' else ''})
    with (output/'trials.csv').open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(allrows[0].keys()))
        w.writeheader(); w.writerows(allrows)
    summary=[]
    for strength in AMPLITUDES_DB:
        for method in METHODS:
            subset=[r for r in allrows if r['strength_db']==strength and r['method']==method]
            pos=[r for r in subset if r['kind']=='signal']
            neg=[r for r in subset if r['kind']=='noise_only']
            summary.append({'injected_peak_db':strength,'method':method,'positive_trials':len(pos),
                            'noise_only_trials':len(neg),
                            'event_recall':round(sum(r['true_positive'] for r in pos)/len(pos),4),
                            'false_positive_events_per_noise_trial':round(sum(r['false_positive_events'] for r in neg)/len(neg),4),
                            'false_alarm_trial_rate':round(sum(r['false_positive_events']>0 for r in neg)/len(neg),4)})
    (output/'metrics.json').write_text(json.dumps({'seed':seed,'trial_count_each_condition':trials,
       'description':'Controlled synthetic spectra only. Event recall and false alarms are not real smartphone performance.',
       'methods':summary}, indent=2), encoding='utf-8')
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, (a,b) = plt.subplots(2,1,figsize=(9,7),sharex=True)
    for method in METHODS:
        rr=[r for r in summary if r['method']==method]
        x=[r['injected_peak_db'] for r in rr]
        a.plot(x,[r['event_recall'] for r in rr],marker='o',label=method)
        b.plot(x,[r['false_alarm_trial_rate'] for r in rr],marker='o',label=method)
    a.set(ylabel='Rappel des signaux injectés',ylim=(-.05,1.05),title='Validation SYNTHÉTIQUE des détecteurs')
    b.set(xlabel='Pic injecté au-dessus du fond (dB, modèle synthétique)',ylabel='Taux de fenêtres témoins avec fausse alerte',ylim=(-.05,1.05))
    a.grid(alpha=.2);b.grid(alpha=.2);a.legend(fontsize=8)
    fig.tight_layout();fig.savefig(output/'validation.png',dpi=145);plt.close(fig)
    report=['# DORaM v0.4 — Validation sur signaux synthétiques', '',
      f'- Graine aléatoire : `{seed}` ; {trials} essais positifs et {trials} témoins par amplitude.',
      '- **Aucune émission RF et aucun accès au matériel.**',
      '- Injection de raies synthétiques à 7 / 11 / 16 dB au-dessus d’un fond simulé.',
      '- Rappel = proportion de signaux connus détectés à ±2 bins.',
      '- Fausse alerte = proportion des essais sans signal pour lesquels un détecteur a signalé au moins un pic.',
      '- Le seuil statistique n’est pas nécessairement meilleur : on vérifie rappel ET faux positifs.', '',
      '| Pic injecté | Méthode | Rappel | Faux positifs / témoin | Témoins avec alerte |',
      '|---:|---|---:|---:|---:|']
    for r in summary:
        report.append(f"| {r['injected_peak_db']:.0f} dB | {r['method']} | {r['event_recall']:.1%} | {r['false_positive_events_per_noise_trial']:.2f} | {r['false_alarm_trial_rate']:.1%} |")
    report+=['', '## Limites', '',
      'Ces scores sont exclusivement obtenus sur un modèle de spectre simulé. Ils ne constituent **ni une précision/rappel sur smartphones, ni une validation terrain, ni une estimation de distance**.',
      'Aucune méthode ne doit être choisie comme gagnante pour le terrain à partir de ce seul banc d’essai.',
      'Étapes suivantes : réaliser des essais témoins sur récepteur réel, puis collecter une vérité terrain sur un émetteur de test autorisé.', '']
    (output/'rapport_validation.md').write_text('\n'.join(report),encoding='utf-8')
    return summary


def replay_historical(base, out):
    """Replay archived I/Q without assuming ground truth, using short vector FFTs."""
    base=Path(base); out=Path(out);out.mkdir(parents=True,exist_ok=True)
    rows=[]
    for label in ('petite_antenne','grande_antenne'):
        for path in sorted((base/label).glob('**/*.complex64')):
            iq=np.fromfile(path,dtype=np.complex64)
            if len(iq)<4096: continue
            offsets, db=spectrum(iq, RATE, nfft=2048)
            mask,_,_=detect_three(db)
            fname=path.name
            rows.append({'antenna':label,'file':fname,'samples':len(iq),
                         'exact_zero_fraction':round(float(np.mean(iq==0)),6),
                         'zero_samples_not_usb_proof':True,
                         **{name+'_bins':int(np.sum(v)) for name,v in mask.items()}})
    if not rows: raise ValueError('No historical complex64 captures found')
    with (out/'historical_replay.csv').open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0])); w.writeheader();w.writerows(rows)
    (out/'historical_replay.json').write_text(json.dumps({'captures_replayed':len(rows),'note':'Unlabelled real RF: no recall/precision or phone ID measurable.'},indent=2))
    return len(rows)


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--output',default='results_v04')
    p.add_argument('--trials',type=int,default=25)
    p.add_argument('--seed',type=int,default=20261105)
    p.add_argument('--archive',default=None)
    a=p.parse_args()
    folder=Path(a.output)/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ_V04_OFFLINE')
    results=run_synthetic(folder,a.trials,a.seed)
    if a.archive:
        n=replay_historical(a.archive,folder)
        print(f'[OK] {n} captures historiques relues, sans modification')
    print(f'[OK] Banc de validation terminé : {folder.resolve()}')
    print('[INFO] Données synthétiques uniquement pour le calcul de rappel et faux positifs.')
    for r in results:
        print(f"{r['injected_peak_db']:>4.0f} dB | {r['method']:<16} | rappel {r['event_recall']:>5.0%} | faux témoins {r['false_alarm_trial_rate']:>5.0%}")

if __name__=='__main__': main()

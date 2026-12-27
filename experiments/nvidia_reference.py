"""Reproduce a published-reference check, without opening a radio or training a model.

Run with --download once; subsequent executions use the pinned local subset.
Only small metadata/labels are fetched, never the multi-GB IQ or videos.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
from pathlib import Path
import statistics
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
REVISION = '5f575b892cad598732cf8ef2d75ed31fa6eded8b'
SOURCE = 'https://huggingface.co/datasets/nvidia/aerial-isac-srs-iq'
FILES = ['README.md', 'LICENSE'] + [
    'data/aerial-isac-srs-iq-001/' + name
    for name in ('metadata.json', 'network.json', 'targets.jsonl')]


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def score(rows):
    """Paired errors on labelled rows only; no confidence or missing-value imputation."""
    paired = [r for r in rows if all(finite(r.get(k)) for k in
              ('range_m', 'track_peak_range_m'))]
    errors = [r['track_peak_range_m'] - r['range_m'] for r in paired]
    return {'label_rows': len(rows), 'paired_rows': len(paired),
            'excluded_rows': len(rows) - len(paired),
            'range_rmse_m': math.sqrt(statistics.mean(e*e for e in errors)) if errors else None,
            'range_mae_m': statistics.mean(abs(e) for e in errors) if errors else None,
            'range_bias_m': statistics.mean(errors) if errors else None}


def build(folder):
    hashes = {name: hashlib.sha256((folder / Path(name).name).read_bytes()).hexdigest()
              for name in FILES}
    rows = [json.loads(line) for line in (folder / 'targets.jsonl').read_text().splitlines() if line.strip()]
    metadata = json.loads((folder / 'metadata.json').read_text())
    network = json.loads((folder / 'network.json').read_text())
    result = {'mode': 'PUBLISHED_REFERENCE_OFFLINE', 'source': SOURCE, 'revision': REVISION,
              'license': 'CC-BY-4.0', 'attribution': 'NVIDIA Corporation, Aerial ISAC SRS I/Q, version 1.1.0',
              'run_id': metadata['run_id'], 'files_sha256': hashes,
              'iq_downloaded': False, 'model_trained': False, 'doram_live_performance': False,
              'network': {'links': network['links'], 'nr': network['nr'],
                          'iq_grid': metadata['trace']['iq_grid']},
              'range_convention': metadata['range_convention'],
              'overall': score(rows),
              'by_target': {target: score([r for r in rows if r['target'] == target])
                            for target in sorted({r['target'] for r in rows})}}
    points = [r for r in rows if all(finite(r.get(k)) for k in ('time_s', 'range_m'))]
    times = [r['time_s'] for r in points]
    levels = [r[k] for r in points for k in ('range_m', 'track_peak_range_m') if finite(r.get(k))]
    t0, t1, lo, hi = min(times), max(times), min(levels), max(levels)
    def dot(row, key, color):
        if not finite(row.get(key)):
            return ''
        x = 65 + 790*(row['time_s']-t0)/max(t1-t0, 1e-9)
        y = 320 - 270*(row[key]-lo)/max(hi-lo, 1e-9)
        return f'<circle cx="{x:.2f}" cy="{y:.2f}" r="1.7" fill="{color}"/>'
    circles = ''.join(dot(r, 'range_m', '#135a48') + dot(r, 'track_peak_range_m', '#ae571c') for r in points)
    ticks = ''.join(f'<text x="52" y="{325-i*67.5}" text-anchor="end">{lo+(hi-lo)*i/4:.1f}</text>' for i in range(5))
    chart = f'''<svg viewBox="0 0 900 385" role="img" aria-label="Portée bistatique publiée et pics du tracker NVIDIA selon le temps">
    <path d="M65 45V320H855" fill="none" stroke="#667"/>{ticks}{circles}
    <text x="65" y="345">{t0:.1f} s</text><text x="810" y="345">{t1:.1f} s</text>
    <text x="65" y="25">Portée bistatique publiée (m), avec décalage du jeu de données</text>
    <text x="250" y="375" fill="#135a48">● Valeurs de référence</text>
    <text x="500" y="375" fill="#ae571c">● Tracker NVIDIA publié</text></svg>'''
    metrics = result['overall']
    table = ''.join(f'<tr><td>{html.escape(target)}</td><td>{s["paired_rows"]}</td>'
                    f'<td>{s["range_rmse_m"]:.3f}</td></tr>' for target, s in result['by_target'].items()
                    if s['paired_rows'])
    page = f'''<!doctype html><html lang="fr"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>DORaM · Référence NVIDIA</title><style>
    body{{font:17px/1.6 system-ui;color:#23313b;background:#f6f5f0;margin:0}}main{{max-width:1000px;margin:auto;padding:28px}}
    h1,h2{{line-height:1.2;color:#154f43}}section{{background:white;padding:24px;margin:20px 0;border:1px solid #d5dad6}}
    a{{color:#135a48}}svg{{width:100%;height:auto;font:12px system-ui}}td,th{{padding:8px;text-align:left;border-bottom:1px solid #ddd}}
    .tag{{font-weight:700;color:#87481f}}code{{overflow-wrap:anywhere}}table{{width:100%}}</style><main>
    <a href="/#pluto">← Réception réelle de la Pluto</a><p class="tag">ENREGISTREMENT NVIDIA · ANALYSE HORS LIGNE</p>
    <h1>Peut-on repérer une personne par radio ?</h1>
    <p>Cette expérience publiée observe des personnes et une voiture grâce aux réflexions d’un signal 5G connu.
    Ces résultats viennent du dispositif NVIDIA ; ils ne sont pas des détections dans ta salle.</p>
    <section><h2>Vérification reproductible des résultats publiés</h2>
    <p>Sur {metrics['paired_rows']} lignes avec portée de référence et pic radio, l’erreur quadratique moyenne de portée est
    <strong>{metrics['range_rmse_m']:.3f} m</strong>. {metrics['excluded_rows']} lignes sont exclues faute de valeurs nécessaires.
    Aucun modèle DORaM n’est entraîné ou évalué ici.</p>{chart}
    <table><thead><tr><th>Trajectoire publiée</th><th>Paires</th><th>RMSE de portée (m)</th></tr></thead><tbody>{table}</tbody></table>
    <p>La portée vaut <code>R_tx + R_rx − distance(tx,rx) − 4 m</code> pour cet enregistrement.
    Cette erreur n’est donc pas une précision de position 2D ni la distance d’une personne à notre antenne.
    Le score « confidence » des annotations n’est pas une probabilité de présence humaine issue de notre radio.</p></section>
    <section><h2>Ce qu’il faut pour reproduire la méthode</h2>
    <p>NVIDIA dispose d’un émetteur 5G connu, d’un récepteur à quatre antennes, d’environ 100 MHz de bande,
    de pilotes SRS et des positions mesurées des équipements. Notre capture Pluto actuelle est une écoute passive autour de 2,4 GHz,
    sur une seule entrée RX. Un modèle appris sur ces données ne peut pas être annoncé fiable dans ces conditions.</p>
    <h2>La solution praticable avec notre matériel</h2>
    <ol><li>Détecter les émissions et contrôler leur qualité avec la SDR.</li>
    <li>Utiliser les interfaces Bluetooth et Wi-Fi pour confirmer le type d’émission quand elles le permettent.</li>
    <li>Mesurer une même source depuis plusieurs positions, à gain fixe ; comparer les niveaux et les directions de l’antenne.</li>
    <li>Estimer une zone avec une incertitude, puis la vérifier sur des positions connues avant toute annonce de précision.</li></ol>
    <p>Cette chaîne vise à retrouver un appareil qui émet. La présence d’un appareil reste un indice à confirmer sur le terrain.</p></section>
    <section><h2>Provenance</h2><p>{html.escape(result['attribution'])} · CC BY 4.0 ·
    <a href="{SOURCE}/tree/{REVISION}">Sources à la révision utilisée</a>.</p>
    <p>Seuls les annotations, la description et les métadonnées ont été téléchargées. Ni les I/Q de 10,6 Go, ni les vidéos.
    Le calcul se relance avec <code>python experiments/nvidia_reference.py</code>.</p></section></main></html>'''
    return result, page


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download', action='store_true')
    args = parser.parse_args()
    folder = ROOT / 'data/research/nvidia-aerial-isac'
    folder.mkdir(parents=True, exist_ok=True)
    if args.download:
        for name in FILES:
            with urllib.request.urlopen(f'{SOURCE}/resolve/{REVISION}/{name}', timeout=30) as response:
                data = response.read(2_000_001)
            if len(data) > 2_000_000:
                raise ValueError('Unexpected metadata size; refusing large download')
            (folder / Path(name).name).write_bytes(data)
    result, page = build(folder)
    (folder / 'report.json').write_text(json.dumps(result, indent=2, allow_nan=False)+'\n')
    (ROOT / 'apps/web/nvidia-reference.html').write_text(page)
    print(json.dumps(result['overall'], indent=2))


if __name__ == '__main__':
    main()

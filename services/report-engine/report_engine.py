"""Scientific Markdown/HTML reports from recorded observations, with optional local PDF."""
from __future__ import annotations

import html
import json
import math
import platform
import shutil
import subprocess
import textwrap
from pathlib import Path


def _dump(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False,
                      default=lambda obj: obj.tolist() if hasattr(obj, 'tolist') else str(obj))


def _safe_text(value):
    # Markdown is emitted as readable plain text; HTML has its own escaping boundary.
    return str(value).replace('\x00', '')


def _spectrum_svg(analysis):
    xs = analysis.get('frequency_hz', [])
    ys = analysis.get('power_db', [])
    points = []
    for x, y in zip(xs, ys):
        try:
            x, y = float(x), float(y)
            if math.isfinite(x) and math.isfinite(y):
                points.append((x, y))
        except (TypeError, ValueError):
            pass
    if len(points) < 2:
        return None
    points = points[::max(1, len(points) // 1024)]
    x0, x1 = min(x for x, _ in points), max(x for x, _ in points)
    y0, y1 = min(y for _, y in points), max(y for _, y in points)
    coords = ' '.join(f'{50 + 700 * (x-x0)/max(x1-x0, 1):.2f},{230 - 190 * (y-y0)/max(y1-y0, 1):.2f}' for x, y in points)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 290" role="img" '
            f'aria-label="Recorded relative power spectrum"><rect width="800" height="290" fill="#111b29"/>'
            f'<polyline points="{coords}" fill="none" stroke="#39d9bc" stroke-width="1.4"/>'
            f'<g fill="#e3edf7" font-family="sans-serif" font-size="12">'
            f'<text x="50" y="260">{x0/1e6:.5f} MHz</text><text x="650" y="260">{x1/1e6:.5f} MHz</text>'
            f'<text x="50" y="20">Relative power {y0:.2f} to {y1:.2f} dB — uncalibrated</text></g></svg>')



def _matplotlib_pdf(path, title, mode, sections, analysis):
    """Paginated plain-text scientific report and optional plot, using installed Matplotlib."""
    try:
        import matplotlib
        matplotlib.use('Agg')
        from matplotlib.backends.backend_pdf import PdfPages
        from matplotlib.figure import Figure
    except ImportError:
        return False
    lines = []
    for heading, value in sections:
        lines.extend(['', heading.upper(), ''])
        text = _dump(value) if not isinstance(value, str) else _safe_text(value)
        for line in text.splitlines():
            lines.extend(textwrap.wrap(line, width=103, replace_whitespace=False,
                                       drop_whitespace=False) or [''])
    try:
        with PdfPages(path, metadata={'Title': title, 'Author': 'DORaM',
                                     'Subject': 'Scientific report; provenance ' + mode}) as pdf:
            for start in range(0, max(1, len(lines)), 49):
                figure = Figure(figsize=(8.27, 11.69))
                figure.text(.075, .96, title[:95], fontsize=11, weight='bold')
                figure.text(.075, .935, 'PROVENANCE: ' + mode + ' | Relative units, uncalibrated', fontsize=9)
                figure.text(.075, .905, '\n'.join(lines[start:start + 49]),
                            va='top', fontsize=8, family='DejaVu Sans Mono', linespacing=1.4)
                figure.text(.075, .04, f'DORaM | page {start // 49 + 1}', fontsize=8)
                pdf.savefig(figure)
                figure.clear()
            x, y = analysis.get('frequency_hz', []), analysis.get('power_db', [])
            points = []
            for a, b in zip(x, y):
                try:
                    a, b = float(a), float(b)
                    if math.isfinite(a) and math.isfinite(b):
                        points.append((a / 1e6, b))
                except (TypeError, ValueError):
                    pass
            if len(points) >= 2:
                figure = Figure(figsize=(11.69, 8.27))
                axes = figure.subplots()
                axes.plot([a for a, _ in points], [b for _, b in points], linewidth=.8)
                axes.set(xlabel='Frequency (MHz)', ylabel='Relative power (dB, uncalibrated)',
                         title='Recorded spectrum | ' + mode)
                axes.grid(alpha=.2)
                figure.tight_layout()
                pdf.savefig(figure)
                figure.clear()
        if not path.is_file():
            return False
        with path.open('rb') as stream:
            return stream.read(5) == b'%PDF-'
    except Exception:
        path.unlink(missing_ok=True)
        return False


def generate_report(record: dict, folder: Path) -> list[Path]:
    """Write report.md, report.html and an actual spectrum SVG when available.

    A PDF uses an installed `weasyprint` command or the installed Matplotlib PDF backend.
    No package installation, network access or invented result is needed. JSON artifacts
    and raw-file hashes remain the reproducible source of each statement.
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    obj = dict(record)
    ident = _safe_text(obj.get('id', folder.name))
    mode = _safe_text(obj.get('mode', 'UNKNOWN'))
    config = obj.get('config') or {}
    analysis = obj.get('analysis') or {}
    quality = obj.get('quality') or {}
    raw = obj.get('raw_files', obj.get('raw_sha256', obj.get('sha256', {})))
    scientific = obj.get('experiment') or {}
    limitations = [
        'Une énergie spectrale ne démontre ni protocole, ni smartphone, ni personne.',
        'Les puissances SDR sont relatives et non calibrées en dBm sauf calibration documentée.',
        'Distance inconnue et attribution non établie sans protocole de référence validé.',
        'Une hausse de puissance peut résulter de réflexions, de l’orientation ou de l’émetteur.',
        'Les résultats simulés ne valident pas le matériel; aucun test RF implicite.',
    ]
    extra_limits = scientific.get('limitations', obj.get('limitations', []))
    if isinstance(extra_limits, list):
        limitations.extend(str(item) for item in extra_limits)
    elif extra_limits:
        limitations.append(str(extra_limits))
    sections = [
        ('Provenance', {'id': ident, 'created_utc': obj.get('created_utc', obj.get('created', 'UNKNOWN')),
                        'mode': mode, 'status': obj.get('status', 'UNKNOWN'),
                        'schema_version': obj.get('schema_version', 'UNKNOWN')}),
        ('Objectif', scientific.get('objective', obj.get('objective', 'Observation énergétique en réception seule; comparaison reproductible des données enregistrées.'))),
        ('Hypothèse', scientific.get('hypothesis', obj.get('hypothesis', 'Non préenregistrée; analyse exploratoire, aucune hypothèse confirmée automatiquement.'))),
        ('Matériel', {'receiver': obj.get('hardware', obj.get('actual_hardware', 'Aucun matériel RF utilisé' if mode in ('SIMULATED', 'SIMULATION') else 'Voir métadonnées de capture; validation physique à vérifier')),
                      'antenna_port': config.get('antenna_port', 'UNKNOWN'),
                      'antenna_label': config.get('antenna_label', 'UNKNOWN'),
                      'calibration': config.get('calibration', 'UNKNOWN')}),
        ('Versions logicielles', obj.get('software_versions', {'python_report_runtime': platform.python_version(), 'platform_report_runtime': platform.platform(), 'acquisition_runtime': 'Voir métadonnées de capture; ne pas confondre avec environnement du rapport'})),
        ('Protocole', scientific.get('protocol', {'receive_only': True, 'config': config, 'replay': bool(obj.get('source_path') or obj.get('replayed'))})),
        ('Conditions expérimentales', scientific.get('conditions', obj.get('conditions', 'Non renseignées; résultats exploratoires sans contrôle environnemental démontré.'))),
        ('Données brutes et empreintes SHA256', raw),
        ('Qualité et métriques', {'samples': obj.get('samples', 'UNKNOWN'), 'quality': quality,
                                 'metrics': obj.get('metrics', {})}),
        ('Résultats', {key: val for key, val in analysis.items() if key not in ('frequency_hz', 'power_db', 'waterfall')}),
        ('Incertitudes', scientific.get('uncertainty', obj.get('uncertainty', 'Calibration, attribution et propagation non établies. Le bruit spectral est une estimation dans les unités relatives de la capture.'))),
        ('Limites', limitations),
        ('Conclusion', scientific.get('conclusion', obj.get('conclusion', f'Analyse de données de provenance {mode}. Les métriques décrivent la capture enregistrée; aucune localisation de personne ni supériorité terrain d’un détecteur n’est démontrée.'))),
    ]
    title = f'DORaM — Rapport scientifique — {ident}'
    md = [f'# {html.escape(title)}', '', f'**Provenance : {html.escape(mode)}**', '']
    bodies = []
    for heading, value in sections:
        text = _dump(value) if not isinstance(value, str) else _safe_text(value)
        md.extend([f'## {heading}', '', html.escape(text), ''])
        bodies.append(f'<section><h2>{html.escape(heading)}</h2><pre>{html.escape(text)}</pre></section>')
    outputs = []
    svg = _spectrum_svg(analysis)
    if svg:
        path = folder / 'spectrum.svg'
        path.write_text(svg, encoding='utf-8')
        outputs.append(path)
        md.extend(['## Spectre enregistré', '', '![Spectre relatif enregistré](spectrum.svg)', ''])
        bodies.append('<section><h2>Spectre enregistré</h2>' + svg + '</section>')
    availability = 'PDF non généré : outil local absent ou conversion indisponible. Le rapport HTML peut être imprimé en PDF depuis le navigateur.'
    md.extend(['## Export PDF', '', availability, ''])
    md_path, html_path = folder / 'report.md', folder / 'report.html'
    md_path.write_text('\n'.join(md), encoding='utf-8')
    page = ('<!doctype html><html lang="fr"><head><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:">'
            f'<title>{html.escape(title)}</title><style>'
            'body{font:15px/1.6 system-ui,sans-serif;max-width:980px;margin:40px auto;padding:0 24px;color:#172c40}'
            'h1{font-size:26px}h2{margin-top:30px;font-size:19px;border-bottom:1px solid #b8cad7}'
            'pre{white-space:pre-wrap;overflow-wrap:anywhere;font:13px/1.55 ui-monospace,monospace}'
            'svg{width:100%;height:auto}small{color:#536878}@media print{body{margin:0;max-width:none}section{break-inside:avoid}}'
            f'</style></head><body><h1>{html.escape(title)}</h1><strong>Provenance : {html.escape(mode)}</strong>'
            + ''.join(bodies) + f'<section><h2>Export PDF</h2><p>{html.escape(availability)}</p></section></body></html>')
    html_path.write_text(page, encoding='utf-8')
    outputs = [md_path, html_path] + outputs
    converter = shutil.which('weasyprint')
    pdf_path = folder / 'report.pdf'
    pdf_created = False
    backend = None
    if converter:
        try:
            subprocess.run([converter, str(html_path.resolve()), str(pdf_path.resolve())],
                           timeout=45, check=True, capture_output=True)
            if pdf_path.is_file():
                with pdf_path.open('rb') as stream:
                    pdf_created = stream.read(5) == b'%PDF-'
            if pdf_created:
                backend = 'WeasyPrint'
        except (subprocess.SubprocessError, OSError):
            pass
    if not pdf_created:
        pdf_created = _matplotlib_pdf(pdf_path, title, mode, sections, analysis)
        if pdf_created:
            backend = 'Matplotlib PDF'
    if pdf_created:
        outputs.append(pdf_path)
        message = f'PDF généré par l’outil local {backend}; fichier report.pdf.'
        md_path.write_text(md_path.read_text(encoding='utf-8').replace(availability, message), encoding='utf-8')
        html_path.write_text(page.replace(html.escape(availability), html.escape(message)), encoding='utf-8')
    else:
        pdf_path.unlink(missing_ok=True)
    return outputs

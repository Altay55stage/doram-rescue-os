"""Instrument-entered experiments; never infer ranges from uncalibrated RF power."""
import math
import numpy as np
from scipy.optimize import least_squares
from runtime import finite, utc


def text_field(obj, key, maximum=200):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(key + ': texte requis')
    return value.strip()


def trilaterate(obj):
    label = text_field(obj, 'source_label')
    rows = obj.get('measurements')
    if not isinstance(rows, list) or not 3 <= len(rows) <= 30:
        raise ValueError('Trois à trente positions avec distances étalonnées sont requises')
    cleaned = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Mesure invalide')
        cleaned.append({key: finite(row.get(key), key, low, high) for key, low, high in (
            ('x_m', -10000, 10000), ('y_m', -10000, 10000),
            ('distance_m', .01, 10000), ('uncertainty_m', .01, 1000))})
    positions = np.array([[r['x_m'], r['y_m']] for r in cleaned])
    center = positions.mean(axis=0)
    _, singular, axes = np.linalg.svd(positions - center, full_matrices=False)
    if singular[0] < .1 or singular[1] / singular[0] < .05:
        raise ValueError('Positions trop proches ou alignées : répartir les mesures sur deux axes')
    distances = np.array([r['distance_m'] for r in cleaned])
    sigma = np.array([r['uncertainty_m'] for r in cleaned])
    def residual(point):
        return (np.linalg.norm(point - positions, axis=1) - distances) / sigma
    # Multiple starts avoid silently accepting a single local minimum.
    starts = [center, *positions]
    solutions = [least_squares(residual, start, max_nfev=500) for start in starts]
    fit = min(solutions, key=lambda result: float(np.dot(result.fun, result.fun)))
    # A thin receiver geometry can admit a second solution across its principal
    # axis. Starting only at receiver positions can miss that reflected minimum.
    if singular[1] / singular[0] < .2:
        normal = axes[1]
        reflected = fit.x - 2 * np.dot(fit.x - center, normal) * normal
        solutions.append(least_squares(residual, reflected, max_nfev=500))
        fit = min(solutions, key=lambda result: float(np.dot(result.fun, result.fun)))
    jac = fit.jac
    information = jac.T @ jac
    eigenvalues = np.linalg.eigvalsh(information)
    if not fit.success or eigenvalues[0] <= 0 or eigenvalues[-1] / eigenvalues[0] > 1000:
        raise ValueError('Géométrie insuffisante pour estimer une position fiable')
    chi2 = float(np.dot(fit.fun, fit.fun))
    if chi2 / max(1, len(rows) - 2) > 9:
        raise ValueError('Distances incompatibles avec leurs incertitudes : refaire les mesures')
    covariance = np.linalg.inv(information) * max(1, chi2 / max(1, len(rows) - 2))
    radius = math.sqrt(5.991 * float(np.linalg.eigvalsh(covariance)[-1]))
    if any(other.success and np.linalg.norm(other.x - fit.x) > radius
           and float(np.dot(other.fun, other.fun)) - chi2 <= 5.991 for other in solutions):
        raise ValueError('Positions concurrentes compatibles avec les distances : changer d’axe')
    raw_residual = np.linalg.norm(fit.x - positions, axis=1) - distances
    return {'status': 'ESTIMATED', 'mode': 'OPERATOR_SUPPLIED_RANGES', 'created_utc': utc(),
            'source_label': label, 'measurements': cleaned,
            'position': {'x_m': float(fit.x[0]), 'y_m': float(fit.x[1])},
            'uncertainty': {'radius_m': radius,
                'label': 'Cercle du modèle local à 95 %, conditionnel aux incertitudes saisies'},
            'residual_rmse_m': float(np.sqrt(np.mean(raw_residual ** 2))),
            'limits': ['Distances fournies par l’opérateur, pas mesurées automatiquement par la SDR.',
                       'Modèle local gaussien ; erreurs de calibration et trajets multiples non garantis.',
                       'Estimation de la source déclarée ; présence humaine non déterminée.']}


def antenna_measurement(obj, antennas):
    ident = text_field(obj, 'antenna_id')
    if ident not in {antenna['id'] for antenna in antennas}:
        raise ValueError('Antenne inconnue')
    frequency = finite(obj.get('frequency_hz'), 'frequency_hz', 1e6, 20e9)
    s11 = finite(obj.get('s11_db'), 's11_db', -100, -.001)
    instrument = text_field(obj, 'instrument')
    note = obj.get('operator_note', '')
    if not isinstance(note, str) or len(note) > 2000:
        raise ValueError('Note limitée à 2000 caractères')
    gamma = 10 ** (s11 / 20)
    return {'created_utc': utc(), 'antenna_id': ident, 'frequency_hz': frequency,
            's11_db': s11, 'vswr': (1 + gamma) / (1 - gamma),
            'instrument': instrument, 'operator_note': note,
            'provenance': 'OPERATOR_ENTERED_INSTRUMENT_MEASUREMENT',
            'gain_dbi': None, 'calibrated_gain': False}

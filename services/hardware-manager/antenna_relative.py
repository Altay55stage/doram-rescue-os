"""SDR-only relative antenna characterization and conditional link budget.

No VNA, antenna analyzer, or SDR transmission is used. This module never claims
to measure S11, VSWR, radiation pattern, or absolute gain from RSSI captures.
"""
from __future__ import annotations

import math
import statistics


PROVENANCE_LEVELS = ('MEASURED', 'DOCUMENTED', 'CLAIMED', 'ESTIMATED', 'UNKNOWN')


def characterize_stationary_series(power_rel_db, noise_floor_rel_db=None, *,
                                   antenna_id='unknown', frequency_hz=None, mode='REAL'):
    """Measure temporal stability and repeatability of relative received power."""
    if mode not in ('REAL', 'REPLAY', 'SIMULATED'):
        raise ValueError('Explicit provenance mode required')
    vals = [float(v) for v in power_rel_db if math.isfinite(float(v))]
    if len(vals) < 3:
        return {'status': 'INSUFFICIENT_DATA', 'sample_count': len(vals), 'provenance': 'UNKNOWN'}
    med = statistics.median(vals)
    mad = statistics.median(abs(v - med) for v in vals)
    sigma_rob = 1.4826 * mad
    result = {
        'status': 'RELATIVE_STABILITY_MEASURED',
        'mode': mode,
        'antenna_id': str(antenna_id),
        'frequency_hz': float(frequency_hz) if frequency_hz is not None else None,
        'sample_count': len(vals),
        'unit': 'DB_RELATIVE_UNCALIBRATED',
        'median_rel_db': round(med, 3),
        'mad_rel_db': round(mad, 3),
        'robust_sigma_db': round(sigma_rob, 3),
        'min_rel_db': round(min(vals), 3),
        'max_rel_db': round(max(vals), 3),
        'span_rel_db': round(max(vals) - min(vals), 3),
        'provenance': 'MEASURED',
        'absolute_gain_dbi': None,
        's11_db': None,
        'vswr': None,
        'limits': [
            'Mesure relative stationnaire uniquement : inclut émetteur, canal, environnement et récepteur.',
            'Ne permet pas d’isoler le gain absolu, S11, le ROS ou le diagramme de rayonnement.',
        ],
    }
    if noise_floor_rel_db is not None:
        nvals = [float(v) for v in noise_floor_rel_db if math.isfinite(float(v))]
        if nvals:
            nmed = statistics.median(nvals)
            result['noise_floor_median_rel_db'] = round(nmed, 3)
            result['estimated_snr_rel_db'] = round(med - nmed, 3)
    return result


def compare_relative_ab(series_a, series_b, *, label_a='A', label_b='B'):
    """Compare two antennas tested under identical geometry/source/gain (relative delta only)."""
    a = characterize_stationary_series(series_a, antenna_id=label_a)
    b = characterize_stationary_series(series_b, antenna_id=label_b)
    if a['status'] != 'RELATIVE_STABILITY_MEASURED' or b['status'] != 'RELATIVE_STABILITY_MEASURED':
        return {'status': 'INSUFFICIENT_DATA', 'delta_b_minus_a_db': None}
    delta = b['median_rel_db'] - a['median_rel_db']
    combined_sigma = math.hypot(a['robust_sigma_db'], b['robust_sigma_db'])
    significant = abs(delta) > max(2.0, 2.0 * combined_sigma)
    return {
        'status': 'COMPARED_RELATIVE',
        'label_a': label_a,
        'label_b': label_b,
        'delta_b_minus_a_db': round(delta, 3),
        'combined_robust_sigma_db': round(combined_sigma, 3),
        'statistically_distinct': bool(significant),
        'provenance': 'ESTIMATED',
        'note': 'Écart relatif conditionnel à la géométrie, à la polarisation et au gain RX constants.',
    }


def conditional_link_budget_range(*, frequency_hz, tx_eirp_dbm, rx_gain_dbi,
                                    cable_loss_db, rx_sensitivity_dbm,
                                    path_loss_exponent=2.0, extra_margin_db=10.0,
                                    gain_provenance='CLAIMED'):
    """Theoretical conditional free-space/log-distance range (NOT measured coverage)."""
    if min(frequency_hz, path_loss_exponent) <= 0:
        raise ValueError('frequency_hz and path_loss_exponent must be positive')
    if gain_provenance not in PROVENANCE_LEVELS:
        raise ValueError('Unknown provenance level')
    c = 299_792_458.0
    fspl_1m_db = 20.0 * math.log10(4.0 * math.pi * frequency_hz / c)
    max_path_loss_db = tx_eirp_dbm + rx_gain_dbi - cable_loss_db - rx_sensitivity_dbm - extra_margin_db
    # P_loss(d) = fspl_1m + 10 * n * log10(d)
    exponent = (max_path_loss_db - fspl_1m_db) / (10.0 * path_loss_exponent)
    range_m = 10.0 ** exponent if exponent < 6 else float('inf')
    return {
        'status': 'THEORETICAL_CONDITIONAL',
        'coverage_type': 'THEORETICAL_CONDITIONAL_NOT_MEASURED',
        'measured_coverage_m': None,
        'frequency_hz': float(frequency_hz),
        'fspl_1m_db': round(fspl_1m_db, 2),
        'max_path_loss_db': round(max_path_loss_db, 2),
        'path_loss_exponent': float(path_loss_exponent),
        'extra_margin_db': float(extra_margin_db),
        'estimated_range_m': round(range_m, 2) if math.isfinite(range_m) else None,
        'gain_provenance': gain_provenance,
        'uncertainty_note': 'Portée théorique conditionnelle (modèle log-distance) ; ne remplace aucune mesure terrain.',
    }

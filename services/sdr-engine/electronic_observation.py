"""DORaM Electronic Observation Engine.

Unifies passive RF, Wi-Fi, Bluetooth Classic, BLE, authorized standard active
discovery, unintended EM emission analysis, active/passive correlation, and
explicitly labeled off-power RF/NLJD feasibility models.

Safety: RX-only SDR operation. No jamming, forced disconnects, anti-tracking
bypass, private content reconstruction, or automatic SDR transmission.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import threading
import numpy as np

OBSERVATION_MODES = ('PASSIF', 'ACTIF_AUTORISE', 'HYBRIDE')

DEVICE_OBSERVABILITY_MATRIX = [
    {'category': 'Smartphones', 'passive_rf': 'POSSIBLE (Wi-Fi/BLE/cellulaire si émission)', 'active_standard': 'LIMITÉE (anti-pistage/appairage)', 'off_power': 'SIMULATION_ONLY (NLJD/radar)', 'proof_level': 'PRESENCE_SIGNAL_ONLY'},
    {'category': 'Ordinateurs', 'passive_rf': 'POSSIBLE (Wi-Fi/BT/horloges parasites)', 'active_standard': 'POSSIBLE (services réseau autorisés / WoL)', 'off_power': 'SIMULATION_ONLY', 'proof_level': 'PROTOCOL_OR_ENERGY'},
    {'category': 'Tablettes', 'passive_rf': 'POSSIBLE (Wi-Fi/BLE)', 'active_standard': 'LIMITÉE', 'off_power': 'SIMULATION_ONLY', 'proof_level': 'PRESENCE_SIGNAL_ONLY'},
    {'category': 'Montres connectées', 'passive_rf': 'POSSIBLE (BLE intermittent)', 'active_standard': 'LIMITÉE (balise/découverte)', 'off_power': 'INDETERMINED', 'proof_level': 'BLE_ADV_IF_VISIBLE'},
    {'category': 'Écouteurs', 'passive_rf': 'POSSIBLE (BLE/Classic si boîtier ouvert)', 'active_standard': 'LIMITÉE', 'off_power': 'INDETERMINED', 'proof_level': 'BLE_OR_CLASSIC_EVENT'},
    {'category': 'Casques', 'passive_rf': 'POSSIBLE (BT Classic/BLE)', 'active_standard': 'POSSIBLE si découvrable', 'off_power': 'INDETERMINED', 'proof_level': 'BT_EVENT'},
    {'category': 'Balises (BLE/test)', 'passive_rf': 'ÉLEVÉE (annonces régulières CRC-24)', 'active_standard': 'POSSIBLE (scan CoreBluetooth autorisé)', 'off_power': 'INDETERMINED', 'proof_level': 'CRC24_VERIFIED_ADV'},
    {'category': 'Objets connectés (IoT)', 'passive_rf': 'POSSIBLE (2,4 GHz / sub-GHz)', 'active_standard': 'SELON PROTOCOLE AUTORISÉ', 'off_power': 'SIMULATION_ONLY', 'proof_level': 'PROTOCOL_OR_ENERGY'},
    {'category': 'Capteurs sans fil', 'passive_rf': 'POSSIBLE (rafales périodiques)', 'active_standard': 'RARE (souvent en veille)', 'off_power': 'SIMULATION_ONLY', 'proof_level': 'ENERGY_BURST'},
    {'category': 'Équipements Wi-Fi', 'passive_rf': 'ÉLEVÉE (balises/trafic)', 'active_standard': 'POSSIBLE (scan standard / ICMP autorisé)', 'off_power': 'INDETERMINED', 'proof_level': 'WIFI_OS_OR_PSD'},
    {'category': 'Bluetooth Classic', 'passive_rf': 'PARTIELLE (79×1 MHz hopping)', 'active_standard': 'POSSIBLE si découvrable', 'off_power': 'INDETERMINED', 'proof_level': 'HCI_OR_NATIVE'},
    {'category': 'BLE', 'passive_rf': 'ÉLEVÉE sur 37/38/39 (4 Méch/s)', 'active_standard': 'POSSIBLE (scan autorisé)', 'off_power': 'INDETERMINED', 'proof_level': 'CRC24_VERIFIED_ADV'},
    {'category': 'Radio propriétaire', 'passive_rf': 'POSSIBLE (détection énergétique/cyclostationnaire)', 'active_standard': 'NON SUPPORTÉ', 'off_power': 'INDETERMINED', 'proof_level': 'UNKNOWN_SIGNAL'},
    {'category': 'Électronique sans protocole', 'passive_rf': 'LIMITÉE (harmoniques / parasites proches)', 'active_standard': 'IMPOSSIBLE', 'off_power': 'SIMULATION_ONLY', 'proof_level': 'UNVERIFIED_ANOMALY'},
    {'category': 'Appareil en veille', 'passive_rf': 'INTERMITTENTE (réveils courts)', 'active_standard': 'LIMITÉE (WoL si configuré)', 'off_power': 'INDETERMINED', 'proof_level': 'LOW_DUTY_CYCLE'},
    {'category': 'Appareil non découvrable', 'passive_rf': 'POSSIBLE si actif', 'active_standard': 'AUCUNE RÉPONSE DE DÉCOUVERTE', 'off_power': 'INDETERMINED', 'proof_level': 'PASSIVE_ONLY'},
    {'category': 'Extinction apparente (réserve énergie)', 'passive_rf': 'TRÈS FAIBLE / RARE (RTC, NFC/UWB dédié)', 'active_standard': 'LIMITÉE', 'off_power': 'SIMULATION_ONLY', 'proof_level': 'INDETERMINED_WITHOUT_LAB'},
    {'category': 'Totalement hors tension', 'passive_rf': 'AUCUNE émission intentionnelle', 'active_standard': 'IMPOSSIBLE (aucune réponse radio)', 'off_power': 'NLJD_REQUIS (matériel externe)', 'proof_level': 'NOT_DETECTABLE_BY_B200MINI'},
]

NON_CONVENTIONAL_TECH_MATRIX = [
    {'technology': 'Radar RF actif', 'b200mini_compatible': False, 'reason': 'Nécessite TX/RX synchronisé, duplexage/isolation, antennes directives calibrées et cadre réglementaire.'},
    {'technology': 'Réflectométrie RF', 'b200mini_compatible': False, 'reason': 'Nécessite un générateur/coupleur directionnel et calibration VNA.'},
    {'technology': 'Radar passif bistatique', 'b200mini_compatible': False, 'reason': 'Exige deux canaux cohérents simultanés (référence + surveillance) ; le B200mini est mono-canal RX.'},
    {'technology': 'NLJD (Non-Linear Junction Detector)', 'b200mini_compatible': False, 'reason': 'Exige une émission forte propre à f0 et réception harmonique filtrée 2f0/3f0 (TX non activé, filtres absents).'},
]


def correlate_active_passive(pre_power_db, post_power_db, *,
                             solicitation_ack=False, latency_s=None,
                             noise_sigma_db=2.0, min_delta_db=3.0,
                             mode='ACTIF_AUTORISE'):
    """Compare activity before vs after an authorized solicitation.

    Refuses to promote a temporal coincidence into a confirmed response without
    a statistically significant delta AND protocol/control acknowledgement.
    """
    if mode not in ('ACTIF_AUTORISE', 'HYBRIDE'):
        return {'status': 'PASSIVE_MODE_NO_CORRELATION', 'confirmed': False}
    pre = [float(v) for v in pre_power_db if math.isfinite(float(v))]
    post = [float(v) for v in post_power_db if math.isfinite(float(v))]
    if len(pre) < 2 or len(post) < 2:
        return {'status': 'INSUFFICIENT_CONTROL_WINDOWS', 'confirmed': False}
    pre_med = float(np.median(pre))
    post_med = float(np.median(post))
    delta = post_med - pre_med
    thresh = max(min_delta_db, 2.5 * float(noise_sigma_db) / math.sqrt(min(len(pre), len(post))))
    energy_shift = delta >= thresh
    confirmed = bool(solicitation_ack and energy_shift)
    return {
        'status': 'CONFIRMED_RESPONSE' if confirmed else ('COINCIDENCE_UNCONFIRMED' if energy_shift else 'NO_RESPONSE_OBSERVED'),
        'confirmed': confirmed,
        'solicitation_ack': bool(solicitation_ack),
        'pre_median_rel_db': round(pre_med, 2),
        'post_median_rel_db': round(post_med, 2),
        'delta_db': round(delta, 2),
        'threshold_db': round(thresh, 2),
        'latency_s': round(float(latency_s), 4) if latency_s is not None and math.isfinite(latency_s) else None,
        'uncertainty_note': 'Une hausse d’énergie sans accusé de réception reste une coïncidence non confirmée.',
    }


def analyze_unintended_emissions(iq, sample_rate_sps, center_hz, *, nfft=2048):
    """Lightweight passive periodicity & harmonic-spur cue detector (no attribution)."""
    arr = np.asarray(iq, dtype=np.complex64).reshape(-1)
    if arr.size < nfft * 2 or not np.isfinite(arr).all():
        return {'status': 'INSUFFICIENT_SAMPLES', 'spurs': []}
    centered = arr - np.mean(arr)
    frames = centered[:(centered.size // nfft) * nfft].reshape(-1, nfft)
    w = np.hanning(nfft)
    spec = np.fft.fftshift(np.fft.fft(frames * w, axis=1), axes=1)
    psd = np.mean(np.abs(spec) ** 2, axis=0) / (nfft * float(np.sum(w ** 2)))
    psd_db = 10.0 * np.log10(np.maximum(psd, 1e-30))
    freqs = center_hz + np.fft.fftshift(np.fft.fftfreq(nfft, 1.0 / sample_rate_sps))
    floor_db = float(np.percentile(psd_db, 25))
    # Exclude DC leakage bins
    dc_mask = np.abs(freqs - center_hz) > (3.0 * sample_rate_sps / nfft)
    narrow = dc_mask & (psd_db > floor_db + 10.0)
    spur_indices = np.flatnonzero(narrow)
    # Envelope periodicity cue (normalized autocorrelation peak above lag 16)
    env = np.abs(centered[:min(centered.size, 32768)])
    env = env - np.mean(env)
    denom = float(np.dot(env, env))
    if denom > 0 and env.size > 128:
        ac = np.fft.irfft(np.abs(np.fft.rfft(env, n=2 * env.size)) ** 2)[:env.size // 2] / denom
        periodicity_peak = float(np.max(np.abs(ac[16:])))
    else:
        periodicity_peak = 0.0
    return {
        'status': 'EVALUATED',
        'floor_p25_rel_db': round(floor_db, 2),
        'narrow_spur_bins': int(spur_indices.size),
        'top_spur_hz': float(freqs[spur_indices[int(np.argmax(psd_db[spur_indices]))]]) if spur_indices.size else None,
        'envelope_periodicity_cue': round(periodicity_peak, 4),
        'device_attribution': 'UNKNOWN',
        'note': 'Indice spectral passif uniquement ; aucune attribution ni reconstruction de contenu.',
    }


def simulate_nljd_harmonic_response(*, tx_freq_hz=2.45e9, tx_power_dbm=20.0,
                                    target_distance_m=1.0, semiconductor_present=True):
    """Purely numerical NLJD feasibility model (explicitly SIMULATION — never real detection)."""
    if tx_freq_hz <= 0 or target_distance_m <= 0:
        raise ValueError('Positive frequency and distance required')
    c = 299_792_458.0
    f2 = 2.0 * tx_freq_hz
    f3 = 3.0 * tx_freq_hz
    fspl_f0 = 20.0 * math.log10(4.0 * math.pi * target_distance_m * tx_freq_hz / c)
    # Illustrative conversion efficiency (semiconductor favors 2f0, corrosion favors 3f0)
    conv_2f = -45.0 if semiconductor_present else -85.0
    conv_3f = -62.0 if semiconductor_present else -68.0
    rx_2f_dbm = tx_power_dbm - 2.0 * fspl_f0 + conv_2f - 6.0
    rx_3f_dbm = tx_power_dbm - 2.0 * fspl_f0 + conv_3f - 9.5
    return {
        'mode': 'SIMULATION',
        'physical_sensor_available': False,
        'tx_freq_hz': tx_freq_hz,
        'harmonic_2f0_hz': f2,
        'harmonic_3f0_hz': f3,
        'distance_m': target_distance_m,
        'semiconductor_present_truth': bool(semiconductor_present),
        'estimated_rx_2f0_dbm': round(rx_2f_dbm, 2),
        'estimated_rx_3f0_dbm': round(rx_3f_dbm, 2),
        'ratio_2f_minus_3f_db': round(rx_2f_dbm - rx_3f_dbm, 2),
        'b200mini_rx_note': '2f0 et 3f0 (>4,9 GHz / 7,35 GHz) dépassent souvent la plage 6 GHz du B200mini et exigent filtrage/TX dédié.',
    }


def tx_capability_audit():
    """Documented B200mini TX safety posture: TX remains strictly disabled in Rescue OS."""
    return {
        'hardware_has_tx_port': True,
        'rescue_os_tx_enabled': False,
        'mode': 'RX_ONLY_ENFORCED',
        'future_lab_prerequisite': 'Enceinte blindée ou charge fictive atténuée + autorisation réglementaire + validation séparée.',
    }


class ObservationModeController:
    """Thread-safe mode state (defaults strictly to PASSIF)."""

    def __init__(self):
        self._lock = threading.RLock()
        self._mode = 'PASSIF'
        self._authorized = False
        self._updated_utc = datetime.now(timezone.utc).isoformat()

    def set_mode(self, mode, *, authorized_by_operator=False):
        if mode not in OBSERVATION_MODES:
            raise ValueError(f'Mode attendu : {", ".join(OBSERVATION_MODES)}')
        if mode in ('ACTIF_AUTORISE', 'HYBRIDE') and authorized_by_operator is not True:
            raise ValueError('Autorisation explicite de l’opérateur requise pour les modes actifs.')
        with self._lock:
            self._mode = mode
            self._authorized = authorized_by_operator is True and mode != 'PASSIF'
            self._updated_utc = datetime.now(timezone.utc).isoformat()
            return self.snapshot()

    def snapshot(self):
        with self._lock:
            return {
                'mode': self._mode,
                'active_discovery_authorized': self._authorized,
                'updated_utc': self._updated_utc,
                'available_modes': list(OBSERVATION_MODES),
                'tx_audit': tx_capability_audit(),
            }

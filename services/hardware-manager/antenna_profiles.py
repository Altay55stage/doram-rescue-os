"""Declared passive-antenna profiles; no electrical identification or radio access.

Photograph inscriptions are kept apart from measured specifications. S11 is an
operator-entered instrument result at one frequency, never a gain calibration.
"""
import copy
import hashlib
import json
import math
from pathlib import Path
import threading
import uuid

from runtime import finite, utc, write_json
from lab_experiments import antenna_measurement

MISSIONS = ('SURVEY', 'DIRECTION_SEARCH', 'REFERENCE_COMPARISON')
CALIBRATION_STEPS = [
    'Identifier le VNA, son numéro et la date ; aucune mesure automatique sans instrument.',
    'Définir le plan de référence au connecteur de l’antenne ; décrire câbles et adaptateurs.',
    'Effectuer l’étalonnage un port ouvert/court-circuit/charge selon le fabricant.',
    'Vérifier une charge de référence indépendante avant de connecter l’antenne.',
    'Conserver orientation, environnement et polarisation ; balayer la bande de mission.',
    'Répéter le balayage après reconnexion et conserver les fichiers S1P originaux.',
    'Mesurer gain et diagramme séparément avec une antenne de référence ; S11 ne les fournit pas.',
]
CLAIMS = {
    'photo-black-logperiodic': {
        'shape': 'LOG_PERIODIC_DIRECTIONAL', 'quantity': 1,
        'frequency_min_hz': 1.3e9, 'frequency_max_hz': 10e9,
        'gain_text': '6–7 dBi annoncés sur la photographie', 'photo': 'IMG_4711.JPG'},
    'photo-blue-logperiodic': {
        'shape': 'LOG_PERIODIC_DIRECTIONAL', 'quantity': 1,
        'frequency_min_hz': None, 'frequency_max_hz': None,
        'gain_text': '6–9 dBi annoncés ; limite basse « 13 MHz » douteuse',
        'photo': 'IMG_4712.JPG', 'band_warning': 'Bande non utilisable comme spécification : marquage à vérifier.'},
    'photo-uwb-directional': {
        'shape': 'DIRECTIONAL', 'quantity': 1,
        'frequency_min_hz': 2.4e9, 'frequency_max_hz': 10.5e9,
        'gain_text': '« 10 dB » sur emballage ; grandeur et gain non vérifiés', 'photo': 'IMG_4710.JPG'},
    'photo-small-pair': {
        'shape': 'UNKNOWN', 'quantity': 2,
        'frequency_min_hz': None, 'frequency_max_hz': None,
        'gain_text': 'Inconnu', 'photo': 'IMG_4713.JPG'},
}


def _frequency(value):
    return finite(value, 'frequency_hz', 1e6, 20e9)


def _valid_band(antenna):
    # Existing calibrated=False user entries never become verified by having numbers.
    if antenna.get('calibrated') is not True:
        return None
    if antenna.get('specification_source') != 'INSTRUMENT_VERIFIED_BAND':
        return None
    try:
        low = _frequency(antenna['frequency_min_hz'])
        high = _frequency(antenna['frequency_max_hz'])
    except (ValueError, KeyError):
        return None
    return (low, high) if low <= high else None


def _receiver_identity(hardware):
    """Only accept connection identity and port supplied by the receiver backend."""
    if not isinstance(hardware, dict) or hardware.get('connected') is False:
        return None
    identity = {key: hardware.get(key) for key in ('receiver_id', 'rx_port', 'connection_id')}
    if identity['rx_port'] not in ('RX', 'RX2', 'TX/RX'):
        return None
    if any(not isinstance(value, str) or not value.strip() for value in identity.values()):
        return None
    return identity


def validate_measurement(obj, antennas):
    """Reuse the existing S11/ROS contract, adding explicit instrument declaration."""
    if not isinstance(obj, dict):
        raise ValueError('Objet mesure requis')
    if obj.get('measurement_kind', 'S11') != 'S11':
        raise ValueError('Seule une saisie S11 est acceptée ; le gain est une autre mesure')
    calibrated = obj.get('instrument_calibrated', False)
    if not isinstance(calibrated, bool):
        raise ValueError('instrument_calibrated : booléen requis')
    result = antenna_measurement(obj, antennas)
    supplied = obj.get('vswr')
    if supplied is not None:
        entered = finite(supplied, 'vswr', 1, 1e6)
        if abs(entered - result['vswr']) > max(.01, .01 * result['vswr']):
            raise ValueError('ROS saisi incompatible avec S11 (tolérance 1 %)')
    return {**result, 'measurement_kind': 'S11',
            'instrument_calibration_declared': calibrated,
            'measurement_verified_by_software': False,
            'scope': 'SINGLE_FREQUENCY_MATCHING_ONLY',
            'band_calibrated': False, 'electrically_identified': False}


def parse_touchstone_s1p(content):
    """Read bounded Touchstone 1.x single-port S data, never treating it as gain.

    Option defaults and DB/MA/RI conventions follow the IBIS Touchstone format.
    Version 2 keyword sections are explicitly unsupported rather than guessed.
    Ideal matching/reflection endpoints use null for non-finite dB/ROS values.
    """
    if not isinstance(content, str) or not content or len(content.encode('utf-8')) > 1_000_000:
        raise ValueError('S1P : texte requis, limité à 1 Mo')
    unit, form, resistance, options = 'GHZ', 'MA', 50., False
    multipliers = {'HZ': 1., 'KHZ': 1e3, 'MHZ': 1e6, 'GHZ': 1e9}
    points = []
    for line_number, raw in enumerate(content.splitlines(), 1):
        line = raw.split('!', 1)[0].strip()
        if not line:
            continue
        if line.startswith('['):
            raise ValueError('S1P : sections Touchstone 2 non prises en charge ; exporter en version 1')
        if line.startswith('#'):
            if options or points:
                raise ValueError('S1P : une seule ligne d’options avant les données')
            tokens = line[1:].upper().split()
            seen = set()
            index = 0
            while index < len(tokens):
                token = tokens[index]
                category = ('unit' if token in multipliers else 'format' if token in ('DB', 'MA', 'RI')
                            else 'parameter' if token == 'S' else 'resistance' if token == 'R' else None)
                if category is None or category in seen:
                    raise ValueError('S1P : options attendues Hz/kHz/MHz/GHz, S, DB/MA/RI, R ohms')
                seen.add(category)
                if category == 'unit': unit = token
                elif category == 'format': form = token
                elif category == 'resistance':
                    index += 1
                    if index >= len(tokens): raise ValueError('S1P : résistance de référence manquante')
                    resistance = finite(tokens[index], 'reference_impedance_ohm', 1e-9, 1e9)
                index += 1
            options = True
            continue
        if not options:
            raise ValueError('S1P : ligne d’options # requise avant les données')
        values = line.split()
        if len(values) != 3:
            raise ValueError(f'S1P ligne {line_number} : fréquence et une paire S11 requises')
        frequency = finite(values[0], 'frequency', 1e-12, 20e9) * multipliers[unit]
        if not 0 < frequency <= 20e9:
            raise ValueError('S1P : fréquence normalisée hors intervalle 0–20 GHz')
        if points and frequency <= points[-1]['frequency_hz']:
            raise ValueError('S1P : fréquences strictement croissantes requises')
        first = finite(values[1], 'S11 first', -1e6, 1e6)
        second = finite(values[2], 'S11 second', -1e6, 1e6)
        if form == 'DB':
            if first > 0: raise ValueError('S1P : S11 positif incompatible avec cette importation d’antenne passive')
            if first < -6000: raise ValueError('S1P : amplitude dB hors précision numérique prise en charge')
            magnitude = 10 ** (first / 20)
            angle = second
        elif form == 'MA':
            magnitude, angle = first, second
        else:
            magnitude, angle = math.hypot(first, second), math.degrees(math.atan2(second, first))
        if not 0 <= magnitude <= 1:
            raise ValueError('S1P : module S11 attendu entre 0 et 1 pour une antenne passive')
        s11_db = 20 * math.log10(magnitude) if magnitude else None
        points.append({'frequency_hz': frequency, 'reflection_magnitude': magnitude,
                       'phase_deg': angle, 's11_db': s11_db,
                       'return_loss_db': -s11_db if s11_db is not None else None,
                       'vswr': (1 + magnitude) / (1 - magnitude) if magnitude < 1 else None,
                       'endpoint': 'PERFECT_MATCH' if magnitude == 0 else
                                   'TOTAL_REFLECTION' if magnitude == 1 else 'FINITE'})
        if len(points) > 2048:
            raise ValueError('S1P : 2048 points maximum par balayage')
    if not points:
        raise ValueError('S1P : aucune mesure')
    return {'format': 'TOUCHSTONE_1_SINGLE_PORT_S', 'input_frequency_unit': unit,
            'input_pair_format': form, 'reference_impedance_ohm': resistance,
            'point_count': len(points), 'points': points,
            'source_sha256': hashlib.sha256(content.encode('utf-8')).hexdigest(),
            'derived_units': {'frequency': 'Hz', 's11': 'dB', 'phase': 'degrees', 'vswr': 'ratio'},
            'scope': 'IMPORTED_REFLECTION_SWEEP_ONLY', 'band_calibrated': False,
            'gain_calibrated': False, 'electrically_identified': False,
            'limitations': ['Un import ne vérifie ni l’instrument ni son étalonnage.',
                           'Un S11 ne mesure ni gain, ni diagramme, ni présence humaine.',
                           'Les valeurs infinies idéales sont null avec un endpoint explicite.',
                           'Aucune interpolation ni renormalisation d’impédance automatique.']}


def profile_inventory(antennas, measurements=(), frequency_hz=2.4e9, mission='DIRECTION_SEARCH'):
    """Return conservative mission advice without changing RX gain or bandwidth."""
    frequency = _frequency(frequency_hz)
    if mission not in MISSIONS:
        raise ValueError('Mission attendue : ' + ', '.join(MISSIONS))
    profiles = []
    for antenna in antennas:
        claimed = copy.deepcopy(CLAIMS.get(antenna['id'], {
            'shape': 'UNKNOWN', 'quantity': 1, 'frequency_min_hz': None,
            'frequency_max_hz': None, 'gain_text': 'Voir déclaration opérateur'}))
        claimed['provenance'] = 'USER_PHOTOS_UNVERIFIED' if antenna['id'] in CLAIMS else 'OPERATOR_DECLARED_UNVERIFIED'
        band = _valid_band(antenna)
        low, high = claimed.get('frequency_min_hz'), claimed.get('frequency_max_hz')
        if band:
            compatibility = 'VERIFIED_IN_BAND' if band[0] <= frequency <= band[1] else 'VERIFIED_OUT_OF_BAND'
        elif low is not None and high is not None:
            compatibility = 'CLAIMED_IN_BAND' if low <= frequency <= high else 'CLAIMED_OUT_OF_BAND'
        else:
            compatibility = 'UNKNOWN'
        entries = []
        invalid = 0
        for record in measurements:
            if record.get('antenna_id') != antenna['id']:
                continue
            try:
                # Revalidate existing records; a JSON value cannot establish a calibration.
                checked = antenna_measurement(record, antennas)
            except (ValueError, TypeError):
                invalid += 1
                continue
            entries.append({key: record.get(key, checked.get(key)) for key in
                            ('created_utc', 'frequency_hz', 's11_db', 'instrument', 'operator_note')})
            entries[-1].update(vswr=checked['vswr'], provenance='OPERATOR_ENTERED_INSTRUMENT_MEASUREMENT',
                              instrument_calibration_declared=record.get('instrument_calibration_declared') is True,
                              verified_by_software=False)
        directional = claimed['shape'] in ('LOG_PERIODIC_DIRECTIONAL', 'DIRECTIONAL')
        supported = compatibility in ('VERIFIED_IN_BAND', 'CLAIMED_IN_BAND')
        recommended = supported and (mission != 'DIRECTION_SEARCH' or directional)
        if compatibility.endswith('OUT_OF_BAND'):
            reason = 'Fréquence hors bande documentée/annoncée : choisir un autre profil ou mesurer avant usage.'
        elif compatibility == 'UNKNOWN':
            reason = 'Bande inconnue : caractériser avant de recommander cette antenne.'
        elif mission == 'DIRECTION_SEARCH' and not directional:
            reason = 'Directivité non établie : ne pas en déduire une direction.'
        elif mission == 'REFERENCE_COMPARISON':
            reason = 'Comparaison A–B–A–B à géométrie, gain RX et source constants ; gain absolu non déduit.'
        elif mission == 'SURVEY':
            reason = 'Essai de réception possible ; tourner une antenne directive pour couvrir les azimuts.'
        else:
            reason = 'Essai de rotation/déplacement possible ; orientation et polarisation à conserver entre mesures.'
        profiles.append({**copy.deepcopy(antenna), 'claimed': claimed,
                         'technical_details': {
                             'shape': claimed['shape'],
                             'directivity': 'DIRECTIONAL' if directional else 'UNKNOWN',
                             'connector': antenna.get('connector', 'UNKNOWN'),
                             'polarization': antenna.get('polarization', 'UNKNOWN'),
                             'gain_by_band': copy.deepcopy(antenna.get('gain_by_band', [])),
                             'beamwidth_by_band': copy.deepcopy(antenna.get('beamwidth_by_band', [])),
                             'reference_cable_loss_db': antenna.get('reference_cable_loss_db'),
                             'specification_provenance': antenna.get('specification_source', claimed['provenance']),
                         },
                         'verified_band_hz': list(band) if band else None,
                         'frequency_hz': frequency, 'compatibility': compatibility,
                         'recommended_for_trial': recommended, 'recommendation': reason,
                         'recommendation_confidence': 'VERIFIED_BAND_ONLY' if band else 'UNVERIFIED_SPECIFICATIONS',
                         's11_measurements': entries[-500:], 'invalid_measurements_ignored': invalid,
                         'gain_calibrated': False, 'electrically_identified': False,
                         'rx_settings_changed': False})
    profiles.sort(key=lambda p: (not p['recommended_for_trial'], p['compatibility'] != 'VERIFIED_IN_BAND', p['id']))
    return {'mission': mission, 'frequency_hz': frequency, 'profiles': profiles,
            'selection_method': 'EXPLICIT_PROFILE_ID_ONLY', 'electrical_detection_available': False,
            'limits': ['Une antenne passive ne communique pas son identité au logiciel.',
                       'Une valeur S11 décrit une adaptation à une fréquence, pas le gain ni une bande entière.',
                       'Les recommandations ne changent aucun réglage radio et ne garantissent pas la réception.']}


class AntennaProfiles:
    """Persist explicit selection separately, preserving the original inventory."""
    def __init__(self, root):
        self.root = Path(root)
        self.inventory_file = self.root / 'data/antennas.json'
        self.measurements_file = self.root / 'data/antenna_measurements.json'
        self.selection_file = self.root / 'data/antenna_selection.json'
        self.lock = threading.RLock()

    def _inventory(self):
        return json.loads(self.inventory_file.read_text())

    def snapshot(self, frequency_hz=2.4e9, mission='DIRECTION_SEARCH', *, hardware=None):
        with self.lock:
            antennas = self._inventory()
            measurements = json.loads(self.measurements_file.read_text()) if self.measurements_file.exists() else []
            result = profile_inventory(antennas, measurements, frequency_hz, mission)
            selected = json.loads(self.selection_file.read_text()) if self.selection_file.exists() else None
            ids = {p['id'] for p in result['profiles']}
            # Deleted/renamed IDs cannot silently select another physical antenna.
            result['selection'] = selected if selected and selected.get('antenna_id') in ids else None
            result['selection_status'] = ('EXPLICIT_PROFILE_RESTORED' if result['selection'] else
                                          'SAVED_PROFILE_MISSING' if selected else 'NOT_SELECTED')
            result['setup'] = self._setup_status(result['selection'], hardware)
            result['touchstone_sweeps'] = self._sweeps()
            for profile in result['profiles']:
                nearby = []
                for sweep in result['touchstone_sweeps']:
                    if (sweep['antenna_id'] != profile['id'] or
                            not sweep['source_integrity_verified'] or
                            sweep['reference_impedance_ohm'] != 50):
                        continue
                    point = min(sweep['points'], key=lambda p: abs(p['frequency_hz'] - result['frequency_hz']))
                    difference = abs(point['frequency_hz'] - result['frequency_hz'])
                    if difference <= result['frequency_hz'] * .005:
                        nearby.append({**point, 'sweep_id': sweep['id'],
                                       'frequency_difference_hz': difference,
                                       'reference_impedance_ohm': 50,
                                       'instrument_calibration_declared': sweep['instrument_calibration_declared'],
                                       'basis': 'NEAREST_MEASURED_POINT_WITHIN_0_5_PERCENT_NO_INTERPOLATION'})
                profile['measured_matching_near_frequency'] = nearby
                profile['calibration_files'] = [
                    {'id': sweep['id'], 'filename': sweep['filename'],
                     'kind': 'S11_MATCHING_ONLY', 'sha256': sweep['source_sha256'],
                     'integrity_verified': sweep['source_integrity_verified']}
                    for sweep in result['touchstone_sweeps'] if sweep['antenna_id'] == profile['id']
                ]
            comparable = [(p, point) for p in result['profiles'] if p['recommended_for_trial']
                          for point in p['measured_matching_near_frequency']
                          if point['instrument_calibration_declared']]
            best = min(comparable, key=lambda pair: pair[1]['reflection_magnitude']) if comparable else None
            result['matching_comparison'] = {
                'best_matching_trial_antenna_id': best[0]['id'] if best else None,
                'measured_point': best[1] if best else None,
                'scope': 'LOWEST_IMPORTED_REFLECTION_ONLY_NOT_BEST_GAIN_OR_RANGE',
                'reason': ('Adaptation comparée sur des points proches à 50 Ω et étalonnage déclaré ; '
                           'ce classement ne démontre ni meilleur gain ni meilleure portée.' if best else
                           'Aucun point S11 comparable et étalonnage déclaré à proximité de la fréquence de mission.')}
            result['calibration_steps'] = list(CALIBRATION_STEPS)
            result['recommendation_constraints'] = {
                'terrain_effects': 'Forêt/ville : multitrajet et absorption à mesurer sur place ; aucun gain compensateur garanti.',
                'drone_mass': 'Masse, fixation et polarisation à vérifier physiquement ; aucune masse inventée.',
                'protocol': 'La compatibilité suit la fréquence réelle, sans distinguer Wi-Fi/BLE à fréquence égale.'}
            return result

    @staticmethod
    def _setup_status(selection, hardware):
        identity = _receiver_identity(hardware)
        confirmation = selection.get('confirmation') if selection else None
        if not selection:
            status = 'NOT_SELECTED'
        elif not identity:
            status = 'RECEIVER_OR_PORT_UNKNOWN'
        elif identity['rx_port'] != selection['rx_port']:
            status = 'PORT_MISMATCH'
        elif not confirmation or confirmation.get('receiver') != identity:
            status = 'CONFIRMATION_REQUIRED'
        else:
            status = 'OPERATOR_CONFIRMED'
        return {'status': status, 'receiver': identity,
                'antenna_id': selection['antenna_id'] if selection else None,
                'confirmation': confirmation if status == 'OPERATOR_CONFIRMED' else None,
                'physical_connection_verified': False, 'electrically_identified': False}

    def setup(self, hardware=None):
        """Return the selection binding without loading the complete VNA archive."""
        with self.lock:
            selection = json.loads(self.selection_file.read_text()) if self.selection_file.exists() else None
            if selection and selection.get('antenna_id') not in {a['id'] for a in self._inventory()}:
                selection = None
            return self._setup_status(selection, hardware)

    def confirm_setup(self, obj, hardware):
        allowed = {'antenna_id', 'physically_connected', 'bearing_deg', 'cable_loss_db', 'cable_id', 'terrain_id'}
        if not isinstance(obj, dict) or set(obj) - allowed or obj.get('physically_connected') is not True:
            raise ValueError('Confirmation explicite du branchement requise')
        identity = _receiver_identity(hardware)
        if not identity:
            raise ValueError('Récepteur et port RX effectif indisponibles')
        bearing = obj.get('bearing_deg')
        if bearing is not None:
            bearing = finite(bearing, 'bearing_deg', 0, 360) % 360
        loss = obj.get('cable_loss_db')
        if loss is not None:
            loss = finite(loss, 'cable_loss_db', 0, 80)
        cable = obj.get('cable_id')
        if cable is not None and (not isinstance(cable, str) or not cable.strip() or len(cable) > 160):
            raise ValueError('Identifiant de câble non valide')
        terrain = obj.get('terrain_id')
        if terrain is not None and (not isinstance(terrain, str) or not terrain.strip() or len(terrain) > 160):
            raise ValueError('Identifiant de terrain non valide')
        with self.lock:
            selection = json.loads(self.selection_file.read_text()) if self.selection_file.exists() else None
            if (not selection or selection.get('antenna_id') != obj.get('antenna_id')
                    or selection.get('antenna_id') not in {a['id'] for a in self._inventory()}):
                raise ValueError('Sélectionner le profil à confirmer')
            if identity['rx_port'] != selection['rx_port']:
                raise ValueError('Le port sélectionné diffère du port RX effectif')
            selection['confirmation'] = {
                'receiver': identity, 'confirmed_utc': utc(), 'physically_connected_declared': True,
                'bearing_deg': bearing, 'bearing_reference': 'TRUE_NORTH' if bearing is not None else None,
                'cable_loss_db': loss, 'cable_id': cable, 'terrain_id': terrain,
                'provenance': 'OPERATOR_DECLARATION', 'physical_connection_verified': False,
            }
            write_json(self.selection_file, selection)
            return self._setup_status(selection, hardware)

    def _sweeps(self):
        directory = self.root / 'data/antenna_sweeps'
        results = []
        for path in sorted(directory.glob('sweep_*/sweep.json'), reverse=True)[:100]:
            record = json.loads(path.read_text())
            original = path.parent / 'original.s1p'
            record['source_integrity_verified'] = (original.is_file() and
                hashlib.sha256(original.read_bytes()).hexdigest() == record['source_sha256'])
            results.append(record)
        return sorted(results, key=lambda record: record['created_utc'], reverse=True)

    def import_touchstone(self, obj):
        """Save the supplied text plus derived sweep, separate from manual points."""
        if not isinstance(obj, dict): raise ValueError('Objet import S1P requis')
        if set(obj) - {'antenna_id', 'filename', 'content', 'instrument', 'instrument_calibrated', 'operator_note'}:
            raise ValueError('Champ d’import S1P inconnu')
        with self.lock:
            if obj.get('antenna_id') not in {a['id'] for a in self._inventory()}:
                raise ValueError('Antenne inconnue')
            filename = obj.get('filename', '')
            if not isinstance(filename, str) or '/' in filename or '\\' in filename or not filename.lower().endswith('.s1p') or len(filename) > 200:
                raise ValueError('Nom de fichier .s1p simple requis')
            instrument = obj.get('instrument', '')
            if not isinstance(instrument, str) or not instrument.strip() or len(instrument) > 300:
                raise ValueError('Instrument identifié requis, 300 caractères maximum')
            calibrated = obj.get('instrument_calibrated', False)
            if not isinstance(calibrated, bool): raise ValueError('instrument_calibrated : booléen requis')
            note = obj.get('operator_note', '')
            if not isinstance(note, str) or len(note) > 4000: raise ValueError('Note limitée à 4000 caractères')
            sweep = parse_touchstone_s1p(obj.get('content'))
            directory = self.root / 'data/antenna_sweeps'
            if len(list(directory.glob('sweep_*/sweep.json'))) >= 100:
                raise ValueError('100 balayages enregistrés ; archiver avant de continuer')
            identifier = 'sweep_' + uuid.uuid4().hex
            target = directory / identifier
            target.mkdir(parents=True, exist_ok=False)
            raw_path = target / 'original.s1p'
            raw_path.write_bytes(obj['content'].encode('utf-8'))
            result = {**sweep, 'id': identifier, 'created_utc': utc(), 'antenna_id': obj['antenna_id'],
                      'filename': filename, 'instrument': instrument.strip(), 'operator_note': note,
                      'instrument_calibration_declared': calibrated,
                      'provenance': 'OPERATOR_IMPORTED_INSTRUMENT_FILE',
                      'measurement_verified_by_software': False,
                      'source_path': str(raw_path.relative_to(self.root))}
            write_json(target / 'sweep.json', result)
            return result

    def select(self, obj):
        if not isinstance(obj, dict) or set(obj) - {'antenna_id', 'rx_port'}:
            raise ValueError('antenna_id et rx_port seulement')
        with self.lock:
            ident = obj.get('antenna_id')
            if ident not in {a['id'] for a in self._inventory()}:
                raise ValueError('Antenne inconnue : choisir un identifiant inventorié')
            port = obj.get('rx_port', 'RX')
            if port not in ('RX', 'RX2', 'TX/RX'):
                raise ValueError('Port RX, RX2 ou TX/RX requis')
            selection = {'antenna_id': ident, 'rx_port': port, 'selected_utc': utc(),
                         'provenance': 'OPERATOR_SELECTED_PROFILE', 'electrically_identified': False,
                         'physical_connection_verified': False, 'rx_settings_changed': False}
            write_json(self.selection_file, selection)
            return selection

    def measure(self, obj):
        with self.lock:
            result = validate_measurement(obj, self._inventory())
            records = json.loads(self.measurements_file.read_text()) if self.measurements_file.exists() else []
            if len(records) >= 500:
                raise ValueError('500 mesures enregistrées ; archiver avant de continuer')
            write_json(self.measurements_file, [*records, result])
            return result

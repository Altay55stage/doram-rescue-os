'use strict';

(function (root) {
  const validPoint = point => Array.isArray(point) && point.length === 2 &&
    point.every(Number.isFinite) && Math.abs(point[0]) <= 85 && Math.abs(point[1]) <= 180;

  function validPerimeter(points) {
    if (!Array.isArray(points) || points.length < 3 || points.length > 64 || !points.every(validPoint)) return false;
    const origin = points[0];
    const vectors = points.map(([lat, lon]) => [lon - origin[1], lat - origin[0]]);
    const area = vectors.reduce((sum, [x, y], i) => {
      const [nextX, nextY] = vectors[(i + 1) % vectors.length];
      return sum + x * nextY - y * nextX;
    }, 0);
    return Math.abs(area) > 1e-12 && vectors.every(([x]) => Math.abs(x) < 180);
  }

  const validPlanningRadius = radius => Number.isInteger(radius) && radius >= 25 && radius <= 5000;

  function planningArea(data) {
    const area = data?.planning_area;
    const center = [area?.center?.latitude_deg, area?.center?.longitude_deg];
    if (!data?.active || area?.kind !== 'PLANNING_AREA' || area.center?.mode !== 'REAL' ||
        !validPoint(center) || !validPlanningRadius(area.radius_m)) return null;
    return {center, radius: area.radius_m};
  }

  function liveGuidance(mission, now = Date.now()) {
    if (mission?.mode !== 'REAL' || mission.map_guidance?.mode !== 'REAL') return null;
    const allowed = mission.map_guidance.live_age_limit_s;
    return mission.map_guidance.sources.find(source => {
      const points = source.points || [];
      const age = (now - Date.parse(points.at(-1)?.captured_utc)) / 1000;
      return source.current === true && age >= -2 && age <= allowed;
    }) || null;
  }

  function liveInitialZone(zone, now = Date.now()) {
    if (zone?.mode !== 'REAL' || zone.status !== 'CONDITIONAL_INITIAL' ||
        zone.method !== 'CALIBRATED_LOG_DISTANCE_SINGLE_POSITION') return null;
    const age = (now - Date.parse(zone.observed_utc)) / 1000;
    const radius = zone.uncertainty?.radius_m;
    const center = zone.receiver_center;
    if (age >= -2 && age <= 45 && Number.isFinite(radius) && radius > 0 && radius <= 250 &&
        Number.isFinite(center?.x_m) && Number.isFinite(center?.y_m)) return zone;
    return null;
  }

  function bindPolling(root, onPoll, onSuspend) {
    let timer = null;
    const resume = () => {
      if (timer === null) timer = root.setInterval(onPoll, 2500);
      onPoll();
    };
    root.addEventListener('pageshow', resume);
    root.addEventListener('pagehide', () => {
      root.clearInterval(timer);
      timer = null;
      onSuspend();
    });
    root.addEventListener('online', onPoll);
    root.addEventListener('offline', onSuspend);
    root.document.addEventListener('visibilitychange', () => {
      if (!root.document.hidden) onPoll();
    });
    resume();
  }

  function snapshotClock(dateHeader, started, received) {
    const utc = Date.parse(dateHeader);
    if (!Number.isFinite(utc)) return null;
    // HTTP Date has one-second resolution. Use the latest possible server
    // time for expiry checks, accounting for the round-trip transit.
    return {utcUpperMs: utc + 1000 + received - started, localMonotonicMs: received};
  }

  if (typeof module !== 'undefined') module.exports = {
    validPerimeter, validPlanningRadius, planningArea, liveGuidance, liveInitialZone, bindPolling, snapshotClock,
  };
  if (!root.document) return;
  const $ = id => document.getElementById(id);
  const helpers = root.RescueSearchMap;
  const L = root.L;
  const map = L.map('mission-map').setView([46.6, 2.3], 6);
  const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19, attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  }).addTo(map);
  const footprint = L.layerGroup().addTo(map);
  const overlays = L.layerGroup().addTo(map);
  let snapshot, online = false, pending = false, polling = false, requestVersion = 0;
  let pollController, serverClock;
  let message = '', tileFailed = false, fitted = false, drawing = null, placing = false;
  let perimeter = [], watch = null, sending = false, stamp = 0;
  let proposal = null, proposalKey = '', proposalLayer = null;
  let missionId = null, layerKey = null;

  try {
    const saved = JSON.parse(localStorage.getItem('doram-operation-perimeter') || '[]');
    if (validPerimeter(saved)) perimeter = saved;
    const radius = Number(localStorage.getItem('doram-planning-radius-m'));
    if (validPlanningRadius(radius)) $('planning-radius').value = String(radius);
  } catch (_) {}

  async function api(path, body) {
    const options = {cache: 'no-store', signal: AbortSignal.timeout(45000)};
    if (body !== undefined) Object.assign(options, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    });
    const response = await fetch('/api/' + path, options);
    const data = await response.json();
    if (!response.ok || data.error) throw Error(data.error || 'HTTP ' + response.status);
    return data;
  }

  function missionTime() {
    return serverClock ? serverClock.utcUpperMs + performance.now() - serverClock.localMonotonicMs : Date.now();
  }

  function display(id, value, tone = '', detail = '') {
    const el = $(id);
    if (el.textContent !== value) el.textContent = value;
    el.dataset.tone = tone;
    el.title = detail;
  }

  function pointsFor(source) {
    return (source?.points || []).filter(p => p.position && Number.isFinite(p.position.x_m)
      && Number.isFinite(p.position.y_m));
  }

  function printable(value, unit, decimals = 1) {
    return Number.isFinite(value) ? value.toFixed(decimals) + ' ' + unit : 'indéterminé';
  }

  function popup(title, lines) {
    const node = document.createElement('div');
    const heading = document.createElement('strong');
    heading.textContent = title;
    node.append(heading);
    for (const line of lines) {
      if (!line) continue;
      const p = document.createElement('p');
      p.textContent = line;
      node.append(p);
    }
    return node;
  }

  function renderPerimeter() {
    footprint.clearLayers();
    proposalLayer = null;
    if (perimeter.length) L.polygon(perimeter, {
      color: '#006172', dashArray: '7 5', fillOpacity: .07,
    }).bindTooltip('Périmètre manuel de mission').addTo(footprint);
    else if (proposal) proposalLayer = L.circle(proposal.center, {
      radius: proposal.radius, color: '#006172', dashArray: '7 5', fill: false,
    }).bindTooltip('Périmètre proposé · planification uniquement').addTo(footprint);
    if (drawing?.length) {
      L.polyline(drawing, {color: '#755100', dashArray: '4 3'}).addTo(footprint);
      for (const point of drawing) L.circleMarker(point, {
        radius: 5, color: '#755100', interactive: false,
      }).addTo(footprint);
    }
    $('draw').setAttribute('aria-pressed', String(drawing !== null));
    $('cancel-draw').hidden = !drawing && !placing;
    $('commit-perimeter').hidden = drawing === null;
    $('commit-perimeter').disabled = !validPerimeter(drawing);
  }

  function viewport() {
    const receiver = online && helpers.currentReceiver(snapshot?.receiver, missionTime() / 1000);
    const position = receiver && helpers.liveCoordinate(receiver);
    if (perimeter.length) map.fitBounds(perimeter, {maxZoom: 18, padding: [32, 32]});
    else if (proposalLayer) map.fitBounds(proposalLayer.getBounds(), {maxZoom: 18, padding: [32, 32]});
    else if (position) map.setView(position, 17);
    else return;
    fitted = true;
  }

  function addObservation(position, title, lines, color = '#874000') {
    if (!validPoint(position)) return;
    L.circleMarker(position, {radius: 6, color, weight: 2, fillOpacity: .66})
      .bindPopup(popup(title, lines)).addTo(overlays);
  }

  function drawEvidence(data, receiver, guide) {
    const mission = data.mission;
    const capture = data.rf.capture;
    const isGuiding = $('guidance').getAttribute('aria-pressed') === 'true';
    const initialZones = (mission.sources || []).map(source => liveInitialZone(source.initial_zone, missionTime())).filter(Boolean);
    const newKey = JSON.stringify([receiver?.timestamp_s, receiver?.valid_from_s,
      data.track.at(-1)?.timestamp_s, data.windows.at(-1)?.timestamp_s,
      data.reception, mission.events?.at(-1)?.id, mission.sources, initialZones, isGuiding,
      guide?.points?.at(-1), data.coverage, capture?.captured_utc, capture?.iq_sha256, capture?.iq_samples_sha256,
      data.model?.iq_sha256, data.rf.bluetooth_advertising?.source_iq_sha256]);
    if (newKey === layerKey) return;
    layerKey = newKey;
    overlays.clearLayers();
    for (const track of helpers.liveTrackSegments(data.track)) {
      if (track.length > 1) L.polyline(track, {color: '#164e9b', weight: 3})
        .bindTooltip('Parcours mesuré du récepteur').addTo(overlays);
    }
    const grouped = new Map();
    for (const w of data.windows) {
      const position = helpers.liveCoordinate(w.receiver);
      if (w.mode !== 'REAL' || !w.band_eligible || !validPoint(position)) continue;
      const key = position.map(v => v.toFixed(5)).join(',');
      const entry = grouped.get(key);
      const notes = entry?.notes || [];
      if (w.iq_sha256 === data.model?.iq_sha256 && data.model.model_region_count > 0) {
        notes.push(`TorchSig MPS · ${data.model.model_region_count} régions RF sans attribution`);
      }
      const ble = data.rf.bluetooth_advertising;
      if (w.iq_sha256 === ble?.source_iq_sha256 && ble.crc_valid === true) {
        notes.push(`Publicité BLE CRC valide · canal ${ble.channel} · connexion inconnue`);
      }
      grouped.set(key, {position, w, count: (entry?.count || 0) + 1, notes});
    }
    for (const {position, w, count, notes} of grouped.values()) {
      const sameCapture = w.iq_retained === false
        ? Boolean(w.iq_samples_sha256 && w.iq_samples_sha256 === capture?.iq_samples_sha256
                  && w.time_utc === capture?.captured_utc)
        : Boolean(w.iq_sha256 && w.iq_sha256 === capture?.iq_sha256);
      const candidates = w.candidates?.length ? w.candidates : sameCapture ? capture.candidates || [] : [];
      addObservation(position, w.backend === 'GNU_RADIO_IIO' ? 'Mesure GNU Radio au récepteur' : 'Mesure SDR au récepteur', [
        w.time_utc, count + ' fenêtres à ce point',
        printable(w.center_hz / 1e6, 'MHz', 3) + ' · ' + printable(w.nominal_duration_s * 1000, 'ms'),
        'Position ± ' + printable(w.receiver.accuracy_m, 'm'),
        ...(w.iq_retained === false ? ['Mesures dérivées conservées · I/Q brut absent'] : []),
        w.antenna_profile ? 'Antenne ' + w.antenna_profile + ' · ' + w.antenna_port : 'Profil non confirmé' + (w.antenna_port ? ' · ' + w.antenna_port : ''),
        ...notes,
        ...candidates.slice(0, 3).map(c => [
          printable(c.center_hz / 1e6, 'MHz', 3),
          c.bandwidth_valid || c.width_valid ? printable(c.width_hz / 1e3, 'kHz') : 'largeur indéterminée',
          printable(c.above_floor_db, 'dB au-dessus du bruit'),
        ].join(' · ')),
      ]);
    }
    for (const r of data.reception) {
      if (r.kind !== 'RECEPTION_LOCATION_NOT_EMITTER') continue;
      addObservation([r.latitude_deg, r.longitude_deg], 'Activité radio au point de réception', [
        r.last_seen_utc, r.ble_packets ? r.ble_packets + ' paquets BLE vérifiés' : '',
        r.rf_candidates ? r.rf_candidates + ' régions RF candidates' : '',
        'Position ± ' + printable(r.position_accuracy_m, 'm'),
      ]);
    }
    if (mission.mode === 'REAL' && mission.anchor) {
      for (const e of mission.events || []) {
        addObservation(helpers.geographic(e.position, mission.anchor), 'Relevé Wi-Fi au récepteur', [
          e.captured_utc, printable(e.power_db, e.power_unit || 'dBm'),
          printable(e.frequency_hz / 1e6, 'MHz', 3), e.quality?.reason,
        ], '#285773');
      }
      for (const {zone} of mission.sources || []) {
        if (!helpers.validZone(zone)) continue;
        const ring = zone.polygon.map(p => helpers.geographic(p, mission.anchor));
        if (!ring.every(validPoint)) continue;
        L.polygon(ring, {color: '#087651', fillOpacity: .23}).bindPopup(popup('Zone candidate', [
          zone.method, zone.justification, 'Incertitude du modèle · ' + printable(zone.uncertainty?.radius_m, 'm'),
          'Présence humaine indéterminée',
        ])).addTo(overlays);
      }
      for (const zone of initialZones) {
        const center = helpers.geographic(zone.receiver_center, mission.anchor);
        if (!validPoint(center)) continue;
        L.circle(center, {radius: zone.uncertainty.radius_m, color: '#976116',
          dashArray: '6 5', fillOpacity: .11}).bindPopup(popup('Incertitude initiale conditionnelle', [
          zone.observed_utc, 'Rayon du modèle · ' + printable(zone.uncertainty.radius_m, 'm'),
          'Centre au point de réception · aucune direction établie',
          'Sensibilité du modèle · confiance terrain inconnue',
        ])).addTo(overlays);
      }
      if (isGuiding && guide) {
        const points = pointsFor(guide);
        const colors = {HOT: '#a33015', COLD: '#2053a0', TEPID: '#8b5900', NEUTRAL: '#404e5d'};
        for (const p of points) {
          addObservation(helpers.geographic(p.position, mission.anchor), 'Chaud/froid', [
            p.reason, printable(p.power_db, p.power_unit),
            p.comparison ? 'Variation ' + printable(p.comparison.change_db, 'dB') : '',
            'Position ± ' + printable(p.position.accuracy_m, 'm'),
          ], colors[p.tone]);
        }
        const last = points.at(-1);
        const previous = points.find(p => p.id === last?.comparison_position_id);
        if (previous && ['CONTINUE', 'RETURN'].includes(last.direction)) {
          const line = [previous, last].map(p => helpers.geographic(p.position, mission.anchor));
          if (line.every(validPoint)) L.polyline(line, {color: colors[last.tone], weight: 5, dashArray: '5 5'})
            .bindTooltip(last.reason).addTo(overlays);
        }
      }
    }
    const sector = helpers.conditionalGeometry(data.coverage);
    if (sector?.every(validPoint)) L.polygon(sector, {
      color: '#64308c', dashArray: '5 5', fillOpacity: .1,
    }).bindPopup(popup('Couverture conditionnelle', [
      'Rayon du modèle ' + printable(data.coverage.radius_m, 'm'),
      data.coverage.calibration_id,
    ])).addTo(overlays);
    if (receiver) {
      const p = helpers.liveCoordinate(receiver);
      if (p) L.circleMarker(p, {radius: 9, color: '#123c71', fillColor: '#4e9ce8', fillOpacity: 1})
        .bindPopup(popup(receiver.fixed_station ? 'Station fixe déclarée' : 'Position du récepteur', [
          'Précision ± ' + printable(receiver.accuracy_m, 'm'), 'Position du capteur',
        ])).addTo(overlays);
    }
  }

  function diagnostics(data) {
    if (!$('technical').open) return;
    const radio = data?.rf;
    const capture = radio?.capture;
    const settings = capture?.settings || {};
    const spectrum = capture?.spectrum?.power_relative_db || [];
    const rows = capture?.temporal?.waterfall?.power_relative_db || [];
    $('radio-details').textContent = capture ? [
      'Relevé réel ' + capture.captured_utc,
      printable(settings.frequency_hz / 1e6, 'MHz', 3), printable(settings.sample_rate_sps / 1e6, 'Méch/s', 2),
      printable(settings.gain_db, 'dB de gain'), 'port ' + (settings.antenna_port || 'non déclaré'),
      'fenêtres échantillonnées ' + printable(Number.isFinite(radio.temporal_fraction) ? radio.temporal_fraction * 100 : null, '%'),
      'dernière lacune ' + printable(radio.gap_s, 's', 3),
      radio.profile_metrics?.fast_bursts_discarded > 0 && `${radio.profile_metrics.fast_bursts_discarded} lots rapides invalides écartés`,
      radio.profile_metrics?.fast_recoveries > 0 && `${radio.profile_metrics.fast_recoveries} reprises confirmées`,
    ].filter(Boolean).join(' · ') : radio?.error || 'Aucun spectre actuel disponible.';
    $('protocol-details').textContent = [
      data?.wifi.reason, data?.bluetooth.note, data?.bluetooth.authorization && 'Autorisation Bluetooth ' + data.bluetooth.authorization,
      radio?.analysis?.ble_decoder?.status === 'INCOMPATIBLE_SAMPLE_RATE' && 'Décodage BLE SDR indisponible à ce débit',
      radio?.frequency_transitions?.length ? radio.frequency_transitions.length + ' transitions spectrales non attribuées' : '',
      radio?.bluetooth_advertising?.crc_valid === true && 'Publicité BLE vérifiée par CRC · état de connexion inconnu',
      radio?.bluetooth_advertising?.status === 'NO_VALIDATED_ADVERTISING' && 'Aucune publicité BLE vérifiée dans la dernière fenêtre décodée',
      data?.model_metrics?.completed > 0 && `TorchSig MPS · ${data.model_metrics.completed} inférences pendant la recherche`,
      data?.coverage?.status !== 'CALIBRATED_CONDITIONAL' && 'Portée inconnue',
    ].filter(Boolean).join(' · ');
    $('submit-calibration').disabled = !data?.active || data.calibration?.status === 'PENDING' || pending;
    $('calibration-status').textContent = ({
      PENDING: 'Restez à la position mesurée pendant le prochain relevé Wi-Fi.',
      RECORDED: 'Relevé de référence enregistré.',
      EXPIRED: 'Aucun relevé admissible dans les 45 secondes.',
    })[data?.calibration?.status] || '';
    const spectrumCanvas = $('spectrum'), waterfall = $('waterfall');
    spectrumCanvas.hidden = spectrum.length < 2;
    waterfall.hidden = !rows.length;
    const chart = spectrumCanvas.getContext('2d'), heat = waterfall.getContext('2d');
    chart.clearRect(0, 0, spectrumCanvas.width, spectrumCanvas.height);
    heat.clearRect(0, 0, waterfall.width, waterfall.height);
    if (spectrum.length > 1) {
      const min = Math.min(...spectrum), scale = Math.max(1, Math.max(...spectrum) - min);
      chart.beginPath();
      chart.strokeStyle = '#9adecb';
      spectrum.forEach((value, i) => {
        const x = i * (spectrumCanvas.width - 1) / (spectrum.length - 1);
        const y = spectrumCanvas.height - 4 - (value - min) / scale * (spectrumCanvas.height - 8);
        if (i) chart.lineTo(x, y); else chart.moveTo(x, y);
      });
      chart.stroke();
    }
    rows.forEach((row, i) => row.forEach((value, j) => {
      const t = Math.max(0, Math.min(1, (value + 70) / 70));
      heat.fillStyle = `rgb(${Math.round(30 + t * 215)},${Math.round(44 + t * 115)},${Math.round(70 - t * 30)})`;
      const w = waterfall.width / row.length, h = waterfall.height / rows.length;
      heat.fillRect(j * w, i * h, Math.ceil(w), Math.ceil(h));
    }));
    $('mission-export').hidden = !missionId;
    if (missionId) $('mission-export').href = '/api/search-missions/report?format=html&id=' + encodeURIComponent(missionId);
  }

  function render() {
    const data = online ? snapshot : null;
    const active = Boolean(data?.active);
    const nextProposal = planningArea(data);
    const nextKey = JSON.stringify(nextProposal);
    if (nextKey !== proposalKey) {
      proposal = nextProposal;
      proposalKey = nextKey;
      renderPerimeter();
      if (proposal && !perimeter.length) fitted = false;
    }
    const now = missionTime();
    const receiver = data && helpers.currentReceiver(data.receiver, now / 1000);
    const guide = active ? liveGuidance(data.mission, now) : null;
    $('start').disabled = pending || !online || active;
    $('stop').disabled = pending || !online || !active;
    $('fit').disabled = !receiver && !perimeter.length && !proposal;
    $('planning-radius').disabled = active || pending;
    $('receiver').disabled = pending || !online || active;
    $('use-browser').disabled = !online || data?.positioning?.receiver_role === 'REMOTE_SENSOR';
    $('place-station').disabled = !online;
    $('ble-consent').disabled = !data?.lab_ble_available || pending;
    if (data) {
      $('receiver').value = data.rf.receiver;
      $('ble-consent').checked = data.lab_ble_allowed;
      missionId = data.mission.id || missionId;
      const disconnected = data.rf.status === 'DISCONNECTED';
      const sdr = data.rf.capture ? 'Réception réelle' : disconnected ? 'Déconnecté' : data.rf.error ? 'Erreur' :
        ['CONNECTED', 'MONITORING'].includes(data.rf.status) ? (active ? 'En attente' : 'Connecté') :
        data.rf.running ? 'Initialisation' : 'En attente';
      display('state-sdr', sdr, data.rf.capture ? 'ok' : disconnected || data.rf.error ? 'warn' : '', data.rf.error || data.rf.status);
      const antennaReady = data.antenna.status === 'OPERATOR_CONFIRMED';
      display('state-antenna', antennaReady ? data.antenna.port + ' · Confirmée' :
        data.antenna.id ? 'Profil choisi' : 'À renseigner', antennaReady ? 'ok' : '', data.antenna.id);
      display('state-wifi', data.wifi.status === 'OBSERVED' ? 'Lecture récente' :
        data.wifi.status === 'MEASUREMENT_NOT_RENEWED' ? 'Mesure non renouvelée' :
        data.wifi.status === 'STALE' ? 'Ancien' : data.wifi.status === 'WAITING' ? 'En attente' : 'À vérifier',
      data.wifi.status === 'OBSERVED' ? 'ok' : '', data.wifi.reason);
      const ble = data.lab_ble.status === 'OBSERVED' || data.rf.bluetooth_advertising?.crc_valid === true;
      display('state-bluetooth', ble ? 'Annonce observée' : data.bluetooth.authorization === 'DENIED' ? 'Permission refusée' :
        data.bluetooth.powered_on === false ? 'Désactivé' : data.lab_ble_allowed ? 'Essai autorisé' :
          data.rf.ble_decoder_metrics?.completed_decodes > 0 ? 'Écoute passive' :
          data.bluetooth.status === 'REQUIRES_NATIVE_SCAN_OPT_IN' ? 'Découverte arrêtée' : 'Sans preuve récente',
      ble ? 'ok' : '', data.bluetooth.note);
      display('state-position', receiver ? receiver.fixed_station ? 'Station déclarée' : 'Position récente' : 'Indisponible',
        receiver && !receiver.fixed_station ? 'ok' : '');
      const incompatible = data.rf.receiver === 'b200mini' && data.rf.capture?.settings?.sample_rate_sps === 1e6;
      display('state-ai', data.model ? 'Inférence récente' : incompatible ? 'Profil incompatible' : 'En attente',
        data.model ? 'ok' : '');
      drawEvidence(data, receiver, guide);
      if (!fitted) viewport();
    } else {
      for (const name of ['sdr', 'antenna', 'wifi', 'bluetooth', 'position', 'ai']) display('state-' + name, '—');
      overlays.clearLayers();
      layerKey = null;
    }
    const zones = data?.mission.sources?.filter(s => helpers.validZone(s.zone)).length || 0;
    const initial = data?.mission.sources?.filter(s => liveInitialZone(s.initial_zone, now)).length || 0;
    const rfCount = data?.windows.length || 0;
    const summary = zones ? zones + ' zone(s) à vérifier' :
      initial ? 'Incertitude initiale conditionnelle · direction indéterminée' :
      active ? rfCount ? 'Relevés RF en cours · localisation indéterminée' : 'Recherche en cours · en attente de mesures' :
      online ? 'Recherche arrêtée' : 'Serveur indisponible';
    const mapMessage = drawing ? 'Placez au moins trois sommets sur la carte.' :
      placing ? 'Cliquez sur la position connue de la station fixe.' : message || summary;
    const planningNote = active && !perimeter.length && !drawing && !placing
      ? proposal ? ' · Périmètre proposé, planification uniquement' : ' · Périmètre en attente d’une position' : '';
    $('mission-status').textContent = mapMessage + planningNote + (tileFailed ? ' · Fond OSM indisponible' : '');
    $('guidance-status').hidden = $('guidance').getAttribute('aria-pressed') !== 'true';
    $('guidance-status').textContent = guide?.reason || (active ? 'Mesures comparables insuffisantes pour le guidage.' : 'Démarrez la recherche pour le guidage.');
    diagnostics(data);
  }

  async function poll(force = false) {
    if (navigator.onLine === false) return;
    if ((polling || document.hidden) && !force) return;
    pollController?.abort();
    const controller = new AbortController();
    pollController = controller;
    const timeout = setTimeout(() => controller.abort(), 5000);
    polling = true;
    const version = ++requestVersion;
    const started = performance.now();
    try {
      const response = await fetch('/api/operation', {cache: 'no-store', signal: controller.signal});
      if (!response.ok) throw Error('HTTP ' + response.status);
      const clock = snapshotClock(response.headers.get('Date'), started, performance.now());
      const next = await response.json();
      if (next.error) throw Error(next.error);
      if (version === requestVersion) {
        snapshot = next;
        serverClock = clock;
        online = true;
      }
    } catch (_) {
      if (version === requestVersion) online = false;
    } finally {
      clearTimeout(timeout);
      if (version === requestVersion) {
        polling = false;
        pollController = null;
        render();
      }
    }
  }

  async function action(work) {
    if (pending) return;
    pending = true;
    message = '';
    render();
    try {
      await work();
    } catch (error) {
      message = error.message;
      $('settings-status').textContent = message;
    } finally {
      pending = false;
      await poll(true);
    }
  }

  function stopPosition() {
    if (watch !== null) navigator.geolocation.clearWatch(watch);
    watch = null;
  }
  async function startPosition() {
    if (snapshot?.positioning?.receiver_role !== 'LOCAL_SENSOR' || !navigator.geolocation || watch !== null) return;
    await api('search/positioning', {source_mode: 'BROWSER_STATION', receiver_role: 'LOCAL_SENSOR'});
    watch = navigator.geolocation.watchPosition(async fix => {
      if (sending || Date.now() - stamp < 3000 || Date.now() - fix.timestamp > 10000) return;
      sending = true;
      const {latitude, longitude, accuracy, altitude, heading, speed} = fix.coords;
      try {
        await api('search/receiver', {
          mode: 'REAL', provenance: 'BROWSER_STATION_GEOLOCATION', latitude_deg: latitude,
          longitude_deg: longitude, accuracy_m: accuracy, timestamp_s: fix.timestamp / 1000, freshness_limit_s: 10,
          ...(Number.isFinite(altitude) ? {altitude_m: altitude} : {}),
          ...(Number.isFinite(heading) ? {heading_deg: heading} : {}),
          ...(Number.isFinite(speed) ? {speed_mps: speed} : {}),
        });
        stamp = Date.now();
        await poll(true);
      } catch (error) {
        message = error.message;
        render();
      } finally {sending = false;}
    }, () => {
      stopPosition();
      message = 'Position du Mac indisponible. La carte reste utilisable.';
      render();
    }, {enableHighAccuracy: true, maximumAge: 0, timeout: 15000});
  }

  function persistPerimeter() {
    try { localStorage.setItem('doram-operation-perimeter', JSON.stringify(perimeter)); } catch (_) {}
    renderPerimeter();
    render();
  }

  $('start').onclick = () => action(async () => {
    await api('operation/start', {planning_radius_m: $('planning-radius').valueAsNumber});
    if (snapshot?.positioning?.source_mode === 'BROWSER_STATION') await startPosition();
  });
  $('stop').onclick = () => action(async () => {await api('operation/stop', {}); stopPosition();});
  $('guidance').onclick = event => {
    const el = event.currentTarget;
    el.setAttribute('aria-pressed', String(el.getAttribute('aria-pressed') !== 'true'));
    render();
  };
  $('fit').onclick = viewport;
  $('draw').onclick = () => {drawing = []; placing = false; renderPerimeter(); render();};
  $('cancel-draw').onclick = () => {drawing = null; placing = false; renderPerimeter(); render();};
  $('commit-perimeter').onclick = () => {
    if (!validPerimeter(drawing)) return;
    perimeter = drawing;
    drawing = null;
    persistPerimeter();
  };
  $('clear-perimeter').onclick = () => {perimeter = []; persistPerimeter();};
  $('planning-radius').onchange = event => {
    const input = event.target;
    if (!validPlanningRadius(input.valueAsNumber)) {
      input.reportValidity();
      input.value = input.defaultValue;
    }
    try { localStorage.setItem('doram-planning-radius-m', input.value); } catch (_) {}
  };
  map.on('click', event => {
    const point = [event.latlng.lat, event.latlng.lng];
    if (!validPoint(point)) return;
    if (drawing && drawing.length < 64) {
      drawing.push(point);
      renderPerimeter();
    } else if (placing) {
      placing = false;
      stopPosition();
      renderPerimeter();
      action(() => api('search/receiver', {
        mode: 'REAL', provenance: 'OPERATOR_DECLARED', fixed_station: true, accuracy_m: 100,
        latitude_deg: point[0], longitude_deg: point[1], timestamp_s: Date.now() / 1000,
      }));
    }
  });
  tiles.on('tileerror', () => {tileFailed = true; render();});
  tiles.on('tileload', () => {if (tileFailed) {tileFailed = false; render();}});
  $('settings').onclick = async () => {
    $('settings-status').textContent = '';
    $('settings-dialog').showModal();
    try {
      const data = await api('lab/antenna-profiles');
      $('antenna').replaceChildren(new Option('Choisir un profil', ''), ...data.profiles.map(
        p => new Option(p.name || p.id, p.id)));
      $('antenna').value = data.selection?.antenna_id || '';
    } catch (error) {$('settings-status').textContent = error.message;}
  };
  $('receiver').onchange = event => action(() => api('sdr/receiver', {receiver: event.target.value}));
  $('save-antenna').onclick = () => action(async () => {
    await api('lab/antenna-profile', {antenna_id: $('antenna').value,
      rx_port: snapshot.rf.receiver === 'pluto' ? 'RX' : snapshot.antenna.port || 'RX2'});
    $('settings-status').textContent = 'Profil sélectionné.';
  });
  $('confirm-antenna').onclick = () => action(async () => {
    const bearing = $('bearing').value;
    await api('lab/antenna-setup', {antenna_id: $('antenna').value, physically_connected: true,
      ...(bearing ? {bearing_deg: Number(bearing)} : {})});
    $('settings-status').textContent = 'Branchement déclaré pour le port RX actuel.';
  });
  $('use-browser').onclick = () => action(async () => {await startPosition(); $('settings-dialog').close();});
  $('place-station').onclick = () => {placing = true; drawing = null; $('settings-dialog').close(); renderPerimeter(); render();};
  $('ble-consent').onchange = event => action(() => api('operation/ble', {consent: event.target.checked}));
  $('wifi-permission').onclick = () => action(async () => {
    const result = await api('guided-search/wifi-permission', {action: 'request'});
    $('settings-status').textContent = result.reason || result.status;
  });
  $('technical').ontoggle = () => diagnostics(online ? snapshot : null);
  $('calibration').onsubmit = event => {
    event.preventDefault();
    action(() => api('operation/calibration', {known_distance_m: $('calibration-distance').valueAsNumber}));
  };
  root.addEventListener('pagehide', stopPosition);
  renderPerimeter();
  bindPolling(root, () => poll(), () => {
    ++requestVersion;
    pollController?.abort();
    pollController = null;
    polling = false;
    online = false;
    render();
  });
})(typeof window !== 'undefined' ? window : globalThis);

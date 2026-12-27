/* DORaM Rescue OS — Minimal CSP-safe UI controller for Zone Guidance, Map Fullscreen, and 8 Spies quick-access. */
(function () {
  'use strict';

  const ACTION_LABELS = {
    ADVANCE: 'AVANCER',
    RETREAT: 'RECULER',
    CHANGE_AXIS: 'CHANGER D’AXE',
    EXPLORE_OTHER_SECTOR: 'EXPLORER UN AUTRE SECTEUR',
    REPEAT: 'RÉPÉTER LA MESURE',
    WAIT: 'ATTENDRE',
    ABSTAIN: 'DONNÉES INSUFFISANTES',
    INSUFFICIENT_SPATIAL_DATA: 'DONNÉES INSUFFISANTES',
  };

  // Map fullscreen toggle
  const fsBtn = document.getElementById('map-fullscreen-toggle');
  if (fsBtn) {
    fsBtn.addEventListener('click', () => {
      const active = document.body.classList.toggle('map-fullscreen');
      fsBtn.textContent = active ? 'Quitter le plein écran' : 'Plein écran carte';
      fsBtn.setAttribute('aria-pressed', active ? 'true' : 'false');
      window.dispatchEvent(new Event('resize'));
    });
  }

  // 8 François Spies quick-access buttons -> open the diagnostic drawer & focus the relevant card
  const drawer = document.getElementById('diagnostic-drawer');
  document.querySelectorAll('[data-spies-target]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const id = btn.getAttribute('data-spies-target');
      if (drawer) drawer.open = true;
      const target = id ? document.getElementById(id) : null;
      if (target) {
        for (let section = target; section; section = section.parentElement) {
          if (section.tagName === 'DETAILS') section.open = true;
        }
        target.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    });
  });

  // Live zone-based warm/cold recommendation (powered by /api/zones -> potential_zones.py)
  const zoneAction = document.getElementById('zone-guidance-action');
  const zoneReason = document.getElementById('zone-guidance-reason');
  const zoneMeta = document.getElementById('zone-guidance-meta');

  async function refreshZones() {
    if (!zoneAction || !zoneReason) return;
    try {
      const res = await fetch('/api/zones', { cache: 'no-store' });
      if (!res.ok) return;
      const data = await res.json();
      if (data.status === 'ZONES_READY' && Array.isArray(data.zones) && data.zones.length > 0) {
        const top = data.zones[0];
        zoneAction.textContent = ACTION_LABELS[top.next_recommended_measurement] || top.next_recommended_measurement;
        zoneReason.textContent = `Zone prioritaire (${top.state}) · ${top.observation_count} observation(s) · activité radio ≠ présence humaine.`;
        if (zoneMeta) zoneMeta.textContent = `${data.zone_count} zone(s) justifiée(s)`;
      } else {
        zoneAction.textContent = 'DONNÉES INSUFFISANTES';
        zoneReason.textContent = data.note || 'Aucune zone géographique justifiée sans positions locales connues.';
        if (zoneMeta) zoneMeta.textContent = `${data.non_spatial_observation_count || 0} obs. non géoréférencée(s)`;
      }
    } catch (_) {
      zoneAction.textContent = 'INDISPONIBLE';
      zoneReason.textContent = 'Service de fusion temporairement inaccessible.';
    }
  }

  refreshZones();
  setInterval(refreshZones, 8000);

  // Compact 3-state Observation Mode selector (PASSIF default; explicit confirmation for active modes)
  const modeButtons = Array.from(document.querySelectorAll('.obs-mode-btn'));
  function paintMode(mode) {
    modeButtons.forEach((b) => {
      const on = b.getAttribute('data-obs-mode') === mode;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
  }
  async function loadMode() {
    try {
      const res = await fetch('/api/observation/state', { cache: 'no-store' });
      if (!res.ok) return;
      const data = await res.json();
      if (data.mode) paintMode(data.mode);
    } catch (_) {}
  }
  modeButtons.forEach((btn) => {
    btn.addEventListener('click', async () => {
      const target = btn.getAttribute('data-obs-mode');
      let auth = false;
      if (target !== 'PASSIF') {
        auth = window.confirm(`Activer ${target} uniquement pour des équipements autorisés ? (L’émission SDR reste désactivée.)`);
        if (!auth) return;
      }
      try {
        const res = await fetch('/api/observation/mode', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ mode: target, authorized_by_operator: auth }),
        });
        if (!res.ok) return;
        const data = await res.json();
        if (data.mode) paintMode(data.mode);
      } catch (_) {}
    });
  });
  loadMode();
})();

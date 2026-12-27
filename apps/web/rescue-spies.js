/* François Spies 8-requirement Scientific Validation Center (Lab view). CSP-safe: no inline styles. */
(function () {
  'use strict';
  const container = document.getElementById('spies-validation-body');
  const btn = document.getElementById('spies-validation-refresh');
  if (!container) return;

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    if (attrs) Object.entries(attrs).forEach(([k, v]) => node.setAttribute(k, v));
    if (text != null) node.textContent = text;
    return node;
  }

  function render(data) {
    container.textContent = '';
    const ind = data.indicators || {};
    const summary = el('div', { class: 'metrics' });
    [
      ['Maturité DORaM (v1.0)', `${ind.global_maturity_pct ?? '—'} % (Δ ${ind.maturity_delta_pct >= 0 ? '+' : ''}${ind.maturity_delta_pct ?? 0})`],
      ['Préparation logicielle Spies', ind.spies_software_readiness || '—'],
      ['Validation sur références', ind.spies_reference_validation || '—'],
      ['Validation physique locale', ind.spies_physical_local_validation || '—'],
    ].forEach(([label, val]) => {
      const box = el('div');
      box.appendChild(el('strong', null, val));
      box.appendChild(el('small', null, label));
      summary.appendChild(box);
    });
    container.appendChild(summary);

    const wrap = el('div', { class: 'table-scroll' });
    const table = el('table', { class: 'data-table' });
    const thead = el('thead');
    const hrow = el('tr');
    ['#', 'Exigence François Spies', 'Logiciel', 'Références / Tests', 'Physique local', 'Limites'].forEach((h) => {
      hrow.appendChild(el('th', null, h));
    });
    thead.appendChild(hrow);
    table.appendChild(thead);

    const tbody = el('tbody');
    (data.requirements || []).forEach((req) => {
      const tr = el('tr');
      tr.appendChild(el('td', null, String(req.id)));
      tr.appendChild(el('td', null, req.title));
      tr.appendChild(el('td', null, req.software_ready ? 'PRÊT' : 'EN COURS'));
      tr.appendChild(el('td', null, `${req.reference_validated ? 'VALIDÉ' : 'NON'} (${req.reference_basis || '—'})`));
      tr.appendChild(el('td', null, req.physical_status || 'UNKNOWN'));
      tr.appendChild(el('td', null, (req.limits || []).join(' ')));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    container.appendChild(wrap);

    if (data.evidence_dir) {
      container.appendChild(el('p', { class: 'caption' }, `Dossier de preuves actif : ${data.evidence_dir}`));
    }
  }

  async function load() {
    container.textContent = 'Chargement de la matrice François Spies…';
    try {
      const res = await fetch('/api/lab/spies-validation', { cache: 'no-store' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      render(await res.json());
    } catch (err) {
      container.textContent = `Indisponible : ${err.message}`;
    }
  }

  if (btn) btn.addEventListener('click', load);
  load();
})();

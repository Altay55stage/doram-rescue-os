/* BLE packet evidence decoded from USRP RX2 recordings, not native Bluetooth. */
(function (global) {
  'use strict';
  const $ = id => document.getElementById(id);
  const finite = n => typeof n === 'number' && Number.isFinite(n);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const number = (value, digits=0) => finite(value) ? value.toLocaleString('fr-FR',{maximumFractionDigits:digits}) : '—';
  const list = value => Array.isArray(value) ? value : [];
  let current = null;

  function render() {
    return `<section class="usrpb-panel" aria-labelledby="usrpb-title"><div class="usrpb-head"><div><h2 id="usrpb-title">Bluetooth reçu par l’antenne USRP</h2><p>Décoder des annonces dans les enregistrements de la B200mini, sur le port RX2. Le Bluetooth du Mac n’intervient pas dans ce résultat.</p></div><span class="chip">USRP · RX2</span></div><div class="usrpb-actions"><button id="usrpb-scan" class="button" type="button" disabled>Relever les annonces avec l’USRP</button><span id="usrpb-status" class="usrpb-status" role="status">Vérification du décodeur…</span></div><p class="usrpb-method">Trois captures successives de 2 secondes à 4 MS/s couvrent les canaux publicitaires Bluetooth. L’écoute habituelle cède temporairement le récepteur puis reprend. Les captures sont conservées pour le rejeu.</p><div id="usrpb-result" class="usrpb-result"><p>Aucune analyse USRP disponible dans cette session.</p></div><small>Un paquet validé indique une émission Bluetooth reçue. Il ne prouve ni un modèle de téléphone, ni une distance, ni une présence humaine. Quitter cette page ne coupe pas une acquisition déjà lancée.</small></section>`;
  }

  function renderResult(result) {
    if (!result || typeof result !== 'object') return '<p>Aucune analyse USRP disponible dans cette session.</p>';
    const sources = list(result.sources);
    const captures = list(result.captures);
    const real = result.mode === 'REAL';
    let html = `<p class="usrpb-provenance"><strong>${real?'Mesures réelles':'Analyse '+esc(result.mode||'UNKNOWN')}</strong> · ${esc(result.source||'Source non renseignée')} · ${esc(result.created_utc||'Date non renseignée')}</p>`;
    if (!real) html += '<p class="usrpb-warning">Ce résultat ne valide pas une réception matérielle réelle.</p>';
    html += `<dl class="usrpb-metrics"><div><dt>Paquets BLE à CRC valide</dt><dd>${number(result.decoded_crc_packets)}</dd></div><div><dt>Annonces avec source exploitable</dt><dd>${number(result.advertising_packets)}</dd></div><div><dt>Groupes d’adresses temporaires</dt><dd>${number(sources.length)}</dd></div></dl>`;
    html += '<p>Ces groupes ne sont pas un nombre de téléphones : une adresse peut changer, et plusieurs annonces peuvent appartenir au même appareil. Les groupes ne sont comparables que dans les limites de la session.</p>';
    if (result.decoded_crc_packets === 0) html += '<p class="usrpb-warning">Aucun paquet BLE validé dans ces captures. Cela ne démontre pas une absence d’appareil ou d’émission.</p>';
    if (sources.length) {
      const ordered = sources.slice().sort((a,b) => (finite(b?.relative_power_db_median)?b.relative_power_db_median:-Infinity)-(finite(a?.relative_power_db_median)?a.relative_power_db_median:-Infinity));
      html += '<div class="usrpb-table"><table><thead><tr><th>Groupe temporaire</th><th>Paquets</th><th>Fréquences</th><th>Niveau relatif</th></tr></thead><tbody>';
      html += ordered.slice(0,50).map(source => `<tr><td><code>${esc(source?.id||'Inconnu')}</code></td><td>${number(source?.packet_count)}</td><td>${list(source?.frequencies_hz).filter(finite).map(hz=>number(hz/1e6,1)+' MHz').join(' · ')||'—'}</td><td>${number(source?.relative_power_db_median,1)} dB relatifs</td></tr>`).join('');
      html += '</tbody></table></div><p>Jusqu’à 50 groupes, classés par niveau relatif : médiane des niveaux médians de chaque capture. Ce niveau du décodeur n’est pas une puissance calibrée en dBm ni une distance ; un signal plus fort ne suffit pas à conclure qu’un appareil est plus proche.</p>';
    }
    if (captures.length) {
      html += '<details class="usrpb-captures"><summary>Captures et qualité de réception</summary><div class="usrpb-table"><table><thead><tr><th>Capture</th><th>Centre / débit</th><th>Port</th><th>Débordements</th><th>Timeouts</th><th>Échantillons manquants estimés</th></tr></thead><tbody>';
      html += captures.map(c => `<tr><td><code>${esc(c?.run_id||'Non renseignée')}</code></td><td>${number(c?.frequency_hz/1e6,1)} MHz / ${number(c?.sample_rate_sps/1e6,1)} MS/s</td><td>${esc(c?.antenna_port||'Inconnu')}</td><td>${number(c?.quality?.overflow_events)}</td><td>${number(c?.quality?.timeouts)}</td><td>${number(c?.quality?.estimated_missing_samples)}</td></tr>`).join('');
      html += '</tbody></table></div><p>Les trous et pertes d’échantillons peuvent faire manquer des paquets. Les horodatages dans un fichier troué ne fournissent pas une trajectoire de réception continue.</p></details>';
      const losses = captures.some(c => [c?.quality?.overflow_events,c?.quality?.timeouts,c?.quality?.estimated_missing_samples].some(v=>finite(v)&&v>0));
      if (losses) html += '<p class="usrpb-warning"><strong>Pertes de réception signalées.</strong> Les paquets validés restent des observations ; la réception n’est pas complète.</p>';
    }
    if (list(result.limits).length) html += '<details class="usrpb-limits"><summary>Hypothèses et limites du décodeur</summary><ul>'+list(result.limits).slice(0,20).map(value=>'<li>'+esc(value)+'</li>').join('')+'</ul></details>';
    return html;
  }

  function text(id, value) { const el=$(id); if(el) el.textContent=value; }
  function live(state) { return current===state && !state.abort.signal.aborted; }
  function updateButton(state) {
    const button=$('usrpb-scan');
    if(button){button.disabled=!state.available||state.busy;button.textContent=state.busy?'Acquisition / décodage en cours…':'Relever les annonces avec l’USRP';}
  }
  async function api(state, path, body) {
    const response=await fetch('/api'+path,{signal:state.abort.signal,...(body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});
    const result=await response.json();
    if(!response.ok) throw Error(result.error||'Erreur du serveur ('+response.status+')');
    return result;
  }
  function showResult(state, result) {
    if(!live(state)||!result) return;
    const element=$('usrpb-result');
    if(element) element.innerHTML=renderResult(result);
  }
  function stopPolling(state) { clearTimeout(state.pollTimer);state.pollTimer=null; }
  async function poll(state) {
    if(!live(state)||!state.jobId) return;
    if(Date.now()>state.deadline){state.timedOut=true;updateButton(state);text('usrpb-status','Le suivi a dépassé 2 minutes. L’opération peut continuer côté serveur ; son état sera revérifié sans relancer de capture.');return;}
    try {
      const job=await api(state,'/jobs/'+encodeURIComponent(state.jobId));
      if(!live(state)) return;
      if(job.status==='completed') {
        state.busy=false;state.jobId=null;state.timedOut=false;showResult(state,job.result);updateButton(state);text('usrpb-status','Analyse terminée · captures USRP conservées.');return;
      }
      if(job.status==='failed'||job.status==='stopped') {
        state.busy=false;state.jobId=null;state.timedOut=false;updateButton(state);text('usrpb-status',job.status==='stopped'?'Acquisition interrompue. Les résultats partiels ne sont pas présentés comme complets.':'Échec : '+(job.error||'opération non terminée'));return;
      }
      text('usrpb-status','USRP occupée par la capture et le décodage · l’écoute normale reprendra ensuite.');
      state.pollTimer=setTimeout(()=>poll(state),1000);
    } catch(error) {
      if(!live(state)) return;
      state.timedOut=true;updateButton(state);text('usrpb-status','Suivi indisponible : '+error.message+'. L’acquisition peut continuer côté serveur.');
    }
  }
  async function refresh(state) {
    if(!live(state)||state.refreshing) return;
    state.refreshing=true;
    try {
      const status=await api(state,'/ble/status');
      if(!live(state)) return;
      state.available=status.available===true;
      if(status.last_analysis&&!state.busy) showResult(state,status.last_analysis);
      const active=status.active_job;
      if(active&&typeof active==='object'&&typeof active.id==='string'&&['queued','running'].includes(active.status)) {
        if(state.jobId!==active.id) {
          stopPolling(state);state.jobId=active.id;state.busy=true;state.timedOut=false;state.deadline=Date.now()+120000;poll(state);
        }
      } else {
        if(Object.prototype.hasOwnProperty.call(status,'active_job')&&state.jobId) {
          stopPolling(state);state.jobId=null;state.busy=false;state.timedOut=false;
          if(status.last_analysis)showResult(state,status.last_analysis);
        }
        if(!state.busy)text('usrpb-status',state.available?'Décodeur prêt · antenne USRP RX2.':'Décodeur indisponible · aucune capture ne sera lancée.');
      }
      updateButton(state);
    } catch(error) {
      if(live(state)){state.available=false;updateButton(state);text('usrpb-status','Vérification indisponible : '+error.message);}
    } finally { state.refreshing=false; }
  }
  async function scan(state) {
    if(!live(state)||state.busy||!state.available) return;
    state.busy=true;state.timedOut=false;updateButton(state);text('usrpb-status','Démarrage de trois captures réelles sur RX2…');
    try {
      const result=await api(state,'/ble/scan',{});
      if(!live(state)) return;
      if(typeof result.job_id!=='string'||!result.job_id) throw Error('Identifiant de tâche manquant');
      state.jobId=result.job_id;state.deadline=Date.now()+120000;poll(state);
    } catch(error) {
      if(live(state)){state.busy=false;updateButton(state);text('usrpb-status','Démarrage non confirmé : '+error.message+'. Aucune relance automatique.');}
    }
  }
  function mount() {
    unmount();
    if(!$('usrpb-scan')) return;
    const state={abort:new AbortController(),available:false,busy:false,refreshing:false,jobId:null,pollTimer:null,timedOut:false};
    current=state;
    $('usrpb-scan').addEventListener('click',()=>scan(state),{signal:state.abort.signal});
    refresh(state);state.refreshTimer=setInterval(()=>refresh(state),10000);
  }
  function unmount() {
    if(!current) return;
    const state=current;current=null;state.abort.abort();stopPolling(state);clearInterval(state.refreshTimer);
  }
  global.DoramBLE={render,mount,unmount,renderResult};
})(window);

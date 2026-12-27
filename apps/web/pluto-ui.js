'use strict';
(() => {
  const finite = value => typeof value === 'number' && Number.isFinite(value);
  const list = value => Array.isArray(value) ? value : [];
  const esc = value => String(value ?? '—').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const number = (value, digits=1) => finite(value) ? value.toLocaleString('fr-FR', {maximumFractionDigits:digits}) : '—';
  const date = value => value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString('fr-FR') : 'Non renseignée';
  const labels = {STARTING:'Démarrage', CAPTURING:'Capture en cours', WAITING:'En attente du prochain relevé', ERROR:'Réception indisponible', STOPPED:'Réception arrêtée'};
  let current = null;

  function render() {
    return `<section class="pluto-intro"><div><span class="pluto-kicker">PLUTOSDR · ANTENNE SUR RX</span><h2>Voir ce que reçoit l’antenne</h2><p>La station réalise de courtes captures réelles, puis analyse leur spectre. La fréquence, le débit et les filtres sont conservés ; le gain est fixé à 20 dB en mode manuel.</p></div><div class="pluto-controls"><button class="button" id="pluto-start" type="button" disabled>Démarrer la réception</button><button class="button secondary" id="pluto-stop" type="button" disabled>Mettre en pause</button></div></section><div id="pluto-status" class="pluto-status" role="status">Connexion au récepteur…</div><div id="pluto-result"><p class="pluto-empty">En attente de l’état du capteur. Aucun résultat n’est simulé.</p></div>${window.DoramPlutoGuidance?.render() || ''}<section class="pluto-method panel"><div class="panel-head"><h2>Trois modules, trois rôles</h2></div><div class="pluto-modules"><div><h3>SDR + antenne</h3><p>Observer l’énergie, la fréquence et une largeur spectrale sous conditions de qualité.</p></div><div><h3>Interface Wi-Fi</h3><p>Apporter des observations Wi-Fi selon les fonctions réellement disponibles du pilote.</p></div><div><h3>Interface Bluetooth</h3><p>Observer les annonces et les événements accessibles au contrôleur Bluetooth.</p></div></div><p class="pluto-method-note">Une émission reçue ne permet pas, à elle seule, de compter des téléphones, de situer une personne ou de mesurer une distance.</p><details class="pluto-references"><summary>Références du projet</summary><p><a href="https://github.com/ami-yabre/sdr-project" target="_blank" rel="noopener noreferrer">Travaux d’Aminata Yabre</a> : chaîne SDR, spectre et caractérisation à comparer avec nos mesures.</p><p><a href="https://github.com/NVIDIA/aerial-isac-sdk" target="_blank" rel="noopener noreferrer">NVIDIA Aerial ISAC</a> : composant CA-CFAR intégré pour comparer une énergie spectrale à un seuil local. Ce composant ne constitue pas un modèle 5G de reconnaissance de téléphone. Les <a href="https://huggingface.co/datasets/nvidia/aerial-isac-srs-iq" target="_blank" rel="noopener noreferrer">données SRS 5G</a> sont analysées séparément : <a href="/nvidia-reference.html">voir l’expérience publiée et son benchmark</a>. Seuls les annotations et les métadonnées sont téléchargés ; les captures Pluto restent indépendantes.</p></details></section>`;
  }

  function metric(label, value, note='') {
    return `<div><dt>${esc(label)}</dt><dd>${esc(value)}</dd>${note?`<small>${esc(note)}</small>`:''}</div>`;
  }

  function renderResult(state) {
    state = state || {};
    const real = state.mode === 'REAL';
    const latest = real && state.latest && typeof state.latest === 'object' ? state.latest : null;
    const settings = latest?.settings || {};
    const clipped = latest?.quality?.clipping_detected === true;
    let html = '';
    if (state.last_error) html += `<p class="pluto-alert" role="alert"><strong>Erreur de réception.</strong> ${esc(state.last_error)} Les éventuelles mesures ci-dessous sont celles de la dernière capture réussie.</p>`;
    if (state.stale === true && latest) html += `<p class="pluto-warning"><strong>Mesure ancienne.</strong> Le spectre affiché ne décrit pas l’instant présent. Dernière capture : ${esc(date(latest.captured_utc || state.last_success_utc))}.</p>`;
    if (!real) html += '<p class="pluto-warning">Aucune mesure matérielle réelle validée par cet état.</p>';
    if (!latest) return html + '<div class="pluto-empty"><h2>Aucune capture réelle disponible</h2><p>Un capteur indisponible ou un relevé vide ne démontre pas une absence d’émission.</p></div>';
    html += `<dl class="pluto-metrics">${metric('Fréquence centrale', finite(settings.frequency_hz)?number(settings.frequency_hz/1e6,3)+' MHz':'—')}${metric('Échantillons reçus',number(latest.sample_count,0),finite(latest.nominal_duration_s)?number(latest.nominal_duration_s*1000,2)+' ms nominaux':'Durée inconnue')}${metric('Âge de la mesure',finite(state.age_s)?number(Math.max(0,state.age_s),0)+' s':'—',date(latest.captured_utc))}${metric('Gain avant capture',finite(settings.gain_db)?number(settings.gain_db,1)+' dB':'—',settings.gain_mode==='manual'?'Mode manuel':`Mode ${settings.gain_mode || 'inconnu'} · peut varier`)}</dl>`;
    if (clipped) html += `<p class="pluto-warning"><strong>Saturation à corriger.</strong> ${number((latest.quality?.near_scale_limit_fraction ?? NaN)*100,2)} % des échantillons sont proches de la limite d’échelle. Les largeurs et niveaux ne sont pas validés pour caractériser les émetteurs.</p>`;
    html += `<section class="panel pluto-spectrum"><div class="panel-head"><h2>Énergie radio reçue</h2><span class="chip">MESURE RÉELLE</span></div><div class="pluto-chart"><canvas id="pluto-spectrum" role="img" aria-label="Spectre de puissance relative en fonction de la fréquence, dernière capture réelle"></canvas></div><p class="pluto-chart-note">Débit annoncé : ${number(settings.sample_rate_sps/1e6,2)} MS/s · bande RF annoncée : ${number(settings.rf_bandwidth_hz/1e6,2)} MHz. Puissance relative, sans étalonnage en dBm.</p><p class="pluto-chart-note">Captures intermittentes : les périodes entre deux relevés ne sont pas observées. La continuité du transfert USB reste à vérifier.</p></section>`;
    const candidates = list(latest.candidates).slice(0,20);
    html += `<section class="panel pluto-candidates"><div class="panel-head"><h2>Zones du spectre à examiner</h2><span class="small-label">Protocole non identifié</span></div><div class="table-wrap"><table><thead><tr><th>Centre</th><th>Largeur</th><th>Écart au plancher estimé</th><th>CFAR local</th><th>Validité de largeur</th></tr></thead><tbody>${candidates.map(candidate => {
      const valid = candidate.bandwidth_valid === true && !clipped && candidate.touches_edge !== true;
      return `<tr><td>${finite(candidate.center_hz)?number(candidate.center_hz/1e6,3)+' MHz':'—'}</td><td>${valid && finite(candidate.width_hz)?number(candidate.width_hz/1e6,3)+' MHz':'Non validée'}</td><td>${finite(candidate.above_floor_db)?number(candidate.above_floor_db,1)+' dB relatifs':'—'}</td><td>${candidate.cfar_supported===true?'Confirmé au seuil local':candidate.cfar_supported===false?'Non confirmé':'Fenêtre CFAR incomplète'}</td><td>${valid?'Exploitable sous les hypothèses du calcul':clipped?'Capture saturée':candidate.touches_edge?'Signal au bord de la fenêtre':'Conditions non réunies'}</td></tr>`;
    }).join('') || '<tr><td colspan="5">Aucune zone spectrale retenue dans cette capture. Cela ne démontre pas une absence d’appareil.</td></tr>'}</tbody></table></div><p class="pluto-chart-note">La confirmation CFAR porte sur une énergie spectrale, sans identifier son protocole. Ces zones ne sont pas un nombre d’appareils. Distance et présence humaine : inconnues.</p></section>`;
    const detector = latest.detector;
    if (detector && typeof detector === 'object') {
      const applied = ['APPLIED','ADAPTED_WINDOW_TO_SPAN'].includes(detector.status);
      html += `<details class="pluto-notes"><summary>Détection CFAR NVIDIA · méthode et paramètres</summary><p>${applied?'Le composant CA-CFAR est appliqué au spectre de cette capture.':'Application du détecteur non confirmée pour cette capture.'} Une énergie est comparée à un seuil calculé avec les cellules voisines. Un résultat positif ne prouve pas une présence humaine.</p><ul><li>Détecteur : ${esc(detector.name || 'CA-CFAR NVIDIA Aerial ISAC')}.</li><li>Pfa nominale : ${finite(detector.nominal_pfa)?esc(detector.nominal_pfa.toExponential(2)):'Non renseignée'}. Cette consigne théorique n’est ni un taux de faux positifs mesuré, ni une probabilité de présence humaine. ${detector.pfa_validated===false?'Pfa non validée expérimentalement.':'Validation expérimentale non documentée dans cet affichage.'}</li><li>${number(detector.cfar_bins,0)} cellules dépassent le seuil parmi ${number(detector.eligible_bins,0)} cellules admissibles. Ce total n’est pas un nombre d’émetteurs.</li><li>Cellules de garde : ${number(detector.guard_cells,0)} ; cellules de référence : ${number(detector.training_cells,0)} ; demi-largeur de garde : ${finite(detector.guard_half_width_hz)?number(detector.guard_half_width_hz/1e6,3)+' MHz':'Non renseignée'}.</li>${detector.status==='ADAPTED_WINDOW_TO_SPAN'?'<li>La fenêtre CFAR a été adaptée à la bande observée. Le comportement doit être validé sur des émetteurs de référence.</li>':''}</ul></details>`;
    }
    const temporal=latest.temporal;
    if (temporal?.waterfall) {
      const events=list(temporal.events);
      html += `<section class="panel pluto-temporal"><h2>Les émissions dans le temps</h2><p>Chaque ligne représente une période du tampon reçu. Les émissions brèves sont conservées dans cette vue ; elles pouvaient être masquées par la moyenne du spectre.</p><div class="pluto-chart"><canvas id="pluto-waterfall" role="img" aria-label="Spectrogramme réel : fréquence horizontale et temps nominal vertical"></canvas></div><p class="pluto-chart-note">Pas FFT : ${number(temporal.frequency_resolution_hz/1000,1)} kHz · ${number(temporal.frame_duration_s*1e6,1)} µs par trame. Temps nominal après retrait du début de capture ; continuité USB non vérifiée. Le transfert entre deux captures reste non observé.</p><div class="table-wrap"><table><thead><tr><th>Énergie autour de</th><th>Début nominal</th><th>Durée dans le tampon</th><th>Largeur descriptive</th></tr></thead><tbody>${events.slice(0,8).map(e=>`<tr><td>${number(e.center_hz/1e6,3)} MHz</td><td>${number(e.start_s*1000,3)} ms</td><td>${number(e.nominal_duration_s*1000,3)} ms${e.duration_truncated?' · bord de capture':''}</td><td>${e.width_valid===true?number(e.width_hz/1e6,3)+' MHz':'Non validée'}</td></tr>`).join('') || '<tr><td colspan="4">Aucune région retenue dans ce tampon ; les émissions hors capture restent inconnues.</td></tr>'}</tbody></table></div><p class="pluto-chart-note">Régions d’énergie, sans attribution à un appareil. La largeur utilise un seuil et un lissage de cinq bins. Bluetooth classique, BLE, recherche d’association et connexion ne sont pas distingués par cette seule mesure.</p></section>`;
    }
    if (list(latest.notes).length) html += `<details class="pluto-notes"><summary>Conditions et limites de cette capture</summary><ul>${list(latest.notes).slice(0,20).map(value=>`<li>${esc(value)}</li>`).join('')}</ul></details>`;
    return html;
  }

  function live(state) { return current === state && !state.abort.signal.aborted; }
  function schedule(state) {
    clearTimeout(state.timer);
    if (live(state) && !document.hidden) state.timer = setTimeout(()=>poll(state),3000);
  }
  function paint(state, data) {
    if (!live(state)) return;
    state.data = data;
    const status = document.getElementById('pluto-status');
    if (status) status.textContent = `${labels[data.status] || 'État du capteur à vérifier'} · réception seule · relevés intermittents`;
    const result = document.getElementById('pluto-result');
    if (result) result.innerHTML = renderResult(data);
    const start = document.getElementById('pluto-start'), stop = document.getElementById('pluto-stop');
    if (start) start.disabled = state.busy || data.running === true;
    if (stop) stop.disabled = state.busy || data.running !== true;
    drawSpectrum(data.latest);
  }
  async function request(state, action) {
    const response = await fetch('/api/pluto'+(action?'/'+action:''), {
      signal:state.abort.signal, cache:'no-store',
      ...(action?{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'}:{})
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || `Erreur HTTP ${response.status}`);
    return result;
  }
  async function poll(state) {
    if (!live(state) || state.polling || document.hidden) return;
    state.polling = true;
    try { paint(state, await request(state)); }
    catch (error) {
      if (live(state)) paint(state,{...state.data,status:'ERROR',last_error:error.message,stale:true});
    } finally { state.polling=false;schedule(state); }
  }
  async function control(state, action) {
    if (!live(state) || state.busy) return;
    state.busy=true;paint(state,state.data || {});
    try { await request(state,action);await poll(state); }
    catch (error) { if(live(state)) paint(state,{...state.data,status:'ERROR',last_error:error.message,stale:true}); }
    finally { state.busy=false;if(live(state)) paint(state,state.data || {}); }
  }

  function drawSpectrum(latest) {
    drawWaterfall(latest?.temporal?.waterfall);
    const canvas = document.getElementById('pluto-spectrum');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const w=Math.max(280,canvas.clientWidth || 700), h=290, ratio=window.devicePixelRatio || 1;
    canvas.width=w*ratio;canvas.height=h*ratio;ctx.scale(ratio,ratio);
    const frequency=list(latest?.spectrum?.frequency_hz), power=list(latest?.spectrum?.power_relative_db);
    const rows=frequency.map((x,i)=>[x,power[i]]).filter(row=>row.every(finite));
    ctx.fillStyle='#fff';ctx.fillRect(0,0,w,h);ctx.font='11px -apple-system, sans-serif';
    if (rows.length<2) {ctx.fillStyle='#5e7180';ctx.fillText('Spectre indisponible pour cette capture.',20,40);return;}
    const left=58,right=18,top=18,bottom=50,pw=w-left-right,ph=h-top-bottom;
    const minX=rows[0][0],maxX=rows[rows.length-1][0];
    if (maxX<=minX) return;
    const values=rows.map(row=>row[1]),minY=Math.floor(Math.min(...values)/10)*10,maxY=Math.max(minY+10,Math.ceil(Math.max(...values)/10)*10);
    ctx.lineWidth=1;
    for(let i=0;i<=4;i++) {
      const x=left+pw*i/4,y=top+ph*i/4;
      ctx.strokeStyle='#e2e8ed';ctx.beginPath();ctx.moveTo(x,top);ctx.lineTo(x,top+ph);ctx.stroke();
      ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(left+pw,y);ctx.stroke();
      ctx.fillStyle='#526878';ctx.textAlign='center';ctx.fillText(number((minX+(maxX-minX)*i/4)/1e6,2),x,h-bottom+19);
      ctx.textAlign='right';ctx.fillText(number(maxY-(maxY-minY)*i/4,0),left-9,y+4);
    }
    ctx.strokeStyle='#245e88';ctx.lineWidth=1.5;ctx.beginPath();
    rows.forEach(([x,y],i)=>{const px=left+(x-minX)/(maxX-minX)*pw,py=top+(maxY-y)/(maxY-minY)*ph;i?ctx.lineTo(px,py):ctx.moveTo(px,py);});ctx.stroke();
    ctx.fillStyle='#526878';ctx.textAlign='center';ctx.fillText('Fréquence · MHz',left+pw/2,h-8);
    ctx.save();ctx.translate(14,top+ph/2);ctx.rotate(-Math.PI/2);ctx.fillText('Puissance spectrale relative · dB',0,0);ctx.restore();
  }

  function drawWaterfall(data) {
    const canvas=document.getElementById('pluto-waterfall');
    if(!canvas || !data)return;
    const ctx=canvas.getContext('2d');if(!ctx)return;
    const rows=list(data.power_relative_db),frequency=list(data.frequency_hz),times=list(data.time_s);
    if(!rows.length || !frequency.length)return;
    const w=Math.max(280,canvas.clientWidth||700),h=300,ratio=window.devicePixelRatio||1;
    canvas.width=w*ratio;canvas.height=h*ratio;ctx.scale(ratio,ratio);
    ctx.fillStyle='#fff';ctx.fillRect(0,0,w,h);
    const left=58,top=18,pw=w-left-18,ph=h-top-48;
    for(let y=0;y<rows.length;y++)for(let x=0;x<frequency.length;x++){
      const v=finite(rows[y]?.[x])?Math.max(0,Math.min(1,(rows[y][x]+70)/70)):0;
      ctx.fillStyle=data.usable_frequency?.[x]===false?'#e4e6e5':`rgb(${Math.round(30+218*v)},${Math.round(37+119*v)},${Math.round(40+12*v)})`;
      ctx.fillRect(left+x*pw/frequency.length,top+y*ph/rows.length,pw/frequency.length+1,ph/rows.length+1);
    }
    ctx.fillStyle='#526878';ctx.font='11px -apple-system,sans-serif';ctx.textAlign='right';
    ctx.fillText(number((times[0]||0)*1000,1)+' ms',left-5,top+10);
    ctx.fillText(number((times[times.length-1]||0)*1000,1)+' ms',left-5,top+ph);
    ctx.textAlign='left';ctx.fillText(number(frequency[0]/1e6,2)+' MHz',left,h-21);
    ctx.textAlign='right';ctx.fillText(number(frequency[frequency.length-1]/1e6,2)+' MHz',w-18,h-21);
  }

  function mount() {
    unmount();
    const state={abort:new AbortController(),timer:null,data:null,busy:false,polling:false};current=state;
    state.resize=()=>{if(live(state))drawSpectrum(state.data?.latest);};
    state.visibility=()=>{clearTimeout(state.timer);if(!document.hidden)poll(state);};
    window.addEventListener('resize',state.resize);
    document.addEventListener('visibilitychange',state.visibility);
    document.getElementById('pluto-start')?.addEventListener('click',()=>control(state,'start'));
    document.getElementById('pluto-stop')?.addEventListener('click',()=>control(state,'stop'));
    window.DoramPlutoGuidance?.mount();
    poll(state);
  }
  function unmount() {
    window.DoramPlutoGuidance?.unmount();
    if (!current) return;
    const state=current;current=null;state.abort.abort();clearTimeout(state.timer);
    window.removeEventListener('resize',state.resize);
    document.removeEventListener('visibilitychange',state.visibility);
  }
  window.DoramPluto={render,renderResult,mount,unmount};
})();

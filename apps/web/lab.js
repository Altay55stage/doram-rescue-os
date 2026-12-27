/* DORaM laboratory: display observations and explicitly declared experiments. */
(function (root) {
  'use strict';
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const finite = value => typeof value === 'number' && Number.isFinite(value);
  const number = (value, digits = 1) => finite(value) ? value.toFixed(digits) : '—';
  const pending = guidance => guidance?.collection?.status === 'WAITING_FOR_CAPTURE';
  function measurementError(reason) {
    if (/marge de 6 dB/.test(reason || '')) return 'Signal trop faible dans la bande choisie : moins de 6 dB au-dessus du bruit. Aucun déplacement proposé. Choisissez une activité visible dans le spectre.';
    if (/tronquée|proche du DC/.test(reason || '')) return 'Bande hors de la zone exploitable ou trop proche du centre du récepteur. Choisissez une autre bande visible.';
    if (/saturation/.test(reason || '')) return 'Mesure refusée : saturation ou qualité insuffisante.';
    if (/Orientation modifiée/.test(reason || '')) return 'Gardez la même orientation de l’antenne pendant les déplacements.';
    if (/Réglages modifiés/.test(reason || '')) return 'Les réglages radio ont changé : démarrez une nouvelle expérience.';
    return 'Mesure interrompue. Vérifiez la réception et recommencez.';
  }
  function model(data) {
    const radio = data?.radio || {}, guidance = data?.guidance || {}, analysis = guidance.analysis || {};
    const fresh = radio.running === true && !radio.stale && !!radio.latest && !['ERROR','STOPPED'].includes(radio.status);
    const canMeasure = fresh && !!guidance.session && !pending(guidance);
    const suggestion = fresh && !pending(guidance) && analysis.status === 'EXPERIMENTAL_GUIDANCE' && guidance.session?.controlled_source === true && finite(analysis.suggestion?.x_m) && finite(analysis.suggestion?.y_m) ? analysis.suggestion : null;
    const devices = Array.isArray(data?.protocols?.devices) ? data.protocols.devices : [];
    return {fresh,canMeasure,suggestion,pending:pending(guidance),wifi:devices.filter(x=>x.kind==='WIFI_ACCESS_POINT'),bluetooth:devices.filter(x=>x.kind==='BLE_ADVERTISER')};
  }
  function missionModel(data) {
    const radio = data?.radio || {}, m = model(data), modules = data?.field?.modules || {};
    const error = !!radio.last_error || radio.status === 'ERROR';
    const latest = radio.latest || {};
    return {
      state: error ? 'Récepteur SDR indisponible' : !radio.running ? 'Écoute SDR en pause' : m.fresh ? 'Écoute et analyse en cours' : 'En attente d’une acquisition',
      explanation: error ? 'La SDR ne fournit pas de nouvelle mesure. Les interfaces Wi-Fi et Bluetooth restent affichées séparément.' : !radio.running ? 'Démarrez l’écoute pour recevoir et analyser de nouvelles acquisitions.' : 'L’analyse suit les acquisitions reçues, sans lancer un scan à la main. La réception se fait par fenêtres, pas en continu.',
      candidates: m.fresh && Array.isArray(latest.candidates) ? latest.candidates.length : null,
      ble: modules.bluetooth?.status === 'OBSERVED' ? m.bluetooth.length : null,
      wifi: modules.wifi?.status === 'OBSERVED' ? m.wifi.length : null,
      zone: 'Aucune zone localisée.',
      locationNote: 'Position automatique du récepteur et suivi d’une même source non établis. Une activité radio ne confirme pas une présence humaine.'
    };
  }
  function hotCold(data) {
    const m = model(data), g = data?.guidance || {}, a = g.analysis || {};
    if (!m.fresh) return {state:'Réception SDR requise',levels:'',action:'Attendre de nouvelles acquisitions avant de comparer.'};
    if (m.pending) return {state:'Mesure en cours · rester immobile',levels:'',action:'Attendre les trois acquisitions avant de déplacer le récepteur.'};
    if (g.collection?.status === 'ERROR') return {state:'Comparaison indisponible',levels:'',action:measurementError(g.collection.last_error)};
    const groups = (a.position_groups || []).filter(p=>p.ready && finite(p.power_db));
    const previous = groups.at(-2), current = groups.at(-1);
    const levels = previous && current ? `Deux derniers points : ${number(previous.power_db)} → ${number(current.power_db)} dB relatifs · variation ${number(current.power_db-previous.power_db)} dB.` : 'Deux positions distinctes avec trois acquisitions chacune sont nécessaires.';
    if (!m.suggestion) return {state:'Chaud / froid : en attente',levels,action:!g.session?'Ouvrir l’essai pour choisir la bande et la source à suivre.':a.reason || 'Aucune direction fiable disponible.'};
    return {state:'Guidage expérimental disponible',levels,action:`${m.suggestion.label} Prochain point déclaré : X ${number(m.suggestion.x_m)} m, Y ${number(m.suggestion.y_m)} m. Une hausse de niveau suggère une piste ; elle ne prouve pas une distance plus courte.`};
  }
  function sensorLabel(data, kind) {
    const sensor=data?.field?.modules?.[kind] || data?.protocols?.sensors?.[kind==='bluetooth'?'ble':kind];
    const status=typeof sensor==='string'?sensor:sensor?.status;
    const labels={OBSERVED:kind==='wifi'?'Cache système disponible':'Annonces observées',READY:'Interface disponible',OK:'Interface disponible',RUNNING:'Écoute active',SCANNING:'Recherche en cours',STALE:'Observations anciennes',UNAVAILABLE:'Interface indisponible',ERROR:'Interface en erreur',MISSING:'Interface absente',DISABLED:'Interface désactivée'};
    return labels[status] || 'Disponibilité non confirmée';
  }
  function move(pose, direction, step, heading) {
    if (!finite(step) || step <= 0 || !finite(heading)) return {...pose};
    const a=heading*Math.PI/180, vectors={forward:[Math.sin(a),Math.cos(a)],back:[-Math.sin(a),-Math.cos(a)],left:[-Math.cos(a),Math.sin(a)],right:[Math.cos(a),-Math.sin(a)]};
    const v=vectors[direction]; return v ? {x_m:pose.x_m+v[0]*step,y_m:pose.y_m+v[1]*step} : {...pose};
  }
  function estimated(result) {return result?.status==='ESTIMATED' && finite(result.position?.x_m) && finite(result.position?.y_m) && finite(result.uncertainty?.radius_m) && result.uncertainty.radius_m > 0;}
  function deviceRows(devices) {
    if (!devices.length) return '<p class="empty">Aucune observation disponible pour cette interface.</p>';
    const sorted=[...devices].sort((a,b)=>(b.rssi_dbm??-999)-(a.rssi_dbm??-999));
    const powers=sorted.map(d=>d.rssi_dbm).filter(finite);
    const rows=items=>items.map(d=>`<div class="device"><div>${esc(d.id || d.pseudonym || 'Observation')}<small>${d.freshness==='LIVE_OBSERVATION'?'Annonce reçue lors du relevé':'En cache · présence actuelle non confirmée'}</small></div><strong>${number(d.rssi_dbm,0)} dBm</strong></div>`).join('');
    return `<p class="native-summary"><strong>${devices.length}</strong> observations · RSSI ${powers.length?`${number(Math.min(...powers),0)} à ${number(Math.max(...powers),0)} dBm`:'indisponible'}</p><p class="caption">Identifiants anonymes temporaires : ce compteur ne donne pas un nombre de personnes.</p>${rows(sorted.slice(0,4))}${sorted.length>4?`<details><summary>Voir les ${sorted.length-4} autres observations</summary><div class="device-scroll">${rows(sorted.slice(4))}</div></details>`:''}`;
  }
  function plan(groups, result, pose) {
    const points=(groups || []).filter(p=>finite(p.x_m)&&finite(p.y_m));
    const target=estimated(result) ? result : null;
    let xs=points.map(p=>p.x_m),ys=points.map(p=>p.y_m);
    if(pose){xs.push(pose.x_m);ys.push(pose.y_m);}
    if(target){const p=target.position,r=target.uncertainty.radius_m;xs.push(p.x_m-r,p.x_m+r);ys.push(p.y_m-r,p.y_m+r);}
    if(!xs.length)return '<p class="empty">Le plan apparaît après les premières mesures.</p>';
    const minX=Math.min(...xs)-1,maxX=Math.max(...xs)+1,minY=Math.min(...ys)-1,maxY=Math.max(...ys)+1,scale=Math.min(560/(maxX-minX),250/(maxY-minY)),x=v=>40+(v-minX)*scale,y=v=>290-(v-minY)*scale;
    return `<svg class="local-svg" viewBox="0 0 640 340" role="img" aria-label="Plan local des positions déclarées en mètres"><text x="20" y="22" fill="#526774" font-size="13">Plan local · X vers la droite, Y vers l’avant · mètres</text>${target?`<circle cx="${x(target.position.x_m)}" cy="${y(target.position.y_m)}" r="${target.uncertainty.radius_m*scale}" fill="#145c9420" stroke="#145c94" stroke-dasharray="5 4"/><text x="${x(target.position.x_m)+8}" y="${y(target.position.y_m)-10}" font-size="12">Zone estimée</text>`:''}${points.map((p,i)=>`<circle cx="${x(p.x_m)}" cy="${y(p.y_m)}" r="5" fill="#145c94"/><text x="${x(p.x_m)+9}" y="${y(p.y_m)+4}" font-size="12">${i+1} · ${number(p.x_m)}, ${number(p.y_m)}</text>`).join('')}${pose?`<path d="M ${x(pose.x_m)} ${y(pose.y_m)-8} l 7 14 h -14 Z" fill="#b36b16"/><text x="20" y="325" font-size="12" fill="#8c5514">▲ Position déclarée : (${number(pose.x_m)}, ${number(pose.y_m)}) m</text>`:''}</svg>`;
  }
  root.DoramLab={esc,model,missionModel,hotCold,move,estimated,deviceRows,plan,sensorLabel,measurementError};
  if(typeof document==='undefined')return;
  let data={},pose={x_m:0,y_m:0},posting=false,destroyed=false,timer=null,controller=null,antennaOptions='',sessionLoaded=false;
  const $=id=>document.getElementById(id);
  function notice(message,error=false){$('notice').textContent=message;$('notice').classList.toggle('error',error);}
  async function post(url,body){if(posting)throw new Error('Une opération est déjà en cours.');posting=true;renderControls();try{const response=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const result=await response.json();if(!response.ok||result.error)throw new Error(result.error||result.detail||'Mesure refusée.');return result;}finally{posting=false;renderControls();}}
  function action(task){return async event=>{event?.preventDefault();try{await task(event);await poll();}catch(e){notice(typeof e.message==='string'?e.message:'Opération impossible.',true);}};}
  function spectrum(canvas, values, frequencies){const rect=canvas.getBoundingClientRect();if(!rect.width)return;const ratio=Math.min(root.devicePixelRatio||1,2),w=rect.width,h=rect.height;canvas.width=w*ratio;canvas.height=h*ratio;const ctx=canvas.getContext('2d');ctx.scale(ratio,ratio);ctx.clearRect(0,0,w,h);ctx.font='11px Arial';ctx.fillStyle='#526774';if(!Array.isArray(values)||values.length<2){ctx.fillText('Aucun spectre reçu.',16,30);return;}const good=values.filter(finite);if(!good.length)return;const lo=Math.min(...good)-5,hi=Math.max(...good)+5;ctx.strokeStyle='#e0e7eb';for(let i=0;i<4;i++){const y=15+i*(h-45)/3;ctx.beginPath();ctx.moveTo(45,y);ctx.lineTo(w-15,y);ctx.stroke();ctx.fillText(number(hi-i*(hi-lo)/3,0),5,y+4);}ctx.strokeStyle='#145c94';ctx.lineWidth=1.5;ctx.beginPath();values.forEach((v,i)=>{if(!finite(v))return;const x=45+i*(w-60)/(values.length-1),y=15+(hi-v)*(h-45)/(hi-lo);i?ctx.lineTo(x,y):ctx.moveTo(x,y);});ctx.stroke();if(Array.isArray(frequencies)&&frequencies.length){ctx.fillText(number(frequencies[0]/1e6,2),45,h-7);ctx.fillText(number(frequencies.at(-1)/1e6,2)+' MHz',Math.max(60,w-100),h-7);}}
  function waterfall(raw){const canvas=$('waterfall'),rows=raw?.power_relative_db;canvas.hidden=!(Array.isArray(rows)&&rows.length&&Array.isArray(rows[0]));if(canvas.hidden)return;const w=canvas.width=512,h=canvas.height=Math.min(rows.length,128),ctx=canvas.getContext('2d');rows.slice(-h).forEach((row,j)=>row.forEach((value,i)=>{const a=Math.max(0,Math.min(1,(Number(value)+70)/70));ctx.fillStyle=`rgb(${Math.round(240-a*220)},${Math.round(247-a*155)},${Math.round(251-a*103)})`;ctx.fillRect(i*w/row.length,j,w/row.length+1,1);}));}
  function renderControls(){const m=model(data),busy=posting||m.pending;$('mission-toggle').disabled=posting;$('measure').disabled=!m.canMeasure||posting;$('cancel-measure').hidden=!m.pending;$('cancel-measure').disabled=posting;$('capture-toggle').disabled=posting;$('capture-toggle').textContent=data.radio?.running?'Mettre la réception SDR en pause':'Démarrer la réception SDR';document.querySelectorAll('[data-move]').forEach(b=>b.disabled=busy);$('guidance-form').querySelectorAll('input,button').forEach(e=>e.disabled=busy);$('heading').disabled=busy;$('step').disabled=busy;$('pose-label').textContent=`Position déclarée : X ${number(pose.x_m)} m · Y ${number(pose.y_m)} m`;} 
  function render(){const radio=data.radio||{},g=data.guidance||{},a=g.analysis||{},m=model(data),latest=radio.latest||{},settings=latest.settings||{};
    const mission = missionModel(data);
    $('mission-state').textContent = mission.state;
    $('mission-explanation').textContent = mission.explanation;
    $('mission-sdr').textContent = finite(mission.candidates) ? String(mission.candidates) : '—';
    $('mission-sdr-note').textContent = finite(mission.candidates) ? 'Activité(s) retenue(s) dans la dernière acquisition · pas un nombre d’appareils' : 'Aucune mesure SDR récente exploitable';
    $('mission-ble').textContent = finite(mission.ble) ? String(mission.ble) : '—';
    $('mission-ble-note').textContent = finite(mission.ble) ? 'Annonceur(s) BLE observé(s) · pas un nombre de personnes' : 'Aucune observation Bluetooth récente disponible';
    $('mission-wifi').textContent = finite(mission.wifi) ? String(mission.wifi) : '—';
    $('mission-zone').textContent = mission.zone;
    $('mission-location-note').textContent = mission.locationNote;
    $('mission-toggle').disabled = posting;
    $('mission-toggle').textContent = radio.running ? 'Mettre l’écoute en pause' : 'Démarrer l’écoute';
    const hot = hotCold(data);
    $('hotcold-state').textContent = hot.state;
    $('hotcold-levels').textContent = hot.levels;
    $('hotcold-action').textContent = hot.action;
    $('mission-band').textContent = m.fresh ? `Bande actuelle : ${number(settings.frequency_hz/1e6,3)} MHz · filtre RF ${number(settings.rf_bandwidth_hz/1e6,2)} MHz · niveau global ${number(latest.power_relative_db)} dB relatifs. Ce filtre ne couvre pas entièrement un canal Wi-Fi de 20/40 MHz.` : 'Aucune mesure SDR récente exploitable.';
    $('mission-bt-state').textContent = data.bluetooth_state?.label || 'État non déterminé';
    const records = data.antenna_measurements || [];
    $('mission-antennas').textContent = records.length ? `${records.length} mesure(s) instrumentale(s) saisie(s) · gain non établi par le S11` : 'Inventaire disponible · aucune mesure instrumentale consignée';
    $('sdr-status').textContent=radio.stale || radio.status==='ERROR' ? 'Historique · réception indisponible' :({CAPTURING:'Acquisition en cours',WAITING:'En réception',ERROR:'Instrument indisponible',STOPPED:'En pause'}[radio.status]||'Aucune acquisition');
    $('sdr-settings').textContent=latest.captured_utc?`${number(settings.frequency_hz/1e6,3)} MHz · échantillonnage ${number(settings.sample_rate_sps/1e6,2)} MS/s · filtre RF ${number(settings.rf_bandwidth_hz/1e6,2)} MHz · ${radio.completed_captures||0} acquisitions · ${new Date(latest.captured_utc).toLocaleTimeString('fr-FR')}${!m.fresh?' · RELEVÉ HISTORIQUE':''}`:'Aucune acquisition matérielle disponible.';
    spectrum($('spectrum'),latest.spectrum?.power_relative_db,latest.spectrum?.frequency_hz);waterfall(latest.temporal?.waterfall);
    const candidates=Array.isArray(latest.candidates)?latest.candidates:[];
    $('candidates').innerHTML=candidates.length?`<div class="table-scroll"><table><thead><tr><th>Activité détectée</th><th>Largeur</th><th>Au-dessus du bruit</th><th>Interprétation</th></tr></thead><tbody>${candidates.map(c=>`<tr><td>${number(c.center_hz/1e6,3)} MHz</td><td>${number(c.width_hz/1e6,3)} MHz${c.touches_edge?' · tronquée':''}</td><td>${number(c.above_floor_db)} dB</td><td>Protocole non confirmé</td></tr>`).join('')}</tbody></table></div>`:'<p class="empty">Aucune activité retenue dans le dernier relevé. Cela ne prouve pas l’absence d’appareils.</p>';
    $('mission-signals').innerHTML = m.fresh ? $('candidates').innerHTML : '<p>Aucune caractérisation actuelle disponible.</p>';
    $('capture-quality').textContent=latest.quality?.clipping_detected?'Attention : saturation détectée. Réduire le gain avant de comparer les puissances.':'Les acquisitions sont des fenêtres temporelles : certains signaux courts peuvent être manqués.';
    ['wifi','bluetooth'].forEach(kind=>{const el=$(kind+'-devices'),open=el.querySelector('details')?.open,scroll=el.querySelector('.device-scroll')?.scrollTop||0;el.innerHTML=deviceRows(m[kind]);const details=el.querySelector('details');if(details)details.open=!!open;const list=el.querySelector('.device-scroll');if(list)list.scrollTop=scroll;});$('bluetooth-state').textContent=data.bluetooth_state?.label||'État de connexion non déterminé.';
    const crc=data.field?.modules?.sdr_ble?.decoded_crc_packets;
    $('wifi-status').textContent=sensorLabel(data,'wifi');$('bluetooth-status').textContent=sensorLabel(data,'bluetooth');
    if(g.session&&!sessionLoaded){const f=$('guidance-form');f.elements.frequency.value=g.session.frequency_hz/1e6;f.elements.bandwidth.value=g.session.bandwidth_hz/1e6;f.elements.antenna.value=g.session.antenna_label||'';f.elements.source.value=g.session.source_label||'';f.elements.controlled.checked=g.session.controlled_source===true;sessionLoaded=true;}
    $('ble-evidence').textContent=data.field?.modules?.bluetooth?.status==='OBSERVED' && m.bluetooth.some(d=>d.freshness==='LIVE_OBSERVATION')?'Annonce BLE détectée par l’interface Bluetooth.':finite(crc)&&crc>0?`${crc} paquet(s) BLE validé(s) par CRC dans le relevé SDR.`:'Pas d’annonce BLE récente confirmée. Un pic étroit ne suffit pas à identifier Bluetooth.';
    $('collection').textContent=m.pending?`Restez immobile : ${g.collection.collected_captures||0} / ${g.collection.target_captures||3} acquisitions.`:g.collection?.status==='ERROR'?measurementError(g.collection.last_error):`${(a.position_groups||[]).length} position(s) mesurée(s).`;
    $('direction').textContent=!m.fresh?'Réception SDR indisponible ou ancienne. Relancez une acquisition avant de mesurer.':m.pending?'Acquisition en cours : restez immobile.':g.collection?.status==='ERROR'?measurementError(g.collection.last_error):!g.session?'Choisissez le signal et l’antenne, puis cliquez sur « Appliquer au suivi ».':m.suggestion?`${m.suggestion.label||'Prochaine position proposée'} · X ${number(m.suggestion.x_m)} m, Y ${number(m.suggestion.y_m)} m. Conseil expérimental : confirmer par une nouvelle mesure.`:a.reason||'Mesurez ici, puis déplacez-vous sur deux axes pour comparer les niveaux.';
    $('local-plan').innerHTML=plan(a.position_groups,null,pose);$('point-list').innerHTML=(a.position_groups||[]).length?`<div class="table-scroll"><table><thead><tr><th>Position déclarée</th><th>Acquisitions</th><th>Puissance relative</th><th>Dispersion</th></tr></thead><tbody>${a.position_groups.map(p=>`<tr><td>(${number(p.x_m)}, ${number(p.y_m)}) m</td><td>${esc(p.captures)}</td><td>${number(p.power_db)} dB</td><td>${number(p.scatter_db)} dB</td></tr>`).join('')}</tbody></table></div>`:'';
    const antennas=Array.isArray(data.antennas)?data.antennas:[];const options=antennas.map(a=>`<option value="${esc(a.id)}">${esc(a.label)}</option>`).join('');if(options!==antennaOptions){$('antenna-select').innerHTML=options;antennaOptions=options;}
    $('antenna-inventory').innerHTML=antennas.map(a=>`<article class="module"><h2>${esc(a.label)}</h2><span class="badge">${a.calibrated?'Calibration consignée':'Non caractérisée'}</span><p>${esc(a.notes)}</p><p class="caption">Gain : ${a.calibrated&&finite(a.gain_dbi)?number(a.gain_dbi)+' dBi':'non mesuré'}</p></article>`).join('');
    $('antenna-records').innerHTML=(data.antenna_measurements||[]).length?`<div class="table-scroll"><table><thead><tr><th>Antenne</th><th>Fréquence</th><th>S11</th><th>ROS calculé</th><th>Instrument</th></tr></thead><tbody>${data.antenna_measurements.map(r=>`<tr><td>${esc(r.antenna_id)}</td><td>${number(r.frequency_hz/1e6,3)} MHz</td><td>${number(r.s11_db)} dB</td><td>${number(r.vswr,2)}</td><td>${esc(r.instrument)}</td></tr>`).join('')}</tbody></table></div>`:'<p class="empty">Aucune mesure instrumentale consignée.</p>';
    renderControls();
  }
  async function poll(){if(destroyed||document.hidden)return;controller?.abort();controller=new AbortController();try{const response=await fetch('/api/lab',{signal:controller.signal,cache:'no-store'});if(!response.ok)throw new Error('Le laboratoire ne répond pas.');data=await response.json();notice(data.radio?.last_error?'Réception SDR interrompue. Les observations anciennes restent identifiées.':'Laboratoire connecté · les positions et les mesures instrumentales sont déclarées par l’opérateur.',!!data.radio?.last_error);render();}catch(e){if(e.name!=='AbortError'){data={...data,radio:{...data.radio,stale:true}};render();notice('Connexion au laboratoire interrompue. Les mesures affichées peuvent être anciennes.',true);}}}
  document.querySelectorAll('[data-tab]').forEach(b=>b.addEventListener('click',()=>{document.querySelectorAll('.panel').forEach(p=>p.hidden=p.id!==b.dataset.tab);document.querySelectorAll('[data-tab]').forEach(n=>n===b?n.setAttribute('aria-current','page'):n.removeAttribute('aria-current'));if(b.dataset.tab==='observer')render();}));
  $('expert-toggle').onclick=()=>{
    const opening = $('expert-tabs').hidden;
    $('expert-tabs').hidden = !opening;
    $('expert-toggle').setAttribute('aria-expanded', String(opening));
    if (!opening) document.querySelector('[data-tab="mission"]').click();
  };
  function mode(tri){$('guidance-view').hidden=tri;$('tri-view').hidden=!tri;$('mode-guidance').setAttribute('aria-pressed',String(!tri));$('mode-tri').setAttribute('aria-pressed',String(tri));}
  $('mode-guidance').onclick=()=>mode(false);$('mode-tri').onclick=()=>mode(true);
  function openExperiment(tab) {
    $('expert-tabs').hidden = false;
    $('expert-toggle').setAttribute('aria-expanded','true');
    document.querySelector(`[data-tab="${tab}"]`).click();
  }
  document.querySelectorAll('[data-open]').forEach(button=>button.onclick=()=>{openExperiment(button.dataset.open);if(button.dataset.open==='localiser')mode(false);});
  $('open-trilateration').onclick=()=>{openExperiment('localiser');mode(true);};
  $('capture-toggle').onclick=action(()=>post(data.radio?.running?'/api/pluto/stop':'/api/pluto/start',{}));
  $('mission-toggle').onclick=action(()=>post(data.radio?.running?'/api/pluto/stop':'/api/pluto/start',{}));
  $('guidance-form').onsubmit=action(async()=>{const f=new FormData($('guidance-form'));await post('/api/pluto/guidance/configure',{frequency_hz:Number(f.get('frequency'))*1e6,bandwidth_hz:Number(f.get('bandwidth'))*1e6,antenna_label:f.get('antenna'),source_label:f.get('source'),controlled_source:f.get('controlled')==='on'});});
  $('measure').onclick=action(()=>post('/api/pluto/guidance/point',{...pose,heading_deg:Number($('heading').value)}));$('cancel-measure').onclick=action(()=>post('/api/pluto/guidance/cancel',{}));
  document.querySelectorAll('[data-move]').forEach(b=>b.onclick=()=>{if(posting||pending(data.guidance))return;pose=move(pose,b.dataset.move,Number($('step').value),Number($('heading').value));render();});
  function addRow(){if($('tri-plan')){$('tri-plan').innerHTML='';$('tri-result').textContent='';}const n=$('tri-rows').children.length+1,row=document.createElement('tr');row.innerHTML=`<td>${n}</td>${['x_m','y_m','distance_m','uncertainty_m'].map(name=>`<td><input aria-label="Point ${n}, ${name}" data-field="${name}" type="number" step="any" ${name==='distance_m'||name==='uncertainty_m'?'min="0.001"':''} required></td>`).join('')}`;$('tri-rows').append(row);}
  for(let i=0;i<3;i++)addRow();$('add-tri').onclick=addRow;
  function clearTri(){$('tri-plan').innerHTML='';$('tri-result').textContent='';}
  $('tri-form').addEventListener('input',clearTri);
  $('tri-form').onsubmit=action(async()=>{clearTri();const measurements=Array.from($('tri-rows').children).map(row=>Object.fromEntries(Array.from(row.querySelectorAll('input')).map(i=>[i.dataset.field,Number(i.value)])));const r=await post('/api/lab/trilateration',{source_label:new FormData($('tri-form')).get('source'),measurements});if(estimated(r)){$('tri-result').textContent=`Estimation : X ${number(r.position.x_m)} m, Y ${number(r.position.y_m)} m · rayon d’incertitude ${number(r.uncertainty.radius_m)} m. ${r.uncertainty.label||''} Résidu : ${number(r.residual_rmse_m,2)} m. Distances fournies par l’opérateur. ${(r.limits||[]).join(' ')}`;$('tri-plan').innerHTML=plan(measurements,r,null);}else{$('tri-result').textContent=r.reason||'La géométrie ou les mesures ne permettent pas une estimation.';$('tri-plan').innerHTML='';}});
  $('antenna-form').onsubmit=action(async()=>{const f=new FormData($('antenna-form'));await post('/api/lab/antenna-measurement',{antenna_id:f.get('antenna_id'),frequency_hz:Number(f.get('frequency'))*1e6,s11_db:Number(f.get('s11_db')),instrument:f.get('instrument'),operator_note:f.get('operator_note')});});
  document.addEventListener('visibilitychange',()=>{if(document.hidden)controller?.abort();else poll();});root.addEventListener('resize',()=>{if(!$('observer').hidden)render();});root.addEventListener('pagehide',()=>{destroyed=true;controller?.abort();clearInterval(timer);});
  renderControls();poll();timer=setInterval(poll,2000);
})(globalThis);

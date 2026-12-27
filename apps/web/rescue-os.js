/* Rescue OS: observations stay real; simulation and replay require an explicit action. */
(function(root){
  'use strict';
  const finite = value => typeof value === 'number' && Number.isFinite(value);
  const fmt = (value,digits=1) => finite(value)?value.toFixed(digits):'—';
  const escape = value => String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const time = stamp => {const date=new Date(stamp);return stamp&&!Number.isNaN(date.valueOf())?date.toLocaleTimeString('fr-FR'):'Inconnue';};
  function model(lab){
    const radio=lab?.radio||{},latest=radio.latest||{},guidance=lab?.guidance||{},analysis=guidance.analysis||{},collection=guidance.collection||{};
    const fresh=radio.running===true&&!radio.stale&&!radio.last_error&&!['ERROR','STOPPED'].includes(radio.status)&&!!latest.captured_utc;
    const monitoringActive=lab?.monitoring?.active??(radio.running===true);
    const pending=collection.status==='WAITING_FOR_CAPTURE';
    const source=guidance.session?.controlled_source===true;
    const suggestion=fresh&&!pending&&collection.status!=='ERROR'&&collection.status!=='CANCELLED'&&source&&analysis.status==='EXPERIMENTAL_GUIDANCE'&&finite(analysis.suggestion?.x_m)&&finite(analysis.suggestion?.y_m)?analysis.suggestion:null;
    const lost=!!guidance.session&&(!fresh||analysis.status==='STALE'||(collection.status==='ERROR'&&/bruit|perdu|interromp|arrêt/i.test(collection.last_error||'')));
    const groups=(analysis.position_groups||[]).filter(p=>finite(p.x_m)&&finite(p.y_m));
    const ready=groups.filter(p=>p.ready&&finite(p.power_db));
    const change=ready.length>=2?ready.at(-1).power_db-ready.at(-2).power_db:null;
    let command=!guidance.session?'COMMENCER UNE RECHERCHE':lost?'SIGNAL PERDU':'MESURE INSUFFISANTE',symbol=lost?'⊘':'⊙';
    if(pending){command='RESTER IMMOBILE';symbol='◉';}
    else if(suggestion){const label=suggestion.label||'';command=/Revenir|recul/i.test(label)?'RECULER':/gauche/i.test(label)?'ESSAYER À GAUCHE':/droite/i.test(label)?'ESSAYER À DROITE':/même direction|Poursuivre/i.test(label)?'AVANCER':'ESSAYER CETTE DIRECTION';symbol=command==='RECULER'?'↓':command==='ESSAYER À GAUCHE'?'←':command==='ESSAYER À DROITE'?'→':'↑';}
    let reason=!fresh?'Aucune acquisition SDR récente exploitable. Vérifiez le récepteur.':!guidance.session?'Préparez une source de test identifiable dans le laboratoire.':!source?'La source n’est pas attribuée : aucune direction ne sera proposée.':analysis.reason||'Déplacez le récepteur entre deux mesures complètes.';
    if(pending)reason=`${collection.collected_captures||0} / ${collection.target_captures||3} acquisitions. Attendez avant de déplacer le récepteur.`;
    if(collection.status==='ERROR')reason=/6 dB/.test(collection.last_error||'')?'Signal trop faible dans la bande suivie. Aucun conseil de déplacement.':'La dernière mesure a été refusée. Vérifiez la réception et recommencez.';
    if(suggestion)reason=suggestion.label;
    return {radio,monitoringActive,latest,guidance,analysis,collection,fresh,pending,source,suggestion,lost,groups,ready,change,command,symbol,reason,canMeasure:fresh&&!!guidance.session&&!pending};
  }
  function moduleInfo(lab,kind){
    const field=lab?.field?.modules?.[kind]||{},status=field.status||'UNAVAILABLE';
    const label=kind==='sdr'?'SDR':kind==='wifi'?'Wi-Fi':'Bluetooth';
    if(kind==='sdr'&&lab?.monitoring?.native_only)return {label,status:'DISABLED',recent:false,note:'Désactivée pour cet audit',tone:'warning'};
    if(kind==='sdr'&&lab?.active_receiver==='b200mini'){
      const state=lab.controlled_b200mini||{}, observation=lab.b200mini_observation||{};
      const recent=signalObservation(lab,true).recent;
      return {label:'B200mini',status:state.status,recent,note:recent&&observation.running?'Captures réelles RX2':state.connected?'Connecté · '+(observation.running?'en attente du relevé':'capture à l’arrêt'):'Liaison UHD non confirmée',tone:recent&&observation.running?'valid':'warning'};
    }
    const nativeStatus=kind==='wifi'?'Cache disponible':'Annonces reçues';
    const recent=kind==='sdr'?model(lab).fresh:status==='OBSERVED';
    return {label,status,recent,note:recent?(kind==='sdr'?'Acquisitions réelles':nativeStatus):status==='STALE'?'Observations anciennes':status==='ERROR'?'Erreur du capteur':'Indisponible',tone:recent?'valid':status==='ERROR'?'error':'warning'};
  }
  function move(pose,direction,step,heading){
    if(!finite(step)||step<=0||step>100||!finite(heading)||heading<0||heading>=360)return {...pose};
    const a=heading*Math.PI/180,vectors={forward:[Math.sin(a),Math.cos(a)],back:[-Math.sin(a),-Math.cos(a)],left:[-Math.cos(a),Math.sin(a)],right:[Math.cos(a),-Math.sin(a)]},v=vectors[direction];
    return v?{x_m:pose.x_m+v[0]*step,y_m:pose.y_m+v[1]*step}:{...pose};
  }
  function localPlan(points,pose,estimate,simulated=false){
    const good=(points||[]).filter(p=>finite(p.x_m)&&finite(p.y_m));
    const validEstimate=simulated&&estimate&&finite(estimate.x_m)&&finite(estimate.y_m)&&finite(estimate.uncertainty_m)&&estimate.uncertainty_m>0?estimate:null;
    if(!good.length&&!pose&&!validEstimate)return '<div class="empty-plan"><div class="plan-glyph" aria-hidden="true">⌖</div><strong>Aucune zone localisée</strong><p>Le plan se construit avec des mesures prises à plusieurs positions. Une seule antenne immobile ne donne pas une direction.</p></div>';
    const xs=good.map(p=>p.x_m),ys=good.map(p=>p.y_m);if(pose){xs.push(pose.x_m);ys.push(pose.y_m);}if(validEstimate){xs.push(validEstimate.x_m-validEstimate.uncertainty_m,validEstimate.x_m+validEstimate.uncertainty_m);ys.push(validEstimate.y_m-validEstimate.uncertainty_m,validEstimate.y_m+validEstimate.uncertainty_m);}
    const minX=Math.min(...xs)-1,maxX=Math.max(...xs)+1,minY=Math.min(...ys)-1,maxY=Math.max(...ys)+1,scale=Math.min(490/(maxX-minX),250/(maxY-minY)),x=v=>45+(v-minX)*scale,y=v=>285-(v-minY)*scale;
    return `<svg viewBox="0 0 580 330" role="img" aria-label="${simulated?'Parcours simulé':'Positions déclarées du récepteur'} en mètres"><defs><pattern id="local-grid" width="40" height="40" patternUnits="userSpaceOnUse"><path d="M40 0H0V40" fill="none" stroke="#1c4050" stroke-width=".6"/></pattern></defs><rect width="580" height="330" fill="url(#local-grid)"/><text x="20" y="25" fill="#9bb7c4" font-size="12">${simulated?'SIMULATION · ':''}Plan local en mètres · X / Y</text>${good.length>1?`<polyline points="${good.map(p=>`${x(p.x_m)},${y(p.y_m)}`).join(' ')}" fill="none" stroke="#56bdf1" stroke-width="2"/>`:''}${validEstimate?`<circle cx="${x(validEstimate.x_m)}" cy="${y(validEstimate.y_m)}" r="${validEstimate.uncertainty_m*scale}" fill="#61e2bd1c" stroke="#61e2bd" stroke-dasharray="5 5"/><text x="${x(validEstimate.x_m)+9}" y="${y(validEstimate.y_m)-10}" fill="#61e2bd" font-size="12">Estimation simulée</text>`:''}${good.map((p,i)=>`<circle cx="${x(p.x_m)}" cy="${y(p.y_m)}" r="4" fill="#56bdf1"/><text x="${x(p.x_m)+7}" y="${y(p.y_m)-7}" fill="#bbd7e4" font-size="10">${i+1}</text>`).join('')}${pose?`<circle cx="${x(pose.x_m)}" cy="${y(pose.y_m)}" r="7" fill="#56bdf1" stroke="#c5efff" stroke-width="2"/>`:''}<text x="20" y="315" fill="#9bb7c4" font-size="11">${simulated?'Scénario synthétique, aucune position réelle':'Points = positions du récepteur, pas des personnes'}</text></svg>`;
  }
  function observations(devices,kind,available){
    if(!available)return '<p class="empty">Aucune observation récente exploitable pour cette interface.</p>';
    const rows=(devices||[]).filter(d=>d.kind===kind).sort((a,b)=>(b.rssi_dbm??-999)-(a.rssi_dbm??-999));
    return rows.length?`<p class="caption">${rows.length} observations · identifiants anonymes temporaires</p><div class="observation-list">${rows.map((d,i)=>`<div class="observation"><div>Observation ${i+1}<small>${d.freshness==='LIVE_OBSERVATION'?'Annonce reçue lors du relevé':'Cache · fraîcheur inconnue'}</small></div><b>${fmt(d.rssi_dbm,0)} dBm</b></div>`).join('')}</div>`:'<p class="empty">Aucune observation retenue.</p>';
  }
  function eventTable(candidates,fresh){
    if(!fresh)return '<p class="empty">Aucun événement actuel disponible. Un ancien spectre peut rester affiché comme historique.</p>';
    if(!candidates?.length)return '<p class="empty">Aucun événement retenu dans cette fenêtre. Cela ne prouve pas l’absence d’appareils.</p>';
    const rows=candidates.map(c=>{
      const clipped=c.touches_edge||c.touches_frequency_edge;
      const width=c.bandwidth_valid===false||c.width_valid===false?'Indéterminée':fmt(c.width_hz/1e6,3)+' MHz';
      const duration=finite(c.nominal_duration_s)?fmt(c.nominal_duration_s*1000,1)+' ms':'—';
      return `<tr><td>${fmt(c.center_hz/1e6,3)} MHz</td><td>${width}${clipped?' · tronquée':''}</td><td>${fmt(c.above_floor_db)} dB</td><td>${duration}${c.duration_truncated?' · tronquée':''}</td><td>Non confirmé</td></tr>`;
    });
    return `<div class="table-scroll"><table><thead><tr><th>Centre</th><th>Largeur</th><th>Sur le bruit</th><th>Durée observée</th><th>Protocole</th></tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
  }
  function safeLink(value){return typeof value==='string'&&value.startsWith('/')&&!value.startsWith('//')&&!/[\r\n]/.test(value)?value:null;}
  function signalObservation(lab,serverConnected,now=Date.now()){
    const b200mini=lab.active_receiver==='b200mini';
    const state=b200mini?lab.controlled_b200mini:lab.controlled_pluto;
    const candidate=state?.latest;
    const controlled=!!candidate&&(!b200mini||['REAL','real_rx'].includes(candidate.mode));
    const legacy=model(lab);
    const capture=controlled?candidate:b200mini?{}:legacy.latest;
    const age=now-Date.parse(capture.captured_utc);
    const receiverPresent=b200mini?(state?.connected===true&&!!state.connection_id&&candidate?.connection_id===state.connection_id):state?.usb?.status==='PRESENT';
    const recent=serverConnected&&(controlled?age>=0&&age<300000&&receiverPresent:!b200mini&&legacy.fresh);
    return {capture,controlled,recent,b200mini};
  }
  function observationSummary(observation={},serverConnected=true){
    observation ||= {};
    const statuses={
      DISABLED:'Désactivée au démarrage',
      PAUSED:'En pause',
      WAITING_FOR_USB:'En attente du B200mini · reprise automatique',
      DIAGNOSING:'Vérification de la liaison UHD',
      MONITORING:'Balayage RX2 par fenêtres · session UHD partagée',
      ERROR:'Observation interrompue'
    };
    const status=serverConnected?(statuses[observation.status]||'Observation non disponible'):'Serveur indisponible';
    const item=observation.latest_window||{};
    const analysis=observation.analysis;
    const count=Number.isSafeInteger(observation.window_count)?String(observation.window_count):'—';
    const channel=[37,38,39].includes(item.channel)?'Canal publicitaire BLE '+item.channel:'Canal inconnu';
    const metrics=[
      count+' fenêtre(s)',
      ...(finite(observation.rate_windows_s)?[fmt(observation.rate_windows_s,2)+' fenêtres/s']:[]),
      ...(finite(item.frequency_hz)?[fmt(item.frequency_hz/1e6,3)+' MHz mesurés']:[]),
      ...(item.captured_utc?[channel+' · '+captureDate(item.captured_utc)]:[]),
      ...(finite(item.nominal_duration_s)?[fmt(item.nominal_duration_s*1000,1)+' ms échantillonnées']:[]),
      ...(finite(item.gap_s)?['Lacune estimée '+fmt(item.gap_s,2)+' s']:[]),
      ...(finite(observation.duty_cycle)&&observation.duty_cycle>=0&&observation.duty_cycle<=1?
        [fmt(observation.duty_cycle*100,1)+' % du temps d’observation échantillonné']:[]
      )
    ];
    const error=observation.error?String(observation.error).slice(0,250):'';
    const hash=item.mode==='REAL'&&/^[0-9a-f]{64}$/.test(item.iq_sha256)?item.iq_sha256:null;
    const derivedHash=item.mode==='REAL'&&item.iq_retained===false&&/^[0-9a-f]{64}$/.test(item.iq_samples_sha256)?item.iq_samples_sha256:null;
    const channelCounts=[37,38,39].map(key=>observation.channel_windows?.[key]||0);
    if(channelCounts.some(Boolean))metrics.push('37 / 38 / 39 : '+channelCounts.join(' / ')+' fenêtres');
    const coverage=[37,38,39].filter(key=>finite(observation.channel_coverage?.[key]));
    if(coverage.length) metrics.push('Temps échantillonné par canal '+coverage.map(key=>
      key+' = '+fmt(observation.channel_coverage[key]*100,1)+' %').join(' / '));
    if(item.gap_basis==='UHD_FIRST_SAMPLE_TIMESTAMPS') metrics.push('Lacune mesurée sur horloge UHD');
    if(observation.metadata_only_windows>0)metrics.push(observation.raw_iq_windows+' I/Q bruts · '+observation.metadata_only_windows+' résultats dérivés seuls');
    const timings=item.timings_s||{};
    const phases=[['tune_s','accord'],['rx_s','RX'],['fft_s','FFT'],['waterfall_s','waterfall'],
      ['iq_write_s','fichier I/Q'],['api_ingest_s','traitement serveur']].filter(([key])=>finite(timings[key]));
    if(phases.length) metrics.push(phases.map(([key,label])=>label+' '+fmt(timings[key]*1000,0)+' ms').join(' / '));
    const verdict='Protocole indéterminé · Présence humaine indéterminée.';
    let analysisText='Analyse RF indisponible. '+verdict;
    let modelText='';
    const verifiedArchive=hash&&analysis?.input_iq_sha256===hash;
    const boundDuringCapture=derivedHash&&analysis?.input_iq_samples_sha256===derivedHash&&analysis.captured_utc===item.captured_utc;
    if(analysis?.mode==='REAL'&&(verifiedArchive||boundDuringCapture)){
      const outcomes={
        ENERGY_CANDIDATE:'Activité énergétique candidate.',
        NO_CANDIDATE_IN_WINDOW:'Aucune activité candidate dans cette fenêtre.',
        ABSTAINED_CLIPPING:'Analyse écartée pour cause de saturation.'
      };
      const episodes=analysis.detectors?.power_anomaly?.episodes;
      const anomalies=Array.isArray(episodes)?' '+episodes.length+' épisodes d’énergie au-dessus du seuil.':'';
      const decoder=analysis.ble_decoder?.status==='INCOMPATIBLE_SAMPLE_RATE'?
        ' Décodage BLE indisponible à 1 Méch/s. Nombre de paquets avec CRC vérifié indéterminé.':'';
      analysisText=(outcomes[analysis.status]||'Résultat d’analyse indisponible.')+anomalies+decoder+' '+verdict;
      const notRun=['NOT_RUN','MODEL_UNAVAILABLE'].includes(analysis.rf_model?.status)?' '+analysis.rf_model.name+' non exécuté sur cette fenêtre.':'';
      const incompatible=analysis.nvidia_isac?.status==='INCOMPATIBLE_INPUT'?' NVIDIA ISAC incompatible avec ces données.':'';
      const origins=boundDuringCapture?' Analyse CPU à la réception. I/Q brut absent de l’archive.':' Analyse CPU déterministe sur I/Q archivés.';
      modelText=origins+' Confiance de classification non calibrée.'+notRun+incompatible;
    }
    return { status, error, metrics:metrics.join(' · '), analysisText, modelText, hash, enabled:observation.enabled===true,
      running:observation.running===true, paused:observation.status==='PAUSED' };
  }
  function bleLabSummary(state){
    if(!state?.configured)return 'Service BLE de laboratoire non configuré.';
    if(state.stopped===true)return 'Scan BLE arrêté.';
    if(state.error)return 'Scan BLE refusé ou interrompu · '+String(state.error).slice(0,250);
    if(state.status==='NO_RESPONSE')return 'Aucune annonce correspondante pendant le scan de 4 secondes.';
    if(state.status!=='OBSERVED')return 'Service configuré · aucune observation confirmée.';
    if(Number.isSafeInteger(state.observation_count)&&state.observation_count>=0){
      const observed=state.last_seen_utc?' · Dernière annonce '+captureDate(state.last_seen_utc):'';
      const power=finite(state.rssi_dbm)?' · RSSI '+fmt(state.rssi_dbm,0)+' dBm':'';
      return state.observation_count+' annonce(s) correspondante(s)'+observed+power;
    }
    return 'Service configuré · aucune observation confirmée.';
  }
  function reportHTML(report){
    if(!report)return '';
    const provenance={REAL:'Réel',SIMULATED:'Simulation',REPLAY:'Relecture historique réelle'}[report.mode]||'Provenance inconnue';
    const date=new Date(report.created_utc),stamp=report.created_utc&&!Number.isNaN(date.valueOf())?date.toLocaleString('fr-FR'):'Date inconnue';
    const links=[];
    for(const [field,label] of [['html_url','Ouvrir le rapport HTML'],['pdf_url','Rapport PDF'],['json_url','Preuves JSON']]){const link=safeLink(report[field]);if(link)links.push(`<a href="${escape(link)}" target="_blank" rel="noopener">${label}</a>`);}
    return `<span>Dernier rapport · ${escape(provenance)} · ${escape(stamp)}</span>${links.join('')}`;
  }
  root.RescueOS={model,moduleInfo,move,localPlan,observations,eventTable,escape,safeLink,reportHTML,signalObservation,observationSummary,bleLabSummary};
  if(typeof document==='undefined')return;
  const $=id=>document.getElementById(id);
  let lab={},health=null,demo=null,pose={x_m:0,y_m:0},posting=false,connected=false,controller=null,timer=null,destroyed=false,endpoint='/api/rescue-os',loadedSession=false,history=[],lastCapture=null,lastReport=null,bleLabScanning=false,bleLabError='',registry=null;
  function notify(message,tone=''){const el=$('notice');el.textContent=message;el.className='notice '+tone;}
  function goToSection(name){const section=$(name);section.focus({preventScroll:true});section.scrollIntoView({block:'start'});}
  function controls(){const m=model(lab),busy=posting||m.pending;['start','stop','report','lab-report','simulate','replay'].forEach(id=>$(id).disabled=posting||!connected);$('start').disabled=posting||!connected||m.monitoringActive;const radioBusy=lab.controlled_b200mini?.running||lab.controlled_pluto?.running||lab.b200mini_observation?.running;
    $('stop').disabled=posting||!connected||(!m.monitoringActive&&!radioBusy);
    const survey=lab.b200mini_observation||{};
    const pause=$('control-pause');
    pause.textContent=survey.status==='PAUSED'&&m.monitoringActive?'Reprendre SDR':'Pause SDR';
    pause.disabled=posting||!connected||!m.monitoringActive||lab.active_receiver!=='b200mini'||(!survey.running&&survey.status!=='PAUSED');$('measure').disabled=posting||!connected||!m.canMeasure;$('cancel').hidden=!m.pending;$('cancel').disabled=posting;document.querySelectorAll('[data-move]').forEach(b=>b.disabled=busy);['step','heading'].forEach(id=>$(id).disabled=busy);$('guidance-form').querySelectorAll('input,button').forEach(el=>el.disabled=!connected||m.pending||(posting&&el.tagName==='BUTTON'));$('pose').textContent=`Position déclarée : X ${fmt(pose.x_m)} m · Y ${fmt(pose.y_m)} m`;$('return-live').hidden=!demo;}
  async function request(url,body){if(posting)throw new Error('Une opération est déjà en cours.');posting=true;controls();renderReceiverControls();renderBleLab();try{const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const result=await r.json();if(!r.ok||result.error)throw new Error(result.error||'Opération refusée.');return result;}finally{posting=false;controls();renderReceiverControls();renderBleLab();}}
  function action(task){return async event=>{event?.preventDefault();try{await task();await poll();}catch(e){notify(/source|bande|fréquence|position|Orientation|Gain|libellé|configuration|déjà|captures|paramètre|mesure|expérience/i.test(e.message||'')?String(e.message).slice(0,250):'Opération impossible. Vérifiez la connexion et les conditions de l’expérience.','error');}};}
  function radioAction(task){return async event=>{
    event?.preventDefault();
    const error=$('receiver-error');
    error.hidden=true;
    try{await task();await poll();}
    catch(e){error.textContent=String(e.message||'Opération radio refusée.').slice(0,300);error.hidden=false;}
  };}
  function draw(canvas,values,frequencies,kind='spectrum'){
    const box=canvas.getBoundingClientRect();if(!box.width)return;const ratio=Math.min(root.devicePixelRatio||1,2),w=box.width,h=box.height;canvas.width=w*ratio;canvas.height=h*ratio;const ctx=canvas.getContext('2d');ctx.scale(ratio,ratio);ctx.clearRect(0,0,w,h);ctx.font='11px -apple-system, sans-serif';ctx.fillStyle='#9bb7c4';
    const good=(values||[]).filter(finite);if(good.length<2){ctx.fillText('En attente d’acquisitions exploitables',14,h/2);return;}const lo=Math.min(...good)-2,hi=Math.max(...good)+2,left=kind==='spectrum'?45:8,right=w-15,top=15,bottom=h-28;
    ctx.strokeStyle='#294653';ctx.lineWidth=1;for(let i=0;i<4;i++){const y=top+i*(bottom-top)/3;ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(right,y);ctx.stroke();if(kind==='spectrum')ctx.fillText(fmt(hi-i*(hi-lo)/3,0),3,y+3);}
    ctx.beginPath();ctx.strokeStyle='#61e2bd';ctx.lineWidth=kind==='spectrum'?1.5:2.5;values.forEach((v,i)=>{if(!finite(v))return;const x=left+i*(right-left)/(values.length-1),y=top+(hi-v)*(bottom-top)/(hi-lo);if(i===0)ctx.moveTo(x,y);else ctx.lineTo(x,y);});ctx.stroke();if(frequencies?.length){ctx.fillText(fmt(frequencies[0]/1e6,2),left,h-7);ctx.fillText(fmt(frequencies.at(-1)/1e6,2)+' MHz',Math.max(left,w-95),h-7);}else{ctx.fillText('Début',left,h-7);ctx.fillText('Dernier relevé',Math.max(left,w-92),h-7);}
  }
  function signalCapture(){return signalObservation(lab,connected).capture;}
  function captureDate(stamp){
    return stamp?new Date(stamp).toLocaleString('fr-FR'):'Date inconnue';
  }
  function renderControlledPluto(){
    const state=lab.controlled_pluto||{},op=state.last_operation||{},last=state.latest;
    const usb=state.usb||{};
    const messages={PRESENT:'Pluto visible sur le bus USB',ABSENT:'Pluto absente du bus USB',UNKNOWN:'État USB inconnu'};
    const transport=state.configured_uri?.startsWith('ip:')?'IIO réseau '+state.configured_uri.slice(3):'IIO USB';
    const prefix=transport+' · '+(usb.status?messages[usb.status]+' · '+captureDate(usb.checked_utc):'Diagnostic à lancer');
    const operationTime=op.ended_utc?' · '+captureDate(op.ended_utc):'';
    const result=op.error?' · Dernière erreur'+operationTime+' · '+op.error:op.status==='COMPLETE'?' · Opération terminée'+operationTime:'';
    $('controlled-pluto-state').textContent=state.running?'Opération en cours · un seul tampon au maximum.':prefix+result;
    const blocked=posting||!connected||state.enabled!==true;
    $('pluto-diagnose').disabled=blocked||state.running===true;
    $('pluto-capture').disabled=blocked||state.running===true||state.capture_ready!==true;
    $('pluto-cancel').disabled=!connected||posting||state.running!==true;
    const links=[[op.journal_path,'Journal USB/IIO'],[op.receipt_path,'Dernier diagnostic / reçu'],[last?.capture_path,'Reçu de capture'],[last?.iq_path,'I/Q réel (.npy)'],[last?.analysis_path,'Analyse JSON']];
    $('pluto-evidence').innerHTML=links.filter(([path])=>typeof path==='string'&&path.startsWith('data/pluto/controlled-')).map(([path,label])=>`<a href="/api/download?path=${encodeURIComponent(path)}">${label}</a>`).join('');
  }
  function renderReceiverControls(){
    const active=lab.active_receiver;
    const selected=active==='b200mini';
    const state=lab.controlled_b200mini||{},op=state.last_operation||{};
    const observation=observationSummary(lab.b200mini_observation,connected);
    const manualBusy=state.running===true&&!observation.running;
    const busy=state.running===true||lab.controlled_pluto?.running===true;
    const blocked=posting||!connected||lab.monitoring?.native_only===true;
    for(const receiver of ['pluto','b200mini']){
      const button=$('receiver-'+receiver);
      button.setAttribute('aria-pressed',String(active===receiver));
      button.disabled=blocked||busy;
    }
    $('receiver-selection-status').textContent=!connected?'Serveur indisponible.':active==='pluto'?'PlutoSDR sélectionnée.':selected?'USRP B200mini sélectionné.':'Mode SDR historique.';
    $('pluto-panel').hidden=selected;
    $('b200mini-panel').hidden=!selected;
    $('b200mini-home-observation').hidden=!selected;
    $('b200mini-home-observation').textContent='B200mini · '+observation.status+' · '+observation.metrics+' · '+observation.analysisText;
    $('b200mini-lab-analysis').textContent=observation.analysisText+observation.modelText;
    renderControlledPluto();
    if(!selected)return;
    $('b200mini-observation-state').textContent=observation.status+(observation.error?' · '+observation.error:'');
    $('b200mini-window-stats').textContent=observation.metrics+' · Réception intermittente.';
    $('b200mini-analysis').textContent=observation.analysisText;
    $('b200mini-window-proof').hidden=!observation.hash;
    $('b200mini-window-hash').textContent=observation.hash?('SHA-256 · '+observation.hash):'';
    const preference=$('b200mini-observation-preference');
    preference.disabled=blocked||manualBusy;
    preference.setAttribute('aria-pressed',String(observation.enabled));
    preference.textContent=observation.enabled?'Désactiver au démarrage':'Activer au démarrage';
    const pause=$('b200mini-observation-pause');
    const canPause=observation.running;
    pause.disabled=blocked||!observation.enabled||manualBusy;
    pause.textContent=canPause?'Mettre en pause':'Reprendre l’observation';
    pause.dataset.operation=canPause?'pause':'resume';
    const deviceStatus={CONNECTED:'Connecté · UHD',BOOTSTRAP:'Démarrage USB du B200mini détecté',DISCONNECTED:'Déconnecté',UNKNOWN:'Connexion à vérifier avec UHD',ERROR:'Erreur UHD'};
    const stamp=op.ended_utc?' · '+captureDate(op.ended_utc):'';
    $('controlled-b200mini-state').textContent=state.running?'Opération UHD en cours…':(deviceStatus[state.status]||deviceStatus.UNKNOWN)+stamp+(op.error?' · '+op.error:'');
    $('b200mini-diagnose').disabled=blocked||busy||observation.running||state.enabled!==true;
    $('b200mini-capture').disabled=blocked||busy||observation.running||state.enabled!==true||state.capture_ready!==true;
    $('b200mini-cancel').disabled=blocked||(!state.running&&!observation.running);
    $('b200mini-capture-form').querySelectorAll('input').forEach(input=>input.disabled=blocked||busy||observation.running);
    const {capture}=signalObservation(lab,connected);
    const links=[[op.journal_path,'Journal UHD'],[op.uhd_log_path,'Journal pilote UHD (CSV)'],[op.receipt_path,'Dernier diagnostic / reçu'],[capture.capture_path,'Reçu de capture'],[capture.iq_path,'I/Q réel (.npy)'],[capture.analysis_path,'Analyse JSON']];
    $('b200mini-evidence').innerHTML=links.filter(([path])=>typeof path==='string'&&path.startsWith('data/b200mini/')).map(([path,label])=>`<a href="/api/download?path=${encodeURIComponent(path)}">${label}</a>`).join('');
  }
  function renderBleLab(){
    const state=lab.ble_lab;
    const consent=$('ble-lab-consent');
    const active=lab.active_receiver==='b200mini'&&lab.monitoring?.active===true;
    consent.disabled=!connected||state?.configured!==true||!active||bleLabScanning||posting;
    $('ble-lab-scan').disabled=consent.disabled||!consent.checked;
    $('ble-lab-result').textContent=bleLabScanning?'Scan filtré en cours (4 secondes)…':!connected?
      'Serveur indisponible.':state?.configured&&!active?'Démarrez DORaM avec le profil B200mini pour lancer ce scan.':bleLabError||bleLabSummary(state);
  }
  function drawSignals(){const latest=signalCapture();draw($('spectrum'),latest.spectrum?.power_relative_db,latest.spectrum?.frequency_hz);const rows=latest.temporal?.waterfall?.power_relative_db,c=$('waterfall');c.hidden=!Array.isArray(rows)||!Array.isArray(rows[0]);if(c.hidden)return;c.width=512;c.height=Math.min(rows.length,128);const ctx=c.getContext('2d');rows.slice(-c.height).forEach((row,j)=>row.forEach((v,i)=>{const a=Math.max(0,Math.min(1,(v+60)/60));ctx.fillStyle=`rgb(${Math.round(9+52*a)},${Math.round(29+197*a)},${Math.round(41+148*a)})`;ctx.fillRect(i*512/row.length,j,512/row.length+1,1);}));}
  function drawActivity(){draw($('activity'),history.map(p=>p.power_db),null,'activity');}
  function renderReport(report){if(report)lastReport=report;$('report-links').innerHTML=reportHTML(lastReport);}
  function renderDemo(){const el=$('demo-result');if(!demo){el.innerHTML='';$('lab-report-links').innerHTML='';return;} $('lab-report-links').innerHTML=reportHTML(demo.report);const simulated=demo.mode==='SIMULATED';const samples=Array.isArray(demo.samples)?demo.samples:[];el.innerHTML=`<div class="demo-results"><span class="badge warning">${simulated?'SIMULATION':'REPLAY · HISTORIQUE RÉEL'}</span><p>${simulated?'Scénario synthétique reproductible. Les coordonnées et les niveaux ci-dessous ne proviennent pas du matériel.':'Relecture de données archivées. Aucun nouveau signal n’a été mesuré par cette action.'}</p><p>${samples.length?`${samples.length} mesures du scénario.`:escape(demo.summary?.label||demo.message||'Résultat enregistré.')}</p>${demo.estimate?`<p>Estimation simulée : X ${fmt(demo.estimate.x_m)} m · Y ${fmt(demo.estimate.y_m)} m · rayon ${fmt(demo.estimate.uncertainty_m)} m.</p>`:''}${simulated&&demo.methods?`<div class="table-scroll"><table><thead><tr><th>Méthode simulée</th><th>Erreur</th><th>Déplacements</th><th>Trajet</th></tr></thead><tbody>${Object.entries(demo.methods).map(([key,run])=>`<tr><td>${escape(key)} · ${escape(run.label||'')}</td><td>${fmt(run.metrics?.localization_error_m)} m</td><td>${escape(run.metrics?.moves??'—')}</td><td>${fmt(run.metrics?.path_length_m)} m</td></tr>`).join('')}</tbody></table></div><p class="caption">Un scénario ne prouve pas qu’une méthode est meilleure. Les métriques sont entièrement simulées.</p>`:''}${!simulated&&demo.characterization?`<p>Capture historique : ${time(demo.capture?.captured_utc)} · ${escape(demo.capture?.sample_count??'—')} échantillons originaux.</p><canvas id="replay-spectrum" role="img" aria-label="Spectre de la capture historique réelle"></canvas><div class="table-scroll"><table><thead><tr><th>Détecteur</th><th>Événements</th><th>Trames actives</th></tr></thead><tbody>${Object.entries(demo.characterization.methods||{}).map(([key,run])=>`<tr><td>${escape({energy:'Seuil énergétique',adaptive_reference_window:'Seuil adaptatif',robust_temporal:'Statistique temporelle'}[key]||key)}</td><td>${escape(run.event_count??'—')}</td><td>${escape(run.active_frames??'—')}</td></tr>`).join('')}</tbody></table></div><p class="caption">Même I/Q pour les trois détecteurs. Pas de vérité terrain de protocole : aucune précision de classification calculée.</p>`:''}<p class="caption">${(demo.limitations||[]).map(escape).join(' ')}</p></div>`;if(!simulated&&$('replay-spectrum'))draw($('replay-spectrum'),demo.spectrum?.power_relative_db,demo.spectrum?.frequency_hz);} 
  function renderHealth(){
    const target=$('dashboard-health');
    if(!connected||!health){target.innerHTML='<dt>État</dt><dd>Diagnostic actuel indisponible</dd>';return;}
    const {b200mini:b,pluto:p,antenna:a,native:n}=health;
    const rf=b.settings||{};
    const rows=[
      ['B200mini · inventaire USB',`${b.status} · ${b.usb?.status||'UNKNOWN'}${b.usb_mode?' · '+b.usb_mode:''}`],
      ['Numéro de série · UHD',`${b.serial||'—'} · ${b.uhd_version||'—'}`],
      ['Réglages de la dernière capture sur cette connexion',rf.antenna_port?`${rf.antenna_port} · ${fmt(rf.frequency_hz/1e6,3)} MHz · ${fmt(rf.gain_db)} dB · ${fmt(rf.sample_rate_sps/1e6,2)} Méch/s`:'Aucune capture vérifiée sur cette connexion'],
      ['Dernière preuve B200mini',captureDate(b.last_capture_utc)+(finite(b.age_s)?' · '+fmt(b.age_s,0)+' s':'')],
      ['Échantillons · bande analysée',finite(b.sample_count)?fmt(b.sample_count,0)+' · '+(finite(b.analyzed_bandwidth_hz)?fmt(b.analyzed_bandwidth_hz/1e6,3)+' MHz':'bande inconnue'):'—'],
      ['Saturation · continuité',b.clipping_detected==null?'Non vérifié':(b.clipping_detected?'Saturé':'Sans saturation détectée')+' · '+(b.continuity_verified?'continue dans le tampon':'continuité non confirmée')],
      ['Dernière lacune',finite(b.gap_s)?fmt(b.gap_s*1000,1)+' ms':'—'],
      ['Firmware / version FPGA', 'Versions non relevées'],
      ['Travailleur UHD',b.running?'Opération en cours':'Arrêté'],
      ['Dernière erreur UHD',b.last_error||'—'],
      ['PlutoSDR · inventaire',p.usb?.status||'UNKNOWN'],
      ['PlutoSDR · dernière preuve',captureDate(p.last_capture_utc)],
      ['Antenne déclarée',`${a.id||'—'} · ${a.status}`],
      ['Wi-Fi natif',`${n.wifi.status} · cache`],
      ['Bluetooth natif',n.bluetooth.status],
      ['Position du récepteur',`${n.positioning.status} · ${n.positioning.source_mode}`],
    ];
    target.innerHTML=rows.map(([name,value])=>`<dt>${escape(name)}</dt><dd>${escape(value)}</dd>`).join('');
  }
  function renderReferenceEvidence(){
    const target=$('b200-reference-results');
    const proof=connected&&health?.b200_reference;
    if(proof?.mode!=='REPLAY'||proof.iq_origin!=='REAL'){
      target.textContent='Aucun résultat expérimental archivé disponible.';
      return;
    }
    const {ble, ai, wifi}=proof;
    const download=(receipt,label)=>typeof receipt==='string'?
      `<a href="/api/download?path=${encodeURIComponent(receipt)}">${escape(label)}</a>`:'';
    const rows=[
      ble&&`<p>Balise BLE du laboratoire · ${fmt(ble.packets,0)} annonces au CRC vérifié sur ${fmt(ble.windows,0)} fenêtres ON/OFF. Connexion et sauts de fréquence indéterminés. ${download(ble.receipt,'Résultats BLE')}</p>`,
      wifi&&`<p>GNU Radio · essais jusqu’à ${fmt(wifi.max_rate_sps/1e6,0)} Méch/s, bande Wi-Fi complète indéterminée. ${download(wifi.receipt,'Résultats Wi-Fi')}</p>`,
      ai&&`<p>${escape(ai.model)} · ${fmt(ai.tiles,0)} extraits à ${fmt(ai.sample_rate_sps/1e6,0)} Méch/s · ${fmt(ai.median_wall_s,2)} s par extrait (médiane). Validation de précision terrain en attente. ${download(ai.receipt,'Comparaison IA et DSP')}</p>`
    ];
    target.innerHTML='<span class="badge">REPLAY · I/Q RÉELS</span>'+
      `<p class="caption">Analyse archivée le ${escape(captureDate(proof.created_utc))}.</p>`+rows.filter(Boolean).join('');
  }
  function renderInstruments(){
    const available=connected&&health;
    const b=available?.b200mini||{},a=available?.antenna||{},n=available?.native||{};
    const selected=lab.active_receiver==='b200mini';
    const signal=signalObservation(lab,connected);
    const setup=selected?b.settings||{}:signal.capture.settings||{};
    const live=selected?b.recent_measurement&&b.running:signal.recent&&lab.radio?.running;
    const model=lab.b200mini_observation?.analysis?.rf_model;
    const replayAI=available?.b200_reference?.mode==='REPLAY'&&available.b200_reference.ai;
    const liveAI=available?.live_torchsig?.status==='LIVE';
    const aiDetail=liveAI?'TorchSig MPS · B200mini en direct à 10 Méch/s · précision non validée':
      selected&&model?.reason_codes?.includes('REFERENCE_DOMAIN_SAMPLE_RATE_MISMATCH')?
      (replayAI?'TorchSig · REPLAY à 10 Méch/s · live incompatible':'TorchSig s’abstient · débit incompatible'):
      replayAI?'TorchSig · REPLAY sur I/Q réels':
      'Aucune inférence live attestée sur ce flux';
    const summaries=[
      ['SDR',selected?(b.display_status||moduleInfo(lab,'sdr').note):moduleInfo(lab,'sdr').note,
        setup.antenna_port?[setup.antenna_port,fmt(setup.frequency_hz/1e6,3)+' MHz',fmt(setup.sample_rate_sps/1e6,2)+' Méch/s',b.usb_mode].filter(Boolean).join(' · '):'Réglages en attente',live],
      ['Antenne',a.label||a.id||'Profil inconnu',
        a.confirmed_by_operator?'Branchement confirmé'+(a.calibrated?' · caractérisation consignée':' · calibration à vérifier'):'Branchement à confirmer',a.confirmed_by_operator],
      ['Wi-Fi',n.wifi?.status==='OBSERVED'?'Cache disponible':moduleInfo(lab,'wifi').note,
        'Cache macOS · fraîcheur du point d’accès inconnue',false],
      ['Bluetooth',moduleInfo(lab,'bluetooth').note,
        n.bluetooth?.status==='OBSERVED'?'Annonce reçue · état connecté indéterminé':'État de connexion indéterminé',moduleInfo(lab,'bluetooth').recent],
      ['Position',n.positioning?.status==='FIX'?'Position disponible':n.positioning?.source_mode==='UNKNOWN'||!n.positioning?'Position indéterminée':n.positioning.status,
        n.positioning?.source_mode&&n.positioning.source_mode!=='UNKNOWN'?(n.positioning.source_mode==='LOCAL_SYSTEM'?'Localisation macOS':n.positioning.source_mode)+' · '+(finite(n.positioning.age_s)?fmt(n.positioning.age_s,0)+' s':'âge inconnu'):'Plan local sans coordonnées',false],
      ['IA',registry?registry.filter(item=>item.weights_installed===true).length+' modèle(s) installé(s)':'Registre en attente',
        aiDetail,liveAI],
    ];
    const icons=['◉','⌁','≋','ᛒ','⌖','◇'];
    $('sensor-strip').innerHTML=summaries.map(([name,value,detail,valid],i)=>`<article class="control-sensor ${valid?'is-valid':''}"><h2><span aria-hidden="true">${icons[i]}</span>${name}</h2><strong>${escape(connected?value:'Indisponible')}</strong><small>${escape(connected?detail:'Serveur hors ligne')}</small></article>`).join('');
  }
  function render(){const m=model(lab);
    const {capture:signal,controlled,recent,b200mini}=signalObservation(lab,connected),rf=signal.settings||{};
    $('provenance').textContent='REAL';
    $('control-capture-time').textContent=signal.captured_utc?(recent?'Dernier relevé · ':'Archive · ')+captureDate(signal.captured_utc):'Aucun relevé';$('provenance').className='badge '+(recent?'valid':'');
    const auto=lab.active_receiver==='b200mini'&&lab.b200mini_observation?.running===true;
    $('overall-state').textContent=auto?'Balayage SDR B200mini et observations natives':m.fresh?'Réception et analyse en cours':m.radio.running?'Récepteur en attente ou indisponible':m.monitoringActive?'Observations Wi-Fi et Bluetooth en cours':'Recherche arrêtée';$('live-dot').classList.toggle('active',connected&&(m.monitoringActive||auto));
    renderInstruments();
    $('mission-plan').innerHTML=localPlan(m.groups,null,null);
    $('plan-mode').textContent='Repère local · mètres';$('home-direction').textContent=m.suggestion?m.command:'Non disponible';$('home-distance').textContent='Inconnue';$('location-limit').textContent='Points affichés = positions déclarées du récepteur. Zone de la source non déterminée.';
    const events=(b200mini?signal.temporal?.events:signal.candidates)||[];
    const last=events.at(-1);
    $('event-count').textContent=recent?String(events.length):'—';
    $('last-candidate').textContent=recent&&last?fmt(last.center_hz/1e6,3)+' MHz':'—';
    $('activity-time').textContent=signal.captured_utc?(recent?'Relevé ':'Archive SDR · ')+time(signal.captured_utc):'Aucun relevé SDR';
    const native=lab.field?.modules||{};
    const nativeNotes=[];
    if(native.bluetooth?.status==='OBSERVED')nativeNotes.push(`${native.bluetooth.count||0} émetteurs BLE observés`);
    if(native.wifi?.status==='OBSERVED')nativeNotes.push(`${native.wifi.count||0} points d’accès Wi-Fi en cache`);
    $('native-activity').textContent=connected?nativeNotes.join(' · '):'';
    $('signal-status').textContent=controlled?(recent?'Capture réelle récente':'Capture réelle historique'):recent?'Mesure réelle':'Historique / indisponible';
    $('signal-status').className='badge '+(recent?'valid':'warning');
    $('signal-time').textContent=captureDate(signal.captured_utc)+(b200mini?' · USRP B200mini · RX2':signal.transport?' · IIO '+signal.transport:'');
    $('radio-settings').innerHTML=`<dt>Fréquence centrale</dt><dd>${fmt(rf.frequency_hz/1e6,3)} MHz</dd><dt>Échantillonnage</dt><dd>${fmt(rf.sample_rate_sps/1e6,2)} Méch/s</dd><dt>${b200mini?"Filtre analogique déclaré":"Filtre RF"}</dt><dd>${fmt(rf.rf_bandwidth_hz/1e6,2)} MHz</dd><dt>Gain relu</dt><dd>${fmt(rf.gain_db)} dB · ${escape(rf.gain_mode||'—')}</dd><dt>Échantillons</dt><dd>${fmt(signal.sample_count,0)}</dd><dt>Durée nominale</dt><dd>${fmt(signal.nominal_duration_s*1000,3)} ms</dd><dt>Plancher de bruit relatif au pic</dt><dd>${fmt(signal.noise_floor_relative_db)} dB</dd><dt>Qualité</dt><dd>${signal.quality?.clipping_detected?'Saturation détectée':signal.quality?.clipping_detected===false?'Pas de saturation détectée':'Non établie'}</dd>`;
    $('signal-events').innerHTML=eventTable(events,recent);
    $('signal-temporal').textContent=controlled&&!recent?'Relevé historique · consulter son reçu de capture.':'';
    renderReceiverControls();
    renderBleLab();
    const devices=lab.protocols?.devices||[];$('wifi-observations').innerHTML=observations(devices,'WIFI_ACCESS_POINT',moduleInfo(lab,'wifi').recent);$('ble-observations').innerHTML=observations(devices,'BLE_ADVERTISER',moduleInfo(lab,'bluetooth').recent);$('bt-connection').textContent=lab.bluetooth_state?.label||'État de connexion non déterminé.';
    $('direction-command').textContent=m.command;$('direction-symbol').textContent=m.symbol;$('direction-reason').textContent=m.reason;$('direction-command').closest('.card').className='card navigation-card '+(m.suggestion?'valid':m.lost?'lost':'');$('tracking-state').textContent=m.suggestion?'Conseil expérimental':m.source?'Source déclarée contrôlée':'Source non attribuée';$('tracking-state').className='badge '+(m.suggestion?'valid':'warning');$('power-change').textContent=m.fresh&&finite(m.change)?`${m.change>=0?'+':''}${fmt(m.change)} dB`:'—';$('point-count').textContent=String(m.ready.length);$('route-plan').innerHTML=localPlan(m.groups,pose,null);$('collection').textContent=m.pending?`${m.collection.collected_captures||0} / 3 nouvelles acquisitions reçues`:'Une mesure utilise trois nouvelles captures, à orientation fixe.';
    $('diagnostics').textContent=`SDR : ${moduleInfo(lab,'sdr').note}. ${(b200mini?lab.b200mini_observation?.window_count:m.radio.completed_captures)||0} acquisitions dans cette session. Dernière acquisition : ${time(signal.captured_utc)}. Captures intermittentes ; continuité radio non vérifiée.`;$('antennas').innerHTML=(lab.antennas||[]).map(a=>`<div class="antenna-row"><strong>${escape(a.label)}</strong><p>${escape(a.notes)}</p><span class="badge warning">${a.calibrated?'Calibration consignée':'Non caractérisée'}</span></div>`).join('');$('lab-bt-state').textContent=lab.bluetooth_state?.label||'Inconnu';
    if(m.guidance.session&&!loadedSession){const f=$('guidance-form'),s=m.guidance.session;f.elements.frequency.value=s.frequency_hz/1e6;f.elements.bandwidth.value=s.bandwidth_hz/1e6;f.elements.antenna.value=s.antenna_label;f.elements.source.value=s.source_label;f.elements.controlled.checked=s.controlled_source===true;loadedSession=true;}
    renderHealth();renderReferenceEvidence();renderDemo();renderReport();controls();root.RescueLab?.update({connected,lab,demoMode:demo?.mode||null});root.RescueGuide?.update({connected,lab});root.RescueSearchMap?.update({connected});if(!$('signals').hidden)drawSignals();if($('legacy-activity').open)drawActivity();
  }
  async function poll(){if(destroyed||document.hidden)return;controller?.abort();controller=new AbortController();try{let r=await fetch(endpoint,{signal:controller.signal,cache:'no-store'});if(r.status===404&&endpoint!=='/api/lab'){endpoint='/api/lab';r=await fetch(endpoint,{signal:controller.signal,cache:'no-store'});}if(!r.ok)throw new Error('Connexion impossible');const result=await r.json();lab=result.lab||result;health=result.health||null;connected=true;if(result.report?.mode==='REAL')lastReport=result.report;const m=model(lab);if(m.fresh&&m.latest.capture_id!==lastCapture&&finite(m.latest.power_relative_db)){lastCapture=m.latest.capture_id;history.push({power_db:m.latest.power_relative_db,captured_utc:m.latest.captured_utc});history=history.slice(-80);}notify(m.radio.last_error?'Réception SDR interrompue. Les autres capteurs restent indépendants.':lab.active_receiver==='b200mini'&&lab.b200mini_observation?.running===true?'B200mini · balayage réel par fenêtres.':m.fresh?'Acquisitions réelles · aucune personne identifiée':m.monitoringActive&&!m.radio.running?(lab.monitoring?.native_only?'Wi-Fi et Bluetooth natifs · acquisition SDR désactivée.':'Wi-Fi et Bluetooth natifs · acquisition SDR sur demande dans Signaux.'):'En attente de mesures SDR exploitables.',m.radio.last_error?'error':'');render();}catch(e){if(e.name!=='AbortError'){connected=false;lab={...lab,radio:{...lab.radio,stale:true},field:{...lab.field,modules:{...lab.field?.modules,bluetooth:{status:'STALE'},wifi:{status:'STALE'}}}};render();notify('Connexion au serveur interrompue. Les anciens relevés ne sont plus considérés comme actuels.','error');}}}
  document.querySelectorAll('[data-open]').forEach(b=>b.onclick=()=>{goToSection(b.dataset.open);});
  for(const [id,operation] of [['pluto-diagnose','diagnose'],['pluto-capture','capture'],['pluto-cancel','stop']]){
    $(id).onclick=action(()=>request('/api/pluto/controlled',{action:operation}));
  }
  for(const receiver of ['pluto','b200mini']){
    $('receiver-'+receiver).onclick=radioAction(()=>request('/api/sdr/receiver',{receiver}));
  }
  for(const [id,operation] of [['b200mini-diagnose','diagnose'],['b200mini-cancel','stop']]){
    $(id).onclick=radioAction(()=>request('/api/b200mini/controlled',{action:operation}));
  }
  $('b200mini-observation-preference').onclick=radioAction(()=>request('/api/b200mini/observation',{
    action:lab.b200mini_observation?.enabled===true?'disable':'enable'
  }));
  $('b200mini-observation-pause').onclick=radioAction(()=>request('/api/b200mini/observation',{
    action:$('b200mini-observation-pause').dataset.operation
  }));
  $('ble-lab-consent').onchange=renderBleLab;
  $('ble-lab-scan').onclick=async()=>{
    const consent=$('ble-lab-consent');
    if(consent.disabled||!consent.checked)return;
    consent.checked=false;
    bleLabScanning=true;
    bleLabError='';
    renderBleLab();
    try{
      const response=await fetch('/api/sensors/ble-lab',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({consent:true})});
      const result=await response.json();
      if(!response.ok)throw new Error(result.error||'Opération refusée.');
      lab={...lab,ble_lab:{...lab.ble_lab,...(result.ble_lab||result)}};
      await poll();
    }catch(error){bleLabError='Scan BLE interrompu · '+String(error.message||'résultat indisponible').slice(0,250);}
    finally{bleLabScanning=false;renderBleLab();}
  };
  $('b200mini-capture-form').onsubmit=radioAction(()=>{
    const form=new FormData($('b200mini-capture-form'));
    return request('/api/b200mini/controlled',{action:'capture',frequency_hz:Number(form.get('frequency'))*1e6,
      gain_db:Number(form.get('gain')),sample_rate_sps:Number(form.get('rate'))*1e6});
  });
  async function loadModelRegistry(){
    const body=$('model-registry-body'),button=$('model-registry-refresh');
    button.disabled=true;
    body.textContent='Lecture des preuves…';
    try{
      const response=await fetch('/api/lab/model-status',{cache:'no-store'});
      if(!response.ok)throw Error('Registre indisponible');
      const {models}=await response.json();
      registry=models;
      renderInstruments();
      body.innerHTML=models.map(entry=>`<div class="antenna-row"><strong>${escape(entry.name)} · ${escape(entry.version)}</strong>
        <p>${escape(entry.status)} · ${escape(entry.mode)} · licence ${escape(entry.license)}</p>
        <p>${escape(entry.input)} · ${escape(entry.hardware)}</p>
        <p>Poids installés ${entry.weights_installed?'oui':'non'} · dernière durée ${finite(entry.runtime_s)?fmt(entry.runtime_s,2)+' s':'inconnue'}</p>
        <p>${(entry.limits||[]).map(escape).join(' ')}</p>
        ${entry.metrics?`<pre>${escape(JSON.stringify(entry.metrics,null,2))}</pre>`:''}</div>`).join('');
    }catch(error){registry=null;renderInstruments();body.textContent='Registre indisponible. Aucun résultat actuel vérifiable.';}
    finally{button.disabled=false;}
  }
  $('model-registry').addEventListener('toggle',event=>{if(event.currentTarget.open&&!$('model-registry-body').textContent)loadModelRegistry();});
  $('model-registry-refresh').onclick=loadModelRegistry;
  loadModelRegistry();
  $('control-pause').onclick=action(()=>request('/api/b200mini/observation',{
    action:lab.b200mini_observation?.running?'pause':'resume'
  }));
  $('start').onclick=action(()=>request('/api/monitor/start',{}));$('stop').onclick=action(()=>request('/api/monitor/stop',{}));
  async function createReport(){const result=await request('/api/rescue-os/report',{mode:'REAL'});renderReport(result);notify('Rapport généré. Les liens apparaissent sur l’accueil.');$('report-links').scrollIntoView({block:'nearest'});}
  $('report').onclick=action(createReport);$('lab-report').onclick=action(async()=>{if(!demo){await createReport();return;} demo.report=await request('/api/rescue-os/report',{mode:demo.mode});renderDemo();});
  $('guidance-form').onsubmit=action(async()=>{const f=new FormData($('guidance-form'));await request('/api/pluto/guidance/configure',{frequency_hz:Number(f.get('frequency'))*1e6,bandwidth_hz:Number(f.get('bandwidth'))*1e6,antenna_label:f.get('antenna'),source_label:f.get('source'),controlled_source:f.get('controlled')==='on'});loadedSession=true;goToSection('locate');});
  $('measure').onclick=action(()=>request('/api/pluto/guidance/point',{...pose,heading_deg:Number($('heading').value)}));$('cancel').onclick=action(()=>request('/api/pluto/guidance/cancel',{}));document.querySelectorAll('[data-move]').forEach(b=>b.onclick=()=>{if(posting||model(lab).pending)return;pose=move(pose,b.dataset.move,Number($('step').value),Number($('heading').value));render();});
  async function runDemo(mode){const result=await request('/api/rescue-os/demo',{mode});demo=result;render();goToSection('lab');}
  $('simulate').onclick=action(()=>runDemo('SIMULATED'));$('replay').onclick=action(()=>runDemo('REPLAY'));$('return-live').onclick=()=>{demo=null;render();};
  root.addEventListener('resize',()=>{if(!$('signals').hidden)drawSignals();if($('legacy-activity').open)drawActivity();});document.addEventListener('visibilitychange',()=>document.hidden?controller?.abort():poll());root.addEventListener('pagehide',()=>{destroyed=true;controller?.abort();clearInterval(timer);});
  $('legacy-activity').addEventListener('toggle',()=>{if($('legacy-activity').open)drawActivity();});
  controls();render();poll();timer=setInterval(poll,2000);
})(globalThis);

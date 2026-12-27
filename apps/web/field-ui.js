/* Mission and demonstration have independent state. Demo never calls the API. */
(function (global) {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const finite = value => typeof value === 'number' && Number.isFinite(value);
  const format = (value, decimals=0) => finite(value) ? value.toLocaleString('fr-FR',{maximumFractionDigits:decimals}) : '—';
  const duration = 90;
  let view=null, demoProgress=0, playing=false, frame=null, lastTick=null, lastPaint=0;
  let bearingNoiseDeg=6, prepared=false, lastSnapshot=null;
  const labels={survey:'Parcours du secteur',signal:'Indices radio',convergence:'Zone à inspecter',inspection:'Vérification visuelle',confirmed:'Personne fictive confirmée'};
  function switcher(isDemo) {
    return `<div class="mission-switch"><div class="mode-tabs" aria-label="Choisir le mode"><a href="#mission" class="${!isDemo?'selected':''}" ${!isDemo?'aria-current="page"':''}>Mission réelle</a><a href="#demo" class="${isDemo?'selected':''}" ${isDemo?'aria-current="page"':''}>Démonstration</a></div><span class="mission-caption">La radio guide l’inspection. Le terrain confirme.</span></div>`;
  }
  function mapPanel(isDemo) {
    return `<section class="map-panel" aria-label="${isDemo?'Carte du scénario fictif':'Carte des positions reçues'}"><div class="map-heading"><div><h2>${isDemo?'Secteur du Bois du Levant':'Carte de la mission'}</h2><p id="field-map-caption">${isDemo?'Terrain inventé pour illustrer le scénario de secours':'Repère métrique local · en attente de positions'}</p></div><span class="chip">${isDemo?'Scénario fictif':'Données reçues'}</span></div>${isDemo?demoControls():''}<div id="field-map" class="field-map" role="region" aria-label="${isDemo?'Carte interactive du terrain fictif':'Carte interactive en repère local'}"></div><div class="map-bottom"><div class="map-key"><span><i></i>${isDemo?'Drone simulé':'Capteur'}</span><span><i class="key-zone"></i>Zone radio</span>${isDemo?'<span><i class="key-person"></i>Confirmation fictive</span>':''}</div><span>Coordonnées locales en mètres</span></div></section>`;
  }
  function demoControls() {
    return `<div class="demo-controller"><div class="demo-buttons"><button id="demo-play" class="button" type="button">Lancer le scénario</button><button id="demo-next" class="button secondary" type="button">Étape suivante</button><button id="demo-reset" class="button secondary small" type="button">Recommencer</button></div><div id="demo-sectors" class="demo-sectors" aria-label="Secteurs du scénario"></div><p id="demo-sector-mode" class="demo-sector-mode"></p><div class="demo-timeline"><label for="demo-progress">Avancement</label><input id="demo-progress" type="range" min="0" max="1000" step="1" value="${Math.round(demoProgress*1000)}" aria-label="Parcourir le scénario de démonstration"><output id="demo-time" class="demo-time" for="demo-progress">0 / 90 s</output></div></div>`;
  }
  function liveReceptionPanel() {
    return `<section class="live-reception" aria-labelledby="live-reception-title"><div class="live-reception-heading"><div><h2 id="live-reception-title">Ce que reçoit le matériel maintenant</h2><p>Les fenêtres SDR et les annonces Bluetooth sont deux observations différentes. Elles ne sont pas additionnées pour compter des appareils.</p></div><a href="#monitor">Voir le spectre et les diagnostics</a></div><div class="live-reception-grid"><div><h3>USRP · antenne RX2</h3><p id="real-channel-summary">En attente des mesures.</p><div class="live-table-wrap"><table><thead><tr><th>Centre</th><th>Âge</th><th>RMS relatif</th><th>Candidats (≤ 16)</th><th>Qualité RX</th></tr></thead><tbody id="real-channel-rows"></tbody></table></div><small>Tranches étroites écoutées successivement. Un événement énergétique ne prouve ni un téléphone ni un protocole.</small></div><div><h3>Bluetooth du Mac</h3><p id="real-native-status">En attente du capteur natif.</p><div id="real-native-observations"></div><small>Le niveau reçu n’est pas une distance calibrée. Le nom de ton téléphone et sa présence à proximité ne suffisent pas à attribuer une annonce.</small></div></div></section>`;
  }
  function renderReal(extra='') { return `${global.DoramSearch?.render()||''}<details class="mission-expert-tools"><summary>Mesures et outils avancés</summary>${renderRealAdvanced()}${extra}</details>`; }
  function renderRealAdvanced() {
    return `${switcher(false)}${global.DoramBLE?.render()||''}${global.DoramRanging?.render()||''}${liveReceptionPanel()}<div class="field-layout">${mapPanel(false)}<aside class="field-aside"><section class="mission-summary"><h2>Situation de recherche</h2><p class="mission-result" id="real-result">En attente du capteur</p><p id="real-result-copy">Les mesures radio restent distinctes de la position d’une source.</p><div id="real-status-note"></div><button id="monitor-toggle" class="button secondary small" type="button" disabled>Écoute en cours…</button></section><section class="mission-summary"><h2>Ce que l’on sait</h2><ol class="field-stages"><li id="real-stage-rf"><strong>Écouter les émissions</strong><span id="real-rf-label">Réception en attente</span></li><li id="real-stage-position"><strong>Replacer les observations</strong><span id="real-position-label">Position du capteur non reçue</span></li><li id="real-stage-zone"><strong>Définir une zone à inspecter</strong><span id="real-zone-label">Aucun relèvement exploitable reçu</span></li><li><strong>Vérifier une présence</strong><span>Une observation indépendante est nécessaire</span></li></ol></section><div class="field-guide"><a href="#rescue">Ouvrir la carte géographique et l’accès des secours</a><br>Vous découvrez le projet ? <a href="#demo">Suivre le scénario de secours</a> ou <a href="#science">comprendre les calculs</a>.</div></aside></div><div class="mission-readouts"><div class="mission-readout"><span>Écoute SDR</span><strong id="real-window-count">—</strong><small>Fenêtres reçues depuis le démarrage, pas un nombre d’appareils.</small></div><div class="mission-readout"><span>Observations Bluetooth natives</span><strong id="real-ble-count">—</strong><small>Annonceurs observés, sans identification de téléphone.</small></div><div class="mission-readout"><span>Personnes et distance</span><strong>Non déterminées</strong><small>L’énergie radio seule ne donne ni présence humaine ni distance.</small></div></div>`;
  }
  function renderDemo() {
    return `<div class="demo-workspace"><div class="demo-intro"><div><span class="provenance simulated">Démo · scénario entièrement simulé</span><h2>Du premier signal à l’équipe au sol</h2><p>Les mesures sont fictives. La position et l’ellipse sont calculées à partir de ces mesures, à chaque étape.</p></div><a href="#mission">Revenir à la mission réelle</a></div>
    <ol class="demo-journey" aria-label="Progression de la recherche"><li id="demo-step-explore"><strong>Explorer</strong><span>Le drone reçoit des indices.</span></li><li id="demo-step-calculate"><strong>Calculer la zone</strong><span>Plusieurs directions sont croisées.</span></li><li id="demo-step-confirm"><strong>Vérifier la présence</strong><span>Une inspection indépendante confirme.</span></li><li id="demo-step-rescue"><strong>Guider les secours</strong><span>L’équipe au sol reçoit le dossier.</span></li></ol>
    <div class="demo-main-grid"><div class="demo-map-column">${mapPanel(true)}<div class="demo-assumptions"><strong>Hypothèses de la simulation :</strong> les directions concernent une même source et proviennent d’un capteur directionnel étalonné. L’antenne SDR actuelle ne fournit pas, à elle seule, ces directions.</div></div>
    <aside class="demo-computation-column"><section class="demo-current-state"><span class="demo-current-label">Situation</span><h2 id="demo-title">Le drone explore</h2><p id="demo-description"></p><div id="demo-confirmation"></div><button id="demo-confirm" class="button full" type="button" disabled>Voir la confirmation visuelle simulée</button></section>
    <section class="demo-calculation-card" aria-label="Calcul de localisation"><div class="demo-calculation-head"><h2>Calcul de la zone</h2><span id="demo-event-count">0 mesures</span></div><div id="demo-calculation" aria-live="polite"></div><div class="demo-noise-control"><label for="demo-noise">Incertitude des directions <output id="demo-noise-output" for="demo-noise">${bearingNoiseDeg}°</output></label><input id="demo-noise" type="range" min="3" max="15" step="1" value="${bearingNoiseDeg}"><small>Modifiez ce réglage : les directions, le résultat et l’ellipse sont recalculés.</small></div></section></aside></div>
    <section class="demo-measurements"><h2>Les mesures qui entrent dans le calcul</h2><p>Angles simulés depuis le nord, dans le sens horaire. Les coordonnées sont celles du récepteur.</p><div class="demo-table-wrap"><table><thead><tr><th>Mesure</th><th>Temps</th><th>x récepteur</th><th>y récepteur</th><th>Direction θ</th><th>Incertitude σ</th><th>Résidu</th></tr></thead><tbody id="demo-observations"></tbody></table></div></section>
    <section class="demo-handoff" aria-labelledby="demo-handoff-heading"><div class="demo-handoff-intro"><div><h2 id="demo-handoff-heading">Et ensuite, pour les secours ?</h2><p id="demo-handoff-status">Une zone radio doit d’abord être inspectée. Aucune personne n’est encore confirmée.</p></div><button id="demo-prepare" class="button" type="button" disabled>Préparer l’accès des secours (démo)</button></div><div id="demo-handoff-panel" hidden></div></section>
    <details class="demo-journal"><summary>Journal et hypothèses du scénario</summary><ol class="demo-log" id="demo-log"></ol><p>La confirmation visuelle simulée est distincte du calcul radio. Aucun ordre n’est envoyé au drone, aucune alerte n’est transmise et aucune mesure de mission réelle n’est modifiée.</p></details></div>`;
  }
  function text(id,value) {const el=$(id);if(el)el.textContent=value;}
  function updateReal(input={}) {
    if(view!=='mission')return;
    const raw=input.monitor||{},m=raw.monitor||raw, mission=input.mission||{};
    const channels=Array.isArray(m.channels)?m.channels:[];
    const poses=(mission.poses||[]).filter(p=>p.mode==='REAL'&&finite(p.x_m)&&finite(p.y_m));
    const zones=(mission.zones||[]).filter(z=>z.mode==='REAL'&&z.localization?.status==='ESTIMATED');
    const lastPose=poses.at(-1),frameId=lastPose?.frame_id||zones.at(-1)?.frame_id;
    const currentPoses=poses.filter(p=>p.frame_id===frameId),currentZones=zones.filter(z=>z.frame_id===frameId);
    const age=lastPose&&finite(lastPose.timestamp_s)?Date.now()/1000-lastPose.timestamp_s:Infinity;
    const positioned=Boolean(lastPose)&&age>=-2&&age<=5;
    const status=String(m.status||'STARTING');
    const enabled=m.enabled??m.running;
    const failed=['ERROR','ERROR_RETRYING','UNAVAILABLE','FAILED','HARDWARE_UNAVAILABLE'].includes(status);
    let receiverStatus=enabled===false?'Écoute en pause':failed?'Récepteur indisponible':status==='PAUSED_FOR_RECORDING'?'Enregistrement prioritaire':channels.length?'Écoute radio active':'Connexion au récepteur';
    const noRadio=failed&&/No devices found|Device not found/i.test(String(m.error||m.last_error||''));
    text('real-result',failed?(noRadio?'USRP non détectée':'Récepteur indisponible'):currentZones.length?'Zone radio à inspecter':!positioned?'Capteur non positionné':'Récepteur positionné');
    text('real-result-copy',failed?(noRadio?'L’USRP B200mini n’est pas détectée par le pilote. L’écoute reprendra automatiquement lorsque le matériel sera disponible.':'La réception rencontre une erreur. Les tentatives de reconnexion continuent ; aucune mesure n’est inventée.'):currentZones.length?'Une convergence a été calculée. La présence humaine reste à vérifier.':!positioned?'La réception peut fonctionner, mais aucune position récente du capteur ne permet de situer les mesures.':'Le parcours du récepteur est affiché. Aucun téléphone ni aucune personne n’a été localisé.');
    text('real-rf-label',receiverStatus);
    text('real-position-label',lastPose?`${positioned?'Position récente':age< -2?'Horloge à vérifier':'Dernière position ancienne'} · ${currentPoses.length} points reçus`:'Position du capteur non reçue');
    text('real-zone-label',currentZones.length?`${currentZones.length} zone(s) calculée(s) · présence inconnue`:'Aucune zone source localisée');
    const setting=$('monitor-toggle');if(setting){setting.disabled=!input.monitor;setting.textContent=enabled===false?'Reprendre l’écoute':'Mettre l’écoute en pause';}
    text('field-map-caption',frameId?'Repère '+frameId+' · positions du récepteur, pas des téléphones':'Repère local · aucune position reçue');
    text('real-window-count',finite(m.completed_slices)?format(m.completed_slices):channels.length?format(channels.length)+' canaux':'En attente');
    const devices=raw.protocols?.devices||[];
    const ble=devices.filter(d=>d.kind==='BLE_ADVERTISER'&&(!d.mode||d.mode==='REAL'));
    const native=raw.protocols?.sensors?.ble||{};
    const nativeLabels={ERROR:'Erreur du capteur',UNAVAILABLE:'Capteur indisponible',PERMISSION_REQUIRED:'Autorisation Bluetooth requise',OBSERVED:'Découverte Bluetooth active',STARTING:'Initialisation du capteur'};
    text('real-ble-count',ble.length?format(ble.length):native.status==='OBSERVED'?'0 annonceur observé':'Mesure indisponible');
    text('real-native-status',(nativeLabels[native.status]||'En attente du capteur Bluetooth')+(native.authorization==='AUTHORIZED'?' · autorisé par macOS':'')+'.');
    const nativeRows=$('real-native-observations');
    if(nativeRows)nativeRows.innerHTML=ble.length?`<p><strong>${format(ble.length)} annonceurs BLE observés pendant ce scan</strong></p><p>Dernier scan : ${esc(raw.protocols?.ended_utc||raw.protocols?.created_utc||'heure inconnue')}.</p><ul>${ble.filter(d=>finite(d.rssi_dbm)).sort((a,b)=>b.rssi_dbm-a.rssi_dbm).slice(0,5).map((d,i)=>`<li>Annonce ${i+1} · ${format(d.rssi_dbm)} dBm · type inconnu</li>`).join('')}</ul><p>Jusqu’à cinq niveaux les plus forts. Attribution à ton iPhone : non établie.</p>`:'<p>Aucune observation exploitable disponible pour ce cycle.</p>';
    const rows=$('real-channel-rows');
    const freshChannels=channels.filter(c=>{const t=Date.parse(c.source_ended_utc||c.source_created_utc);return c.mode==='REAL'&&Number.isFinite(t)&&Date.now()-t>=-2000&&Date.now()-t<15000;});
    if(!failed&&enabled!==false&&freshChannels.length&&!positioned&&!currentZones.length){text('real-result','Réception réelle confirmée');text('real-result-copy','Des émissions sont reçues. Leur attribution à ton téléphone, leur distance et une présence humaine restent à déterminer. La carte attend une position mesurée du récepteur.');}
    text('real-channel-summary',`${format(freshChannels.length)} tranches récentes sur ${format(channels.length)} affichées · balayage séquentiel · distances inconnues.`);
    if(rows)rows.innerHTML=channels.length?channels.map(c=>{const t=Date.parse(c.source_ended_utc||c.source_created_utc),ageS=Number.isFinite(t)?(Date.now()-t)/1000:null;const fresh=c.mode==='REAL'&&finite(ageS)&&ageS>=-2&&ageS<15;const q=c.quality||{},events=c.weak_signals?.candidates;const incidents=[q.overflow_events,q.timeouts,q.out_of_sequence_events];const known=incidents.every(v=>finite(v));return `<tr><td>${format(c.frequency_hz/1e6,1)} MHz</td><td>${finite(ageS)?ageS< -2?'Horloge à vérifier':format(Math.max(0,ageS))+' s':'Inconnu'}${!fresh?' · historique':''}</td><td>${format(c.power_dbfs_rms,1)} dBFS</td><td>${fresh&&Array.isArray(events)?format(events.length):'—'}</td><td>${known?incidents.some(v=>v>0)?'Pertes / incidents signalés':'Aucun incident rapporté':'Non renseignée'}</td></tr>`;}).join(''):'<tr><td colspan="5">Aucune fenêtre reçue pour le moment.</td></tr>';
    const statusNote=$('real-status-note');if(statusNote)statusNote.innerHTML=failed?'<p>Le diagnostic détaillé est disponible dans les outils avancés.</p>':'';
    [['real-stage-rf',channels.length>0],['real-stage-position',positioned],['real-stage-zone',currentZones.length>0]].forEach(([id,done])=>{$(id)?.classList.toggle('done',done);});
    global.DoramMap?.update({poses:currentPoses,zones:currentZones});
  }
  function calculationHTML(s) {
    const c=s.calculation||{}, count=s.observations?.length||0;
    if(c.status!=='ESTIMATED'||!c.position)return `<div class="demo-calculation-empty"><strong>${count<3?`${count} / 3 mesures minimum`:'Géométrie insuffisante'}</strong><p>${count<3?'Le logiciel attend des directions prises à des positions différentes avant de calculer une zone.':'Ces directions ne permettent pas une estimation exploitable. Aucune position n’est inventée.'}</p></div>`;
    const axes=c.ellipse_95_axes_m||[], residual=(c.residual_m||[]).filter(finite), max=residual.length?Math.max(...residual.map(Math.abs)):null;
    const matrix=c.normal_matrix, rhs=c.rhs;
    const system=Array.isArray(matrix)&&Array.isArray(rhs)?`<details class="demo-matrix"><summary>Voir les valeurs du système résolu</summary><code>${format(matrix[0][0],6)} x + ${format(matrix[0][1],6)} y = ${format(rhs[0],4)}<br>${format(matrix[1][0],6)} x + ${format(matrix[1][1],6)} y = ${format(rhs[1],4)}</code><p class="demo-model-formula">${esc(c.formula||'')}</p><p>Poids W : ${(c.weights||[]).map(v=>format(v,6)).join(' · ')}</p></details>`:'';
    return `<div class="demo-position-result"><span>Position estimée de la source</span><strong>x = ${format(c.position.x_m,1)} m<br>y = ${format(c.position.y_m,1)} m</strong></div><div class="demo-formula" role="math" aria-label="Moindres carrés pondérés">p̂ = (AᵀWA)⁻¹ AᵀWb</div><p class="demo-formula-copy">Le calcul cherche le point le plus cohérent avec les ${count} directions. Une direction plus incertaine pèse moins.</p><dl class="demo-calculation-values"><div><dt>Demi-axes de l’ellipse</dt><dd>${axes.map(v=>format(v,1)+' m').join(' / ')}</dd></div><div><dt>Plus grand écart aux directions</dt><dd>${format(max,1)} m</dd></div></dl>${system}<small>Ellipse à 95 % conditionnelle aux hypothèses du modèle. Ce n’est pas une probabilité de présence humaine ni une précision terrain validée.</small>`;
  }
  function buildDemoBrief(s) {
    const c=s?.calculation;
    if(!s?.personConfirmed||c?.status!=='ESTIMATED'||!c.position)throw new Error('Une estimation et une confirmation simulée sont requises.');
    const start={x_m:80,y_m:100,role:'GROUND_TEAM_START',mode:'SIMULATED'}, dx=c.position.x_m-start.x_m,dy=c.position.y_m-start.y_m;
    return {mode:'SIMULATED',purpose:'FICTITIOUS_RESCUE_HANDOFF_NOT_AN_OPERATIONAL_ALERT',scenario_time_s:Math.round(s.progress*duration),confirmation:{type:'SIMULATED_VISUAL_INSPECTION',persons_in_scenario:1},estimated_source:{...c.position,ellipse_95_axes_m:c.ellipse_95_axes_m,covariance_m2:c.covariance_m2},ground_team_start:start,approach:{distance_m:Math.hypot(dx,dy),bearing_deg:(Math.atan2(dx,dy)*180/Math.PI+360)%360,semantics:'STRAIGHT_LINE_NOT_A_WALKING_ROUTE',passability:'UNKNOWN'},bearings:c.bearings,source_association:'ASSUMED_CONTROLLED_SCENARIO',human_probability:null,limits:['All observations and confirmation are simulated.','Radio localization does not establish a person or number of people.','No mission data, alert or drone command is transmitted.']};
  }
  function paintDemo() {
    if(view!=='demo')return;
    const s=global.DoramMap?.demoStep(demoProgress,{bearingNoiseDeg});if(!s)return;lastSnapshot=s;
    const estimated=s.calculation?.status==='ESTIMATED';if(!s.personConfirmed||!estimated)prepared=false;
    text('demo-title',s.title);text('demo-description',s.description);
    const active=s.scanMode==='SIMULATED_ACTIVE_DISCOVERY';
    text('field-map-caption',s.sectorName?`${s.sectorName} · ${active?'découverte active simulée':'écoute simulée'} · terrain fictif`:'Terrain fictif · coordonnées locales en mètres');
    text('demo-sector-mode',active?'Sollicitation simulée · aucune émission radio ajoutée':'Écoute simulée · réception des émissions spontanées');
    const sectors=$('demo-sectors');if(sectors)sectors.innerHTML=(s.sectors||[]).map((sector,i)=>`<span class="${i===s.sectorIndex?'current':''}" ${i===s.sectorIndex?'aria-current="step"':''}>${esc(sector.name)}</span>`).join('');
    text('demo-event-count',format(s.observations.length)+' mesures');text('demo-noise-output',bearingNoiseDeg+'°');
    if($('demo-calculation'))$('demo-calculation').innerHTML=calculationHTML(s);
    if($('demo-observations'))$('demo-observations').innerHTML=s.observations.length?s.observations.map((o,i)=>`<tr><td>${i+1}</td><td>${format(o.timestamp_s,1)} s</td><td>${format(o.x_m,1)} m</td><td>${format(o.y_m,1)} m</td><td>${format(o.bearing_deg,1)}°</td><td>± ${format(o.sigma_deg,1)}°</td><td>${format(o.residual_m,1)} m</td></tr>`).join(''):'<tr><td colspan="7">Lancez le scénario : chaque observation apparaîtra ici.</td></tr>';
    text('demo-play',playing?'Mettre en pause':demoProgress>=1?'Rejouer le scénario':demoProgress>0?'Continuer':'Lancer la recherche');
    const range=$('demo-progress');if(range)range.value=Math.round(demoProgress*1000);
    text('demo-time',Math.round(demoProgress*duration)+' / '+duration+' s');
    const confirmation=$('demo-confirmation');if(confirmation)confirmation.innerHTML=s.personConfirmed?'<div class="demo-confirmation"><strong>1 personne confirmée dans le scénario</strong><span>Confirmation visuelle simulée. Le calcul radio avait seulement désigné la zone à inspecter.</span></div>':'';
    if($('demo-confirm')){$('demo-confirm').disabled=!estimated||demoProgress<.78||s.personConfirmed;$('demo-confirm').hidden=s.personConfirmed;}
    if($('demo-prepare'))$('demo-prepare').disabled=!s.personConfirmed||!estimated;
    text('demo-handoff-status',prepared?'Le dossier fictif est prêt. Il peut être consulté et exporté, sans envoi aux secours.':s.personConfirmed?'La présence est confirmée dans la simulation. Préparez maintenant les informations pour l’équipe au sol.':'Une zone radio doit d’abord être inspectée. Aucune personne n’est encore confirmée.');
    const handoff=$('demo-handoff-panel');if(handoff){handoff.hidden=!prepared;if(prepared){const brief=buildDemoBrief(s);handoff.innerHTML=`<div class="demo-handoff-data"><div><h3>Position et incertitude</h3><p>x ${format(brief.estimated_source.x_m,1)} m · y ${format(brief.estimated_source.y_m,1)} m</p><p>Demi-axes : ${brief.estimated_source.ellipse_95_axes_m.map(v=>format(v,1)+' m').join(' / ')}. Heure du scénario : ${brief.scenario_time_s} s.</p></div><div><h3>L’équipe est au sol</h3><p>Départ fictif : x 80 m · y 100 m.</p><p>Zone à ${format(brief.approach.distance_m)} m à vol d’oiseau, cap ${format(brief.approach.bearing_deg)}°. Cette ligne n’est pas un itinéraire praticable.</p></div></div><div class="demo-handoff-actions"><button id="demo-export-brief" class="button secondary" type="button">Exporter le dossier fictif JSON</button><a href="#rescue">Ouvrir la carte des secours réels</a></div><small>La carte réelle reste indépendante : aucune donnée de démonstration ne lui est transférée.</small>`;$('demo-export-brief')?.addEventListener('click',exportDemoBrief);}}
    const step=prepared?3:s.personConfirmed||demoProgress>=.78?2:estimated?1:0;
    ['demo-step-explore','demo-step-calculate','demo-step-confirm','demo-step-rescue'].forEach((id,i)=>{const el=$(id);if(el){el.classList.toggle('current',i===step);el.classList.toggle('done',i<step);if(i===step)el.setAttribute?.('aria-current','step');else el.removeAttribute?.('aria-current');}});
    const thresholds=[0,.18,.43,.78,.93], journal=$('demo-log');if(journal)journal.innerHTML=thresholds.filter(t=>t<=demoProgress).map((t,i,all)=>{const event=global.DoramMap.getDemoSnapshot(t,{bearingNoiseDeg});return `<li class="${i===all.length-1?'current':''}"><time>${Math.round(t*duration)} s · simulation</time><strong>${labels[event.phase]||event.title}</strong></li>`;}).join('');
  }
  function exportDemoBrief(){if(!lastSnapshot||!prepared)return;const brief=buildDemoBrief(lastSnapshot),url=URL.createObjectURL(new Blob([JSON.stringify(brief,null,2)],{type:'application/json'}));const link=document.createElement('a');link.href=url;link.download='DORaM_dossier_secours_SIMULATED.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
  function stop(){playing=false;lastTick=null;if(frame!==null)cancelAnimationFrame(frame);frame=null;}
  function tick(now){if(!playing||view!=='demo')return;if(lastTick!==null)demoProgress=Math.min(1,demoProgress+Math.min(now-lastTick,250)/1000/duration);lastTick=now;if(now-lastPaint>150||demoProgress>=1){lastPaint=now;paintDemo();}if(demoProgress>=1){stop();paintDemo();return;}frame=requestAnimationFrame(tick);}
  function mount(page,input={}) {
    stop();view=page;
    if(!['mission','demo'].includes(page))return;
    global.DoramMap?.mount($('field-map'),{mode:page==='demo'?'demo':'real',poses:input.mission?.poses||[],zones:input.mission?.zones||[]});
    if(page==='mission'){updateReal(input);global.DoramSearch?.mount();global.DoramBLE?.mount();global.DoramRanging?.mount();return;}
    paintDemo();
    $('demo-noise')?.addEventListener('input',e=>{stop();bearingNoiseDeg=Math.min(15,Math.max(3,Number(e.target.value)||6));prepared=false;paintDemo();});
    $('demo-confirm')?.addEventListener('click',()=>{stop();demoProgress=.93;prepared=false;paintDemo();});
    $('demo-prepare')?.addEventListener('click',()=>{if(lastSnapshot?.personConfirmed){stop();prepared=true;paintDemo();$('demo-handoff-panel')?.scrollIntoView?.({block:'nearest',behavior:'smooth'});}});
    $('demo-play')?.addEventListener('click',()=>{if(playing)stop();else{if(demoProgress>=1)demoProgress=0;playing=true;lastTick=null;frame=requestAnimationFrame(tick);}paintDemo();});
    $('demo-reset')?.addEventListener('click',()=>{stop();demoProgress=0;prepared=false;paintDemo();});
    $('demo-next')?.addEventListener('click',()=>{stop();demoProgress=[.18,.43,.78,.93,1].find(p=>p>demoProgress+.001)??1;paintDemo();});
    $('demo-progress')?.addEventListener('input',e=>{stop();demoProgress=Math.min(1,Math.max(0,Number(e.target.value)/1000));paintDemo();});
  }
  function unmount(){stop();view=null;global.DoramSearch?.unmount();global.DoramBLE?.unmount();global.DoramRanging?.unmount();global.DoramMap?.destroy();}
  global.DoramField={renderReal,renderDemo,mount,updateReal,unmount,buildDemoBrief};
})(window);

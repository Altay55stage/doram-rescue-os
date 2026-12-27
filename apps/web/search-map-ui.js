/* Automatic search overview. Map positions belong to the receiver, never invented emitters. */
(function(global){
  'use strict';
  const $=id=>document.getElementById(id);
  const finite=n=>typeof n==='number'&&Number.isFinite(n);
  const list=n=>Array.isArray(n)?n:[];
  const esc=n=>String(n??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num=(n,d=0)=>finite(n)?n.toLocaleString('fr-FR',{maximumFractionDigits:d}):'—';
  const coord=p=>p&&finite(p.latitude_deg)&&finite(p.longitude_deg)&&Math.abs(p.latitude_deg)<=89.9&&Math.abs(p.longitude_deg)<=180;
  const latlng=p=>[p.latitude_deg,p.longitude_deg];
  const date=s=>{const d=new Date(s);return Number.isFinite(d.getTime())?d.toLocaleTimeString('fr-FR',{hour:'2-digit',minute:'2-digit',second:'2-digit'}):'Heure inconnue';};
  let current=null;

  // A chosen inspection margin is an operational instruction, never an RF range estimate.
  function exploration(zone={},margin=50){
    const accuracy=zone.position_accuracy_m;
    if(!coord(zone)||!finite(accuracy)||accuracy<0||accuracy>10000||![25,50,100,250].includes(margin))return null;
    const ble=finite(zone.ble_packets)&&zone.ble_packets>0;
    const rf=finite(zone.rf_candidates)&&zone.rf_candidates>0;
    if(!ble&&!rf)return null;
    return {radius_m:accuracy+margin,margin_m:margin,accuracy_m:accuracy,
      priority:ble?'Annonce Bluetooth validée':'Indice radio à confirmer',
      semantics:'OPERATOR_INSPECTION_MARGIN_PLUS_RECEIVER_UNCERTAINTY_NOT_EMITTER_LOCATION'};
  }
  function filteredZones(zones,filter='explore'){
    return list(zones).filter(z=>coord(z)&&z.kind==='RECEPTION_LOCATION_NOT_EMITTER')
      .filter(z=>filter==='ble'?finite(z.ble_packets)&&z.ble_packets>0:filter==='rf'?finite(z.rf_candidates)&&z.rf_candidates>0:filter==='reception'||finite(z.ble_packets)&&z.ble_packets>0||finite(z.rf_candidates)&&z.rf_candidates>0);
  }
  function explorationPopup(zone,margin){
    const area=exploration(zone,margin);if(!area)return renderZonePopup(zone);
    return `<div class="search-popup"><strong>Secteur de reconnaissance proposé</strong><p>${esc(area.priority)}. Dernier relevé : ${esc(date(zone.last_seen_utc))}.</p><p>Rayon de travail : ${num(area.radius_m)} m = marge choisie de ${num(area.margin_m)} m + incertitude du capteur de ${num(area.accuracy_m)} m.</p><p>Ce périmètre aide à organiser une vérification sur le terrain. La portée radio et la position des émetteurs restent inconnues ; une personne peut aussi se trouver hors de ce cercle.</p><p>${num(zone.ble_packets)} paquets BLE validés · ${num(zone.rf_candidates)} indices RF.</p></div>`;
  }

  function render(){return `<section class="search-console" aria-label="Recherche radio automatique"><div class="search-command"><div><span class="search-state-light" id="search-state-light"></span><strong id="search-state">Connexion à la réception…</strong><p id="search-state-copy">La station reçoit et analyse les observations automatiquement.</p></div><button class="button secondary" id="search-toggle" disabled>État de l’écoute…</button></div><div class="search-layout"><section class="search-map-shell" aria-label="Carte des lieux de réception"><div class="search-map-toolbar"><div><h2>Carte de recherche</h2><p id="search-map-caption">Position du récepteur manquante</p></div><button class="button secondary small" id="search-recenter">Recentrer</button></div><div class="search-map-tools"><label>Afficher<select id="search-layer-filter"><option value="explore">Zones à explorer</option><option value="ble">Bluetooth validé</option><option value="rf">Indices d’énergie RF</option><option value="reception">Positions de réception</option></select></label><label>Marge de reconnaissance<select id="search-inspection-margin"><option value="25">25 m</option><option value="50" selected>50 m</option><option value="100">100 m</option><option value="250">250 m</option></select></label><button id="search-follow-current" class="button secondary small" type="button">Suivre la position actuelle</button></div><p id="search-position-status" class="search-position-status" role="status">Recherche de la position du capteur…</p><div id="search-map" class="search-map" role="region" aria-label="Carte OpenStreetMap des positions du récepteur et des lieux de réception"></div><div id="search-location-prompt" class="search-location-prompt"><strong>Où est l’antenne ?</strong><p>Une position suffit pour placer les prochains relevés sur la carte.</p><button class="button" id="search-locate">Localiser cette station</button><button class="button secondary small" id="search-place">Placer la station sur la carte</button><small>Sur ce Mac, la position concerne la station et son antenne. Elle ne positionne pas un drone distant.</small></div><div class="search-map-legend"><span><i class="search-key-receiver"></i>Station radio</span><span><i class="search-key-explore"></i>Secteur à vérifier</span><span><i class="search-key-zone"></i>Position de réception</span><span>Les surfaces indiquent l’incertitude de position du récepteur.</span></div><p id="search-inspection-note" class="search-inspection-note">Orange : marge de reconnaissance choisie + incertitude du capteur. La portée radio est inconnue ; ce périmètre ne localise pas une personne.</p><p id="search-tiles" class="search-map-foot">Fond OpenStreetMap · seules les tuiles de la vue affichée sont chargées.</p></section><aside class="search-observations"><div id="search-summary">${renderSummary({})}</div><section class="search-zone-list"><h3>Secteurs à vérifier</h3><div id="search-zones"><p class="search-muted">Les relevés géolocalisés apparaîtront ici.</p></div></section><section class="search-ai-block"><h3>Analyse automatique</h3><p id="search-ai">L’analyse radio attend une capture exploitable.</p><p class="search-human">Une émission est une piste. Une personne reste à confirmer sur le terrain.</p></section></aside></div><div class="search-bottom"><p id="search-transmission" class="search-transmission">Vérification de l’état des émissions radio…</p><span id="search-updated">En attente du serveur</span></div><div id="search-feedback" class="search-feedback" role="status" hidden></div><details class="search-location-settings"><summary>Position de la station et réglages de carte</summary><p id="search-position-details">Aucune position de station fournie. Aucune géolocalisation par adresse IP n’est utilisée.</p><div class="search-position-mode"><label>Position du capteur<select id="search-position-source"><option value="LOCAL_SYSTEM">Système / GPS du capteur</option><option value="BROWSER_STATION">Navigateur de cette station</option><option value="EXTERNAL_TELEMETRY">Télémétrie GPS du drone</option><option value="DECLARED_FIXED">Position fixe déclarée</option></select></label><label>Où est le capteur ?<select id="search-receiver-role"><option value="LOCAL_SENSOR">Avec cet ordinateur</option><option value="REMOTE_SENSOR">À distance / dans le drone</option></select></label><button id="search-save-source" class="button secondary small" type="button">Appliquer la source</button></div><p>En 4G, le réseau transporte les relevés. Le GPS du modem ou la télémétrie mesurée fournit la position. Un trajet prévu ne donne pas la position réelle.</p><div class="search-position-actions"><button id="search-locate-again" class="button secondary small" type="button">Actualiser la position de cette station</button><button id="search-stop-geo" class="button secondary small" type="button" hidden>Arrêter le suivi de position</button></div><form id="search-position-form"><label>Latitude<input id="search-lat" type="number" min="-89.9" max="89.9" step="any" required></label><label>Longitude<input id="search-lon" type="number" min="-180" max="180" step="any" required></label><label>Incertitude de position (m)<input id="search-accuracy" type="number" min="0" max="10000" step="any" required></label><button class="button secondary small" type="submit">Enregistrer la position déclarée</button></form><p>Placer une station sur la carte est une déclaration de position. Cela ne donne ni la distance ni la direction d’un émetteur.</p></details><details class="search-journal"><summary>Dernières étapes de la recherche</summary><ol id="search-events"><li>En attente d’observations.</li></ol></details></section>`;}

  function renderSummary(snapshot={}){
    const s=snapshot.summary||{};
    const weak=s.weak_ble_packets;
    const unpositioned=s.unpositioned_observations??snapshot.unpositioned?.observations??snapshot.unpositioned?.ble_packets;
    const unlocatedBLE=s.unlocated_ble_packets,unlocatedRF=s.unlocated_rf_candidates;
    return `<section class="search-signal-summary"><h2>Émissions reçues</h2><div class="search-main-count"><strong>${num(s.ble_groups)}</strong><span>groupes Bluetooth temporaires</span></div><p class="search-count-note">Observations sur les cinq dernières minutes. Des adresses radio observées, pas un nombre d’appareils ou de personnes.</p><dl class="search-signal-details"><div><dt>Paquets Bluetooth validés</dt><dd>${num(s.ble_packets)}</dd></div><div><dt>Événements d’énergie radio</dt><dd>${num(s.rf_candidates)}</dd></div>${finite(weak)?`<div><dt>Paquets de groupes à faible niveau médian</dt><dd>${num(weak)}</dd></div>`:''}</dl><p class="search-muted">L’énergie radio seule ne confirme pas du Wi-Fi. Tous les paquets BLE validés sont conservés. Le niveau médian de chaque groupe est relatif, non calibré en dBm ; ce classement ne filtre aucun paquet.</p>${(finite(unlocatedBLE)&&unlocatedBLE>0)||(finite(unlocatedRF)&&unlocatedRF>0)?`<p class="search-unpositioned">Sans position de réception : ${num(unlocatedBLE)} paquets BLE et ${num(unlocatedRF)} événements RF. Ils restent conservés, sans point inventé sur la carte.</p>`:''}${finite(unpositioned)&&unpositioned>0?`<p class="search-unpositioned">${num(unpositioned)} observation(s) sans position de réception. Elles restent conservées, sans point inventé sur la carte.</p>`:''}</section>`;
  }
  function renderZonePopup(zone={}){
    return `<div class="search-popup"><strong>Signaux reçus à cette position</strong><p>${esc(date(zone.last_seen_utc))} · ${num(zone.ble_groups)} groupes BLE · ${num(zone.ble_packets)} paquets validés</p><p>${num(zone.rf_candidates)} événements d’énergie radio, protocole non classé.</p><p>Incertitude de position du récepteur : ${num(zone.position_accuracy_m)} m.</p><p><strong>Position des émetteurs inconnue.</strong> Ce lieu est une piste d’inspection, sans présence humaine confirmée.</p></div>`;
  }
  function text(id,value){const e=$(id);if(e)e.textContent=value;}
  function live(s){return current===s&&!s.abort.signal.aborted;}
  function feedback(s,value,error=false){if(!live(s))return;const e=$('search-feedback');if(e){e.textContent=value;e.hidden=!value;e.classList.toggle('search-error',error);}}
  async function api(s,path,body){const response=await fetch('/api'+path,{signal:s.abort.signal,cache:'no-store',...(body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});const value=await response.json();if(!response.ok)throw Error(value.error||'La station ne répond pas.');return value;}
  function zoneList(s){return filteredZones(s.snapshot?.zones,s.filter);}
  function fit(s){
    if(!s.map)return;
    const points=zoneList(s).map(latlng);if(coord(s.snapshot?.receiver))points.push(latlng(s.snapshot.receiver));
    if(points.length===1)s.map.setView(points[0],16);
    else if(points.length>1)s.map.fitBounds(points,{padding:[45,45],maxZoom:17});
  }
  function focusZone(s,id){const z=zoneList(s).find(z=>z.id===id);if(!z||!s.map)return;s.map.setView(latlng(z),17);s.layersById.get(id)?.openPopup?.();s.selected=id;paintZones(s);}
  function paintZones(s){
    const zones=zoneList(s).slice().sort((a,b)=>String(b.last_seen_utc).localeCompare(String(a.last_seen_utc))).slice(0,20);
    const el=$('search-zones');if(!el)return;
    el.innerHTML=zones.length?zones.map((z,i)=>{const area=s.filter!=='reception'?exploration(z,s.margin):null;return `<button type="button" class="search-zone-button ${s.selected===z.id?'selected':''}" data-zone="${esc(z.id)}"><span class="search-zone-number">${i+1}</span><span><strong>${area?esc(area.priority):'Réception '+esc(date(z.last_seen_utc))}</strong><small>${num(z.ble_groups)} groupes BLE · ${num(z.rf_candidates)} indices RF${area?`<br>Reconnaissance proposée : rayon ${num(area.radius_m)} m`:''}</small></span><span class="search-zone-arrow" aria-hidden="true">⌖</span></button>`;}).join(''):'<p class="search-muted">Aucun relevé géolocalisé pour ce filtre. Les émissions restent visibles ci-dessus.</p>';
    el.querySelectorAll('[data-zone]').forEach(button=>button.addEventListener('click',()=>focusZone(s,button.dataset.zone),{signal:s.abort.signal}));
  }
  function paintMap(s){
    const L=global.L;if(!s.map||!L)return;
    const openId=[...s.layersById].find(([,layer])=>layer.isPopupOpen?.())?.[0];
    s.evidence.clearLayers();s.layersById.clear();
    const receiver=s.snapshot?.receiver;
    const track=list(s.snapshot?.receiver_track).filter(p=>coord(p)&&['MEASURED_TELEMETRY','BROWSER_STATION_GEOLOCATION'].includes(p.provenance));
    if(track.length>1&&L.polyline)L.polyline(track.map(latlng),{color:'#284e70',weight:2,dashArray:'5 6',opacity:.65}).addTo(s.evidence).bindPopup('Trajet mesuré du capteur. Les segments relient des relevés ; aucun trajet prévu ne remplace une mesure.');
    zoneList(s).forEach(z=>{
      const accuracy=finite(z.position_accuracy_m)?Math.min(10000,Math.max(0,z.position_accuracy_m)):0;
      const selected=z.id===s.selected;
      const area=s.filter!=='reception'?exploration(z,s.margin):null;
      if(area)L.circle(latlng(z),{radius:area.radius_m,color:'#9b590e',weight:selected?3:2,dashArray:'7 5',fillColor:'#e6a43a',fillOpacity:.18}).addTo(s.evidence).bindPopup(explorationPopup(z,s.margin));
      if(accuracy>0)L.circle(latlng(z),{radius:accuracy,color:'#356c93',weight:1,fillColor:'#447fa8',fillOpacity:.08}).addTo(s.evidence).bindPopup(renderZonePopup(z));
      const marker=L.circleMarker(latlng(z),{radius:7,color:'#ffffff',weight:2,fillColor:selected?'#ac7329':'#245e88',fillOpacity:1}).addTo(s.evidence).bindPopup(renderZonePopup(z));
      s.layersById.set(z.id,marker);
    });
    if(openId)s.layersById.get(openId)?.openPopup?.();
    if(coord(receiver)){
      L.marker(latlng(receiver),{icon:L.divIcon({className:'search-station-icon',html:'<span>⌖</span>',iconSize:[32,32],iconAnchor:[16,16]})}).addTo(s.evidence).bindPopup(`<strong>Station et antenne</strong><p>${receiver.status==='STALE'?'Position ancienne':'Position fournie'} · incertitude ${num(receiver.accuracy_m)} m.</p><p>La position de cette station ne localise pas les appareils reçus.</p>`);
      if(!s.fitted){s.fitted=true;fit(s);}
      if(s.follow&&receiver.status!=='STALE')s.map.panTo?.(latlng(receiver),{animate:false});
    }else if(!s.fitted&&zoneList(s).length){s.fitted=true;fit(s);}
  }
  function paint(s){
    if(!live(s))return;const snapshot=s.snapshot||{},a=snapshot.automation||{},receiver=snapshot.receiver;
    const enabled=a.enabled===true;
    const positioning=snapshot.positioning||{},remote=positioning.browser_position_allowed===false||positioning.receiver_role==='REMOTE_SENSOR';
    if(remote&&s.geowatch!==null){global.navigator?.geolocation?.clearWatch(s.geowatch);s.geowatch=null;}
    const follow=$('search-follow-current');if(follow)follow.textContent=remote?'Suivre le capteur GPS':s.geowatch!==null?'Suivi de ce Mac actif':s.follow&&receiver?.provenance==='MEASURED_TELEMETRY'&&receiver?.status==='CURRENT'?'Suivi du capteur actif':'Suivre la position actuelle';
    const positionLabels={STARTING:'Recherche de position en cours',FIX:'Position actuelle reçue',CACHED_FIX:'Dernière position reçue',PERMISSION_REQUIRED:'Autorisation de localisation macOS requise',TIMEOUT:'Le système n’a pas fourni de position',UNAVAILABLE:'Position automatique indisponible',STALE:'Position mesurée trop ancienne',NO_FIX:'GPS sans position valide',CELL_IDENTIFIERS_ONLY:'Connexion mobile présente, sans position GPS',WAITING_FOR_TELEMETRY:'En attente du GPS du drone',WAITING_FOR_BROWSER:'En attente de la localisation du navigateur',DECLARED_POSITION_SELECTED:'Position fixe déclarée sélectionnée',REMOTE_PROVIDER_REQUIRED:'GPS ou télémétrie du capteur distant requis',SOURCE_CHANGED:'Changement de source en cours',BROWSER_STATION:'Position fournie par le navigateur',DECLARED_FIXED:'Position fixe déclarée'};
    const status=positionLabels[positioning.status]||positionLabels[positioning.source_mode]||'Source de position à vérifier';
    text('search-position-status',`${status}${positioning.source?' · '+positioning.source:''}${receiver?.fixed_station?' · adresse déclarée utilisée comme repère':receiver?.status==='STALE'?' · dernier point ancien, nouvelles émissions non placées':coord(receiver)?' · incertitude '+num(receiver.accuracy_m)+' m':''}.`);
    for(const id of ['search-locate','search-locate-again']){const button=$(id);if(button)button.disabled=remote;}
    const source=$('search-position-source'),role=$('search-receiver-role');
    const configKey=positioning.source_mode+':'+positioning.receiver_role;
    if(configKey!==s.positionConfig){if(source&&positioning.source_mode)source.value=positioning.source_mode;if(role&&positioning.receiver_role)role.value=positioning.receiver_role;s.positionConfig=configKey;}
    text('search-inspection-note',s.filter==='reception'?'Bleu : incertitude de position du capteur au moment du relevé. La position de l’émetteur reste inconnue.':`Orange : marge de reconnaissance choisie (${num(s.margin)} m) + incertitude du capteur. La portée radio est inconnue ; une personne peut se trouver hors de ce périmètre.`);
    const labels={RECEIVING:'Écoute automatique active',CAPTURING:'Réception d’une capture USRP',DECODING:'Décodage des annonces Bluetooth',ANALYZING:'Analyse radio en cours',WAITING:'Écoute automatique active',READY:'Écoute automatique active',RUNNING:'Analyse automatique en cours',PAUSED:'Recherche en pause',CAPTURING_DECODING:'Réception et décodage Bluetooth',WAITING_FOR_RADIO_JOB:'Radio occupée · reprise automatique prévue',FAILED_RETRY_SCHEDULED:'Réception interrompue · nouvel essai prévu',DECODER_UNAVAILABLE:'Décodeur Bluetooth indisponible',STARTING:'Démarrage de la recherche',ERROR:'La réception demande une vérification',UNAVAILABLE:'Réception indisponible'};
    text('search-state',(enabled&&a.ai_status==='ANALYZING_RF_REGIONS'?'Analyse IA des régions radio':labels[a.status])||(enabled?'Écoute et analyse automatiques':'Recherche en pause'));
    text('search-state-copy',a.last_error?String(a.last_error):enabled?'Les nouveaux relevés sont analysés et ajoutés aux observations.':'Reprendre pour recevoir et analyser de nouveaux relevés.');
    const light=$('search-state-light');if(light)light.className='search-state-light '+(enabled?'active':'paused');
    const toggle=$('search-toggle');if(toggle){toggle.disabled=s.busy;toggle.textContent=enabled?'Mettre en pause':'Reprendre la recherche';}
    const summary=$('search-summary');if(summary)summary.innerHTML=renderSummary(snapshot);
    text('search-map-caption',coord(receiver)?`${receiver.status==='STALE'?'Position ancienne de la station':'Station positionnée'} · ${zoneList(s).length} lieu(x) de réception`:'Position du récepteur manquante');
    const prompt=$('search-location-prompt');if(prompt)prompt.hidden=coord(receiver);
    const stopGeo=$('search-stop-geo');if(stopGeo)stopGeo.hidden=s.geowatch===null;
    text('search-position-details',coord(receiver)?`${receiver.label?receiver.label+' · ':''}${receiver.latitude_deg.toFixed(6)}, ${receiver.longitude_deg.toFixed(6)} · ${receiver.accuracy_basis==='APPROXIMATE_ADDRESS_ASSUMPTION_NOT_GPS'?'périmètre indicatif d’adresse, non mesuré':'incertitude déclarée'} ${num(receiver.accuracy_m)} m · ${receiver.provenance==='BROWSER_STATION_GEOLOCATION'?'position de cette station fournie par le navigateur':receiver.fixed_station?'position fixe déclarée de cette station':receiver.provenance==='MEASURED_TELEMETRY'?'position mesurée du capteur':'position déclarée de cette station'}.`:'Aucune position de station fournie. Aucune géolocalisation par adresse IP n’est utilisée.');
    const tx=a.transmission||{};
    const txText=tx.wifi_injection===false&&tx.bluetooth_injection===false&&tx.sdr===false?'USRP en réception seule · injection Wi-Fi et Bluetooth inactive.':'État des émissions : '+(tx.wifi_injection===true||tx.bluetooth_injection===true||tx.sdr===true?'émission signalée par le backend.':'non confirmé par le backend.');
    text('search-transmission',txText+(tx.native_ble_active_requests_possible===true?' La découverte Bluetooth du Mac peut envoyer des requêtes séparément.':''));
    const ai=snapshot.ai;
    const aiLabels={RF_REGIONS_OBSERVED:'Analyse terminée',NO_RF_REGIONS:'Aucune région de signal retenue',NO_REGIONS:'Aucune région de signal retenue',ANALYZING_RF_REGIONS:'Analyse en cours',ANALYZING:'Analyse en cours',UNAVAILABLE:'Analyse IA indisponible',FAILED:'Échec de l’analyse IA',ERROR:'Échec de l’analyse IA',NOT_INSTALLED:'Modèle IA non installé',READY:'Moteur IA prêt'};
    text('search-ai',ai?`${aiLabels[ai.status]||'Résultat d’analyse disponible'} · ${num(Array.isArray(ai.regions)?ai.regions.length:ai.regions)} région(s) de signal. Le modèle repère des régions radio ; il ne reconnaît pas des personnes.`:'L’analyse radio attend une capture exploitable.');
    const events=$('search-events');if(events)events.innerHTML=list(snapshot.events).slice(0,8).map(e=>`<li><time>${esc(date(e.utc))}</time><span>${esc(e.message||e.kind)}</span></li>`).join('')||'<li>En attente d’observations.</li>';
    text('search-updated','Mise à jour '+date(snapshot.updated_utc||new Date().toISOString()));
    paintZones(s);paintMap(s);
  }
  async function refresh(s){if(!live(s)||s.refreshing)return;s.refreshing=true;try{const snapshot=await api(s,'/search');if(live(s)){s.snapshot=snapshot;paint(s);if(!s.geoAutoChecked&&snapshot.positioning?.source_mode==='BROWSER_STATION'&&snapshot.positioning?.browser_position_allowed!==false){s.geoAutoChecked=true;global.navigator?.permissions?.query({name:'geolocation'}).then(permission=>{if(live(s)&&permission.state==='granted'&&s.geowatch===null)locate(s);}).catch(()=>{});}}}catch(e){if(live(s)&&e.name!=='AbortError'){text('search-state','Connexion à la station interrompue');feedback(s,e.message,true);}}finally{s.refreshing=false;}}
  async function saveReceiver(s,location){
    if(!coord(location)||!finite(location.accuracy_m)||location.accuracy_m<0||location.accuracy_m>10000)throw Error('Coordonnées et incertitude de 0 à 10 000 mètres requises.');
    if(location.provenance==='OPERATOR_DECLARED')stopGeo(s);
    await api(s,'/search/receiver',{...location,mode:'REAL',timestamp_s:location.timestamp_s??Date.now()/1000});
    if(live(s)){s.placing=false;feedback(s,'Position de la station enregistrée. Les prochains relevés pourront être placés ici.');await refresh(s);fit(s);}
  }
  async function action(s,operation){if(!live(s)||s.busy)return;s.busy=true;paint(s);try{feedback(s,'');await operation();}catch(e){if(e.name!=='AbortError')feedback(s,e.message,true);}finally{if(live(s)){s.busy=false;paint(s);}}}
  function stopGeo(s){if(s.geowatch!==null){global.navigator?.geolocation?.clearWatch(s.geowatch);s.geowatch=null;}if(live(s))paint(s);}
  async function locate(s){
    if(s.snapshot?.positioning?.browser_position_allowed===false||s.snapshot?.positioning?.receiver_role==='REMOTE_SENSOR'){feedback(s,'Le navigateur est au sol. La position doit venir du GPS du capteur ou de la télémétrie du drone.',true);return;}
    const geo=global.navigator?.geolocation;
    if(!geo?.watchPosition){feedback(s,'La géolocalisation n’est pas disponible. Placer la station sur la carte ou saisir ses coordonnées.',true);return;}
    if(s.geowatch!==null){feedback(s,'Le suivi de position de cette station est déjà actif.');return;}
    if(s.geoStarting)return;
    s.geoStarting=true;
    try{await api(s,'/search/positioning',{source_mode:'BROWSER_STATION',receiver_role:'LOCAL_SENSOR'});}catch(e){if(live(s))feedback(s,e.message,true);s.geoStarting=false;return;}
    s.geoStarting=false;if(!live(s))return;
    feedback(s,'Recherche de la position de cette station…');
    s.geowatch=geo.watchPosition(position=>{
      if(!live(s)||s.geowatch===null||s.geoPosting||Date.now()-s.lastGeoPost<5000)return;
      if(!finite(position.timestamp)||Date.now()-position.timestamp>10000||position.timestamp>Date.now()+2000){feedback(s,'Le navigateur a fourni une position ancienne ou sans date ; aucun nouveau point n’est enregistré.',true);return;}
      s.geoPosting=true;
      saveReceiver(s,{latitude_deg:position.coords.latitude,longitude_deg:position.coords.longitude,accuracy_m:position.coords.accuracy,timestamp_s:position.timestamp/1000,provenance:'BROWSER_STATION_GEOLOCATION',freshness_limit_s:10}).then(()=>{s.lastGeoPost=Date.now();s.follow=true;}).catch(e=>{if(live(s)&&e.name!=='AbortError')feedback(s,e.message,true);}).finally(()=>{s.geoPosting=false;});
    },error=>{if(live(s)){stopGeo(s);const messages={1:'Localisation refusée par le navigateur ou macOS. Autoriser la localisation pour cette station dans les réglages système et du navigateur.',2:'Le service de localisation ne fournit pas de position. Le Wi-Fi connecté ne suffit pas à garantir une localisation.',3:'Le navigateur n’a pas obtenu de position avant le délai. L’adresse déclarée reste un repère ; essayer la source « Système / GPS du capteur ».'};feedback(s,messages[error?.code]||'Position non obtenue. La dernière position reste visible avec sa provenance.',true);}},{enableHighAccuracy:true,timeout:15000,maximumAge:0});
    paint(s);
  }
  function mount(){
    unmount();if(!$('search-map'))return;
    const s={abort:new AbortController(),map:null,evidence:null,layersById:new Map(),snapshot:null,refreshing:false,busy:false,fitted:false,placing:false,selected:null,geowatch:null,geoPosting:false,lastGeoPost:0,geoStarting:false,filter:'explore',margin:50,follow:true,positionConfig:null};current=s;
    const on=(id,event,fn)=>$(id)?.addEventListener(event,fn,{signal:s.abort.signal});
    if(global.L){const L=global.L;s.map=L.map('search-map',{zoomControl:true,scrollWheelZoom:true}).setView([25,0],2);const tiles=L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{attribution:'© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',maxZoom:19}).addTo(s.map);tiles.on('tileerror',()=>{if(live(s))text('search-tiles','Fond de carte indisponible. Les observations restent accessibles dans la liste.');});s.evidence=L.layerGroup().addTo(s.map);if(L.Control?.Fullscreen)s.map.addControl(new L.Control.Fullscreen({title:{'false':'Agrandir la carte','true':'Quitter le plein écran'}}));s.map.on('dragstart',()=>{s.follow=false;});s.map.on('click',e=>{if(!s.placing)return;action(s,()=>saveReceiver(s,{latitude_deg:e.latlng.lat,longitude_deg:e.latlng.lng,accuracy_m:100,provenance:'OPERATOR_DECLARED',fixed_station:true}));});}
    else text('search-tiles','Le moteur cartographique n’est pas disponible. Les observations restent accessibles dans la liste.');
    on('search-toggle','click',()=>action(s,async()=>{await api(s,'/automation/'+(s.snapshot?.automation?.enabled?'stop':'start'),{});await refresh(s);}));
    on('search-recenter','click',()=>{s.follow=true;fit(s);});on('search-locate','click',()=>locate(s));on('search-locate-again','click',()=>locate(s));on('search-stop-geo','click',()=>{stopGeo(s);feedback(s,'Suivi de position arrêté. La dernière position reste affichée avec son âge.');});
    on('search-layer-filter','change',event=>{s.filter=['explore','ble','rf','reception'].includes(event.target.value)?event.target.value:'explore';paint(s);});
    on('search-inspection-margin','change',event=>{const margin=Number(event.target.value);if([25,50,100,250].includes(margin))s.margin=margin;paint(s);});
    on('search-follow-current','click',()=>{s.follow=true;if(s.snapshot?.positioning?.browser_position_allowed===false||s.snapshot?.positioning?.receiver_role==='REMOTE_SENSOR'){fit(s);feedback(s,'Suivi de la position mesurée du capteur. En attente d’un GPS valide si aucun point récent n’est disponible.');}else if(s.snapshot?.receiver?.provenance==='MEASURED_TELEMETRY'&&s.snapshot.receiver.status==='CURRENT'){fit(s);feedback(s,'La carte suit la position actuelle fournie par le système du capteur.');}else locate(s);});
    on('search-save-source','click',()=>action(s,async()=>{stopGeo(s);await api(s,'/search/positioning',{source_mode:$('search-position-source').value,receiver_role:$('search-receiver-role').value});s.positionConfig=null;await refresh(s);if(s.snapshot?.positioning?.source_mode==='BROWSER_STATION')await locate(s);else feedback(s,'Source de position appliquée. La carte attend des mesures valides du capteur.');}));
    on('search-place','click',()=>{s.placing=!s.placing;feedback(s,s.placing?'Cliquer sur la position de l’antenne dans la carte. Incertitude déclarée : 100 m, modifiable ci-dessous.':'Placement annulé.');});
    on('search-position-form','submit',event=>{event.preventDefault();action(s,()=>{const lat=$('search-lat').value,lon=$('search-lon').value,accuracy=$('search-accuracy').value;if(!lat.trim()||!lon.trim()||!accuracy.trim())throw Error('Renseigner latitude, longitude et incertitude.');return saveReceiver(s,{latitude_deg:Number(lat),longitude_deg:Number(lon),accuracy_m:Number(accuracy),provenance:'OPERATOR_DECLARED',fixed_station:true});});});
    refresh(s);s.timer=setInterval(()=>refresh(s),3000);
  }
  function unmount(){if(!current)return;const s=current;stopGeo(s);current=null;s.abort.abort();clearInterval(s.timer);s.map?.remove();}
  global.DoramSearch={render,mount,unmount,renderSummary,renderZonePopup,exploration,filteredZones,explorationPopup};
})(window);

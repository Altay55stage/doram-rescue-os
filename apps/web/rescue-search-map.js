/* Geographic RF evidence; no emitter is inferred at a receiver position. */
(function(root){
'use strict';
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const finite=v=>typeof v==='number'&&Number.isFinite(v);
function geographic(p,a){
 if(!p||!a||![p.x_m,p.y_m,a.latitude_deg,a.longitude_deg,a.x_axis_bearing_deg].every(finite))return null;
 const b=a.x_axis_bearing_deg*Math.PI/180,n=p.x_m*Math.cos(b)+p.y_m*Math.sin(b),e=p.x_m*Math.sin(b)-p.y_m*Math.cos(b);
 return [a.latitude_deg+n/111320,a.longitude_deg+e/(111320*Math.cos(a.latitude_deg*Math.PI/180))];
}
function validZone(z){return z?.status==='ESTIMATED'&&z.polygon?.length>=3&&z.polygon.every(p=>finite(p.x_m)&&finite(p.y_m));}
function zones(s){return (s.sources||[]).map(v=>({source:v,zone:v.zone})).filter(v=>validZone(v.zone));}
const tones={COLD:{label:'Froid',color:'#4474d3'},TEPID:{label:'Tiède',color:'#e4ae4f'},HOT:{label:'Chaud',color:'#e56944'},NEUTRAL:{label:'Référence',color:'#bcc5d0'}};
function warmPoints(source){
 return (source?.points||[]).filter(p=>Object.hasOwn(tones,p.tone)&&finite(p.position?.x_m)&&finite(p.position?.y_m));
}
function warmLabel(p){
 const c=p.comparison;
 const change=c&&finite(c.change_db)&&finite(c.threshold_db)?` · Δ ${c.change_db.toFixed(1)} dB, seuil ${c.threshold_db.toFixed(1)} dB · ${c.significant?'variation significative':'variation incertaine'}`:'';
 return `${tones[p.tone].label} · ${p.power_db} ${p.power_unit}${change} · ${p.captured_utc} · position déclarée ±${p.position.accuracy_m} m`;
}
function guidanceHTML(guidance,source,online,now=Date.now()){
 if(!source){
  return '<p>Source non attribuée — guidage indisponible.</p><p class="caption">Sélectionnez ou créez une mission, puis relevez une source identifiable à plusieurs positions.</p>';
 }
 const points=warmPoints(source),last=points.at(-1), age=last?(now-Date.parse(last.captured_utc))/1000:null;
 const live=guidance.mode==='REAL';
 const current=source.current&&(!live||(online&&finite(age)&&age>=-2&&age<=guidance.live_age_limit_s));
 const status=live&&!online?'Connexion interrompue ; guidage indisponible.':
  live&&source.current&&!current?'Dernière mesure périmée ; guidage indisponible.':source.reason;
 return `<p><b>${esc(guidance.mode)}</b> · ${esc(status||'Guidage indisponible.')}</p>
 <p class="caption">La couleur compare deux puissances au récepteur. Les obstacles et les réflexions peuvent modifier le signal.</p>
 ${points.length?`<details><summary>${points.length} relevés comparables</summary><ul>${points.slice(-12).reverse().map(p=>`<li>${esc(warmLabel(p))}</li>`).join('')}</ul></details>`:''}`;
}
function conditionalGeometry(model){
 if(model?.status!=='CALIBRATED_CONDITIONAL'||model.mode!=='REAL'||!model.calibration_id||
    !finite(model.radius_m)||model.radius_m<=0||!liveCoordinate(model.receiver)||model.geometry?.type!=='Polygon')return null;
 const [ring]=model.geometry.coordinates||[];
 if(!Array.isArray(ring)||ring.length<4||ring.some(p=>!Array.isArray(p)||p.length!==2||
    !p.every(finite)||Math.abs(p[0])>180||Math.abs(p[1])>90))return null;
 return ring.map(([x,y])=>[y,x]);
}
function rangeHTML(model){
 if(!conditionalGeometry(model))return `<p>Portée inconnue. Les marqueurs indiquent les fenêtres observées au récepteur.</p>
 ${model?.reason?`<p class="caption">${esc(model.reason.replace(/^Portée inconnue\s*[·:]?\s*/,'').trim())}</p>`:''}`;
 const direction=finite(model.orientation_deg)?` · Axe ${model.orientation_deg}° (${esc(model.orientation_provenance)})`:'';
 return `<p><strong>Portée conditionnelle · ${model.radius_m.toFixed(1)} m</strong>${direction} · calibration ${esc(model.calibration_id)}</p>
 <details><summary>Hypothèses et incertitude</summary><pre>${esc(JSON.stringify({hypotheses:model.assumptions,incertitude:model.uncertainty},null,2))}</pre></details>`;
}
function localSVG(s,guide){
 const b=s.bounds||{min_x_m:-20,max_x_m:20,min_y_m:-20,max_y_m:20};
 const sx=p=>25+450*(p.x_m-b.min_x_m)/(b.max_x_m-b.min_x_m),sy=p=>375-350*(p.y_m-b.min_y_m)/(b.max_y_m-b.min_y_m);
 const pt=p=>`${sx(p)},${sy(p)}`;
 const track=(s.track||[]).map(p=>p.position||p).filter(p=>finite(p.x_m)&&finite(p.y_m));
 const markers=warmPoints(guide).map(p=>`<circle cx="${sx(p.position)}" cy="${sy(p.position)}" r="5" fill="${tones[p.tone].color}"><title>${esc(warmLabel(p))}</title></circle>`).join('');
 return `<svg class="search-local" viewBox="0 0 500 400" role="img" aria-label="Plan métrique local des observations et zones conditionnelles"><rect x="25" y="25" width="450" height="350" class="search-bound"/>${zones(s).map(v=>`<polygon points="${v.zone.polygon.map(pt).join(' ')}" class="search-zone"><title>${esc(v.source.source_id||v.source.id)} · sensibilité du modèle</title></polygon>`).join('')}<polyline points="${track.map(pt).join(' ')}" class="search-track"/>${(s.events||[]).filter(e=>e.position&&finite(e.position.x_m)&&finite(e.position.y_m)).map(e=>`<circle cx="${sx(e.position)}" cy="${sy(e.position)}" r="3" class="search-event"><title>Observation au récepteur : ${esc(e.source_id||'UNKNOWN')} · ${esc(e.captured_utc)}</title></circle>`).join('')}${Object.entries(s.truth||{}).filter(([,p])=>finite(p.x_m)&&finite(p.y_m)).map(([id,p])=>`<circle cx="${sx(p)}" cy="${sy(p)}" r="5" fill="#eab65e"><title>Référence indépendante déclarée : ${esc(id)} ; exclue du calcul</title></circle>`).join('')}${track.length?`<circle cx="${sx(track.at(-1))}" cy="${sy(track.at(-1))}" r="7" class="search-receiver"><title>Récepteur · position déclarée</title></circle>`:''}${markers}<text x="25" y="395">X ${esc(b.min_x_m)} → ${esc(b.max_x_m)} m · Y ${esc(b.min_y_m)} → ${esc(b.max_y_m)} m</text></svg>`;
}
function sourceHTML(s){const id=s.source_id||s.id,z=s.zone||{};return `<article class="card search-source"><h3>${esc(id)}</h3><p>${esc(s.source_kind||'UNKNOWN')} · ${esc(s.last_detection_utc||'Horaire inconnu')}</p><p><b>${validZone(z)?'Zone candidate conditionnelle':'Localisation indéterminée'}</b> · ${esc(z.unique_positions??0)} positions</p><p>${esc(z.justification||'Observations, calibration et géométrie suffisantes nécessaires.')}</p>${validZone(z)?`<p>Méthode : ${esc(z.method)}. Sensibilité spatiale : ${esc(z.uncertainty?.radius_m?.toFixed(1))} m. Aucun intervalle de confiance terrain validé.</p>`:''}${z.priority?`<details><summary>Priorité de vérification : ${esc(z.priority.score)} / 100</summary><pre>${esc(JSON.stringify(z.priority,null,2))}</pre></details>`:''}<p>Qualité : ${esc(s.freshness||'UNKNOWN')} · ${esc(s.quality?.reason||s.quality?.status||'UNKNOWN')}. ${s.quality?.eligible===true?'Admissible pour le modèle.':'Non admissible pour une localisation spatiale.'}</p>${s.evaluation?.error_m!=null?`<p>Erreur face à la référence déclarée : ${esc(s.evaluation.error_m.toFixed(2))} m. Référence ${s.evaluation.covered?'incluse dans':'hors de'} l’enveloppe de sensibilité. Cette référence ne sert pas au calcul.</p>`:''}<p>Présence humaine non déterminée.</p><p>Confirmation humaine : ${esc(s.confirmation?.status||'UNKNOWN')}</p></article>`;}
function liveCoordinate(p){
 if(p?.mode!=='REAL'||!finite(p.latitude_deg)||!finite(p.longitude_deg)||
    Math.abs(p.latitude_deg)>89.9||Math.abs(p.longitude_deg)>180)return null;
 return [p.latitude_deg,p.longitude_deg];
}
function currentReceiver(p,now=Date.now()/1000){
 if(p?.status!=='CURRENT'||!liveCoordinate(p)||!finite(p.timestamp_s)||p.timestamp_s>now+5)return null;
 if(p.fixed_station===true&&p.provenance==='OPERATOR_DECLARED')return p;
 return finite(p.freshness_limit_s)&&now-p.timestamp_s<=p.freshness_limit_s?p:null;
}
function observedBearing(w){
 const degrees=w?.antenna_orientation_deg;
 return w?.mode==='REAL'&&w?.antenna_confirmed_utc&&finite(degrees)&&degrees>=0&&degrees<=360?degrees:null;
}
function liveTrackSegments(track){
 const segments=[];let previous=null;
 for(const p of track||[]){
  const position=liveCoordinate(p);
  if(!position||!finite(p.timestamp_s)||p.semantics!=='MEASURED_RECEIVER_TRAIL_NOT_PLANNED_PATH')continue;
  const delta=p.timestamp_s-(previous?.timestamp_s??0);
  if(!previous||delta<=0||delta>30||p.source!==previous.source)segments.push([]);
  segments.at(-1).push(position);
  previous=p;
 }
 return segments;
}
const mhz=hz=>(hz/1e6).toFixed(3);
function coverageHTML(coverage,online){
 if(coverage?.mode!=='REAL')return '<p>En attente des premières fenêtres I/Q réelles.</p>';
 const c=coverage,w=c.windows||[],latest=w.slice(-8).reverse();
 const gaps=(c.unobserved_frequency_intervals_hz||[]).map(([a,b])=>`${mhz(a)}–${mhz(b)}`).join(' ; ');
 return `<p><b>${esc(c.usable_windows)} fenêtres exploitables</b> sur ${esc(c.capture_windows)}, dont ${esc(c.georeferenced_windows)} géoréférencées · ${esc(Number(c.sampled_duration_s).toFixed(3))} s d’échantillons exploitables sur les ${esc(c.window_s)} dernières secondes du relevé.</p>
 ${c.buffer_at_capacity?'<p>Historique en direct limité aux '+esc(c.retention_limit)+' dernières fenêtres. Les captures précédentes restent archivées.</p>':''}
 <p class="caption">${online?'Acquisition discontinue.':'Dernier relevé connu · connexion interrompue.'} ${c.between_receipts_gap_count>0?`Au moins ${Number(c.between_receipts_gap_s).toFixed(2)} s sans fenêtre enregistrée entre les relevés. `:''}Les points situent le récepteur pendant une fenêtre RF. Étendue spatiale indéterminée. Présence humaine non déterminée.</p>
 <details><summary>Bandes et qualité des dernières fenêtres</summary><p>Bandes sans fenêtre exploitable dans le domaine suivi (MHz) : ${esc(gaps||'aucune sur cette période, surveillance discontinue')}.</p>${latest.map(v=>`<p>${esc(v.time_utc)} · ${mhz(v.frequency_min_hz)}–${mhz(v.frequency_max_hz)} MHz · ${esc(v.sample_count)} échantillons · ${esc(v.antenna_port)} · ${esc(v.antenna_profile||'profil d’antenne non renseigné')} · ${v.antenna_orientation_deg==null?'orientation inconnue':esc(v.antenna_orientation_deg)+'°'} · ${v.band_eligible?'sans écrêtage signalé ni erreur UHD':'qualité insuffisante ou inconnue'} · ${v.quality?.continuity_verified?'continuité vérifiée':'continuité non vérifiée'} · ${v.receiver?`position ±${esc(v.receiver.accuracy_m)} m`:'position inconnue'}</p>`).join('')}</details>`;
}
const api={geographic,validZone,localSVG,sourceHTML,liveCoordinate,currentReceiver,liveTrackSegments,coverageHTML,guidanceHTML,conditionalGeometry,rangeHTML,observedBearing};
if(typeof module!=='undefined'&&module.exports)module.exports=api;
root.RescueSearchMap=api;
if(!root.document)return;
const mount=document.getElementById('rescue-search-map');if(!mount)return;
let savedMission=null;try{savedMission=root.localStorage?.getItem('doram-search-mission');}catch(e){}
let live={},liveFresh=false,liveOnly=!savedMission;
let session={...(savedMission?{id:savedMission}:{}),status:'IDLE',sources:[],events:[],track:[]},busy=false,map=null,layer=null,mapAnchor=null,connected=false;
const input=(name,label,value='',type='number')=>`<label>${label}<input name="${name}" type="${type}" value="${esc(value)}" ${type==='number'?'step="any"':''}></label>`;
mount.innerHTML=`<div class="notice" id="search-feedback" role="status" aria-live="polite">Une observation RF ne démontre pas une présence humaine.</div><article class="card"><div class="card-heading"><h2>Carte de recherche</h2><span id="search-mode" class="badge">Aucune mission</span></div><label>Vue<select id="search-saved-mission"><option value="">Observations en direct · REAL</option></select></label><p id="search-map-caption" class="caption"></p><div id="search-geographic" class="search-geographic" hidden></div><div id="search-local"></div><p class="caption">Bleu : récepteur et parcours. Ocre : fenêtres RF au point de réception. Vert : zones candidates calculées pour la mission. Les espaces sans relevé restent à explorer.</p><div id="search-summary"></div><section class="map-guidance"><h3>Chaud/froid</h3><label id="search-guidance-label" hidden>Source suivie<select id="search-guidance-source"></select></label><div id="search-map-guidance"></div></section></article><div id="search-pedestrian-route"></div><article class="card"><h2>Couverture RF mesurée <span class="badge">REAL</span></h2><div id="search-rf-coverage"></div><div id="search-conditional-coverage"></div><a id="search-rf-export" class="button" download="doram-couverture-rf.json" hidden>Exporter les fenêtres RF</a></article><details class="card"><summary>Mesurer une position</summary><p>Déplacez le Mac puis déclarez sa position métrique. X et Y sont mesurés dans le même repère. Le Wi-Fi suit le point d’accès connecté. Restez immobile pendant la mesure. La découverte Bluetooth peut émettre les requêtes standard du système.</p><form id="search-measure"><div class="form-grid">${input('x_m','X (m)',0)}${input('y_m','Y (m)',0)}${input('accuracy_m','Incertitude de position (m)',1)}</div><p class="caption">DORaM relève automatiquement les capteurs disponibles.</p><label>Usage<select name="purpose"><option value="VALIDATION">Parcours de localisation</option><option value="CALIBRATION">Calibration à distance connue</option></select></label><button class="button primary" type="submit">Je suis arrivé · mesurer ici</button></form><div id="search-sensor-states" aria-live="polite"></div></details><div id="search-sources"></div><details class="card" id="search-mission-setup"><summary>Mission et repère</summary><form id="search-create">${input('label','Nom de la mission','Recherche du point d’accès','text')}<div class="form-grid">${input('width','Largeur du terrain (m)',40)}${input('height','Longueur du terrain (m)',40)}</div><p>Le point de départ est (0,0). Le terrain s’étend de −largeur/2 à +largeur/2 sur X et de −longueur/2 à +longueur/2 sur Y.</p><details><summary>Coordonnées géographiques de l’origine · facultatif</summary><p>Sans origine géographique, le plan reste local. Une adresse approximative ne constitue pas un GPS précis.</p><div class="form-grid">${input('latitude_deg','Latitude de (0,0)')}${input('longitude_deg','Longitude de (0,0)')}${input('anchor_accuracy','Incertitude géographique (m)',10)}${input('x_axis_bearing_deg','Cap de l’axe X · 0° nord, 90° est',90)}</div></details><details><summary>Contexte de mission · facultatif</summary><p>Ce poids déclaré concerne la mission, jamais une probabilité de présence humaine.</p>${input('search_relevance','Pertinence de mission · de 0 à 1',0)}${input('constraint_justification','Justification indépendante du signal','','text')}</details><button class="button" type="submit">Créer une mission distincte</button></form></details><details class="card"><summary>Calibration, référence et confirmation</summary><p>Pour une zone : au moins trois distances de calibration distinctes puis trois positions non alignées de validation, prises dans les mêmes conditions. La position réelle du point d’accès sert uniquement à évaluer l’erreur.</p><form id="search-calibration"><h3>Distance de calibration</h3>${input('observation_id','Identifiant du relevé de calibration','','text')}${input('known_distance_m','Distance mesurée jusqu’à la source (m)')}<button class="button">Consigner la distance</button></form><form id="search-truth"><h3>Référence indépendante</h3>${input('source_id','Identifiant exact de la source','','text')}<div class="form-grid">${input('x_m','X réel de la source (m)')}${input('y_m','Y réel de la source (m)')}${input('accuracy_m','Incertitude de référence (m)',1)}</div><button class="button">Évaluer avec la référence</button></form><form id="search-confirm"><h3>Vérification humaine indépendante</h3>${input('source_id','Identifiant exact de la source','','text')}<label>Résultat<select name="status"><option>UNKNOWN</option><option>CONFIRMED</option><option>REJECTED</option></select></label><label>Observation humaine<textarea name="note" maxlength="2000" required></textarea></label><button class="button">Consigner la vérification humaine</button></form></details><details class="card"><summary>Historique et preuves</summary><div id="search-reports"></div><div id="search-history"></div><button class="button" id="search-refresh">Actualiser les preuves</button></details>`;
const $=id=>document.getElementById(id);
mount.insertBefore($('search-mission-setup'),$('search-measure').closest('article'));
for(const [form,name] of [['search-calibration','observation_id'],['search-truth','source_id'],['search-confirm','source_id']]){const original=$(form).elements[name],select=document.createElement('select');select.name=name;original.replaceWith(select);}
function fillOptions(select,rows,empty){const previous=select.value;select.replaceChildren();if(!rows.length){select.add(new Option(empty,''));return;}for(const [value,label]of rows)select.add(new Option(label,value));if(rows.some(r=>r[0]===previous))select.value=previous;}
async function missionList(){
 try{
  const data=await request('/api/search-missions?list=1');
  fillOptions($('search-saved-mission'),[['','Observations en direct · REAL'],...(data.missions||[]).filter(m=>m.mode==='REAL').map(m=>[m.id,`REAL · ${m.label}`])],'Observations en direct · REAL');
  $('search-saved-mission').value=session.id||'';
  fillOptions($('lab-map-archive'),[['','Choisir une mission'],...(data.missions||[]).filter(m=>['REPLAY','SIMULATED'].includes(m.mode)).map(m=>[m.id,`${m.mode} · ${m.label}`])],'Choisir une mission');
  fillOptions($('lab-map-replay-source'),(data.missions||[]).filter(m=>m.mode==='REAL').map(m=>[m.id,m.label]),'Aucune mission REAL disponible');
 }catch(e){/* Existing mission remains usable while offline. */}
}
$('search-saved-mission').onchange=e=>{
 const id=e.target.value;
 action(async()=>{
  const data=await request('/api/search-missions'+(id?'?id='+encodeURIComponent(id):''));
  liveOnly=!id;
  if(liveOnly){try{root.localStorage?.removeItem('doram-search-mission');}catch(error){}}
  render(data);
 });
};
function controls(){mount.querySelectorAll('button:not(#search-pedestrian-route button)').forEach(button=>button.disabled=busy||!connected);root.RescuePedestrianRoute?.setConnected(connected&&liveFresh);$('search-measure').querySelector('button').disabled=!connected||busy||!session.id||session.mode!=='REAL';}

async function request(path,payload){const r=await fetch(path,{method:payload?'POST':'GET',headers:payload?{'Content-Type':'application/json'}:{},body:payload?JSON.stringify(payload):undefined});const data=await r.json();if(!r.ok||data.error)throw Error(data.error||`HTTP ${r.status}`);return data;}
async function action(work){if(busy||!connected)return;busy=true;mount.querySelectorAll('button:not(#search-pedestrian-route button)').forEach(b=>b.disabled=true);$('search-feedback').textContent='Lecture des preuves…';try{await work();$('search-feedback').textContent=(session.mode==='SIMULATED'?'SIMULATED · données synthétiques, aucune mesure matérielle. ':session.mode==='REPLAY'?'REPLAY · archives, aucune observation actuelle. ':'REAL · observations matérielles, positions déclarées. ')+'Présence humaine non déterminée.';}catch(e){$('search-feedback').textContent=`Action interrompue : ${e.message}. Les dernières preuves restent visibles.`;}finally{busy=false;controls();}}
function render(s){
 if(s?.rf_coverage){
  live={receiver:s.receiver, track:s.receiver_track, coverage:s.rf_coverage};
  liveFresh=true;
  const exportLink=$('search-rf-export');
  if(exportLink.href.startsWith('blob:'))URL.revokeObjectURL(exportLink.href);
  exportLink.hidden=!live.coverage.windows?.length;
  if(!exportLink.hidden)exportLink.href=URL.createObjectURL(new Blob([JSON.stringify(live.coverage,null,2)],{type:'application/json'}));
 }
 const {rf_coverage,receiver,receiver_track,...mission}=s||{};
 const candidate=s?.mission||(s?mission:session);
 session=!liveOnly&&candidate?.mode==='REAL'?candidate:{status:'IDLE',sources:[],events:[],track:[]};
 $('search-rf-coverage').innerHTML=coverageHTML(live.coverage,connected&&liveFresh);if(session.id){try{root.localStorage?.setItem('doram-search-mission',session.id);}catch(e){}}$('search-mode').textContent=session.mode||'REAL · Direct';$('search-sources').innerHTML='<h2>Zones à vérifier</h2><p class="caption">Priorité de recherche radio ; présence humaine non déterminée. Les vérifications humaines sont consignées séparément.</p>'+((session.sources||[]).map(sourceHTML).join('')||'<article class="card">Localisation indéterminée. Une zone requiert une source identifiable, des mesures calibrées et des positions distinctes avec une géométrie suffisante.</article>');
const collection=(session.audit||[]).slice().reverse().find(e=>e.action==='COLLECT'&&e.sensor_states);
const names={WIFI:'Wi-Fi connecté',WIFI_CACHE:'Wi-Fi voisinage (cache)',BLUETOOTH:'Bluetooth',SDR:'SDR'};
$('search-sensor-states').innerHTML=collection?Object.entries(collection.sensor_states).map(([key,state])=>{
  const heading=`<strong>${esc(names[key]||key)}</strong> · ${esc(state.status)}${state.receiver?' · '+esc(state.receiver):''}`;
  if(state.error)return `<details class="caption"><summary>${heading}</summary><p>${esc(state.error)}</p></details>`;
  return `<p class="caption">${heading}${state.reason?' · '+esc(state.reason):''}</p>`;
}).join(''):'';

$('search-summary').textContent=`${(session.events||[]).length} observations · ${(session.track||[]).length} ${session.track?.length===1?'position enregistrée':'positions enregistrées'}. Aucun comptage de personnes.`;
$('search-history').innerHTML=(session.incidents||[]).slice(-5).reverse().map(e=>`<p>Incident · ${esc(e.utc||e.captured_utc)} · ${esc(e.reason||e.status||e.kind)}</p>`).join('')+(session.events||[]).slice(-30).reverse().map(e=>`<p><b>${esc(e.id)}</b> · ${esc(e.captured_utc||(e.retrieved_utc?'Lecture du cache '+e.retrieved_utc:'Heure RF inconnue'))} · ${esc(e.source_id||'UNKNOWN')} · ${esc(e.power_db??'—')} ${esc(e.power_unit||(['WIFI_ACCESS_POINT','BLE_ADVERTISER'].includes(e.source_kind)?'dBm':'dB relatifs'))} · ${esc(e.quality?.status||e.quality?.reason||'qualité inconnue')} · ${esc(e.purpose||'VALIDATION')}</p>`).join('')||'<p>Aucun relevé.</p>';
$('search-reports').innerHTML=session.id?`<div class="button-row"><a class="button" href="/api/search-missions/report?id=${encodeURIComponent(session.id)}&format=html" target="_blank" rel="noopener">Rapport avec carte</a><a class="button" href="/api/search-missions/report?id=${encodeURIComponent(session.id)}&format=json" download>Preuves JSON</a></div>`:'';
finishRender();
}
function selectedGuide(){
 return session.map_guidance?.sources.find(source=>source.source_id===$('search-guidance-source').value);
}
$('search-guidance-source').onchange=drawMap;
function drawMap(){
 const guide=selectedGuide();
 $('search-map-guidance').innerHTML=guidanceHTML(session.map_guidance,guide,connected&&liveFresh);
 $('search-local').innerHTML=localSVG(session,guide);
 const a=session.anchor,geo=geographic({x_m:0,y_m:0},a);
 const showReal=!session.mode||session.mode==='REAL';
 const current=showReal&&connected&&liveFresh?currentReceiver(live.receiver):null;
 const track=showReal?liveTrackSegments(live.track):[];
 const model=showReal&&connected&&liveFresh?live.coverage?.conditional_coverage:null;
 const modelShape=conditionalGeometry(model);
 $('search-conditional-coverage').innerHTML=rangeHTML(model);
 const windows=showReal?(live.coverage?.windows||[]).filter(w=>w.band_eligible&&liveCoordinate(w.receiver)):[];
 const liveOrigin=liveCoordinate(current)||track.at(-1)?.at(-1)||liveCoordinate(windows.at(-1)?.receiver);
 const origin=geo||liveOrigin;
 $('search-geographic').hidden=!origin;
 $('search-local').hidden=!session.id||Boolean(geo&&root.L);
 $('search-map-caption').textContent=geo
  ?`OpenStreetMap · origine de mission déclarée ±${esc(a.accuracy_m)} m. Les erreurs d’origine et d’orientation s’ajoutent à la zone du modèle.`
  :liveOrigin?'OpenStreetMap · positions du récepteur.':'Carte géographique indisponible : aucune position géographique exploitable.';
 if(!origin||!root.L){
  if(origin&&!root.L)$('search-map-caption').textContent='Fond OSM indisponible · informations de couverture conservées.';
  root.RescuePedestrianRoute?.update({session,map:null,receiver:current,connected:connected&&liveFresh,geographic});
  return;
 }
 if(!map){
  map=root.L.map('search-geographic');
  root.L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{attribution:'© OpenStreetMap contributors',maxZoom:19})
   .on('tileerror',()=>{$('search-local').hidden=!session.id;$('search-map-caption').textContent='Fond OSM indisponible · preuves conservées.';}).addTo(map);
  layer={terrain:root.L.layerGroup().addTo(map),track:root.L.layerGroup().addTo(map),
   events:root.L.layerGroup().addTo(map),zones:root.L.layerGroup().addTo(map),
   coverage:root.L.layerGroup().addTo(map),measured:root.L.layerGroup().addTo(map),
   guidance:root.L.layerGroup().addTo(map),range:root.L.layerGroup().addTo(map)};
  root.L.control.layers({},{'Terrain restant à explorer':layer.terrain,'Parcours déclaré de mission':layer.track,
   'Événements RF de mission':layer.events,'Zones candidates de mission':layer.zones,
   'Fenêtres RF aux points de réception':layer.coverage,'Position et parcours mesurés':layer.measured,'Points chaud/froid de la source suivie':layer.guidance,'Portée conditionnelle calibrée':layer.range}).addTo(map);
 }
 const key=geo?JSON.stringify(a):'live';
 if(key!==mapAnchor){
  const bounds=session.bounds;
  if(geo&&bounds)map.fitBounds([[bounds.min_x_m,bounds.min_y_m],[bounds.max_x_m,bounds.max_y_m]].map(([x_m,y_m])=>geographic({x_m,y_m},a)),{maxZoom:18,padding:[18,18]});
  else map.setView(origin,18);
  mapAnchor=key;
 }
 Object.values(layer).forEach(l=>l.clearLayers());
 if(geo){
  const b=session.bounds;
  if(b)root.L.polygon([{x_m:b.min_x_m,y_m:b.min_y_m},{x_m:b.max_x_m,y_m:b.min_y_m},{x_m:b.max_x_m,y_m:b.max_y_m},{x_m:b.min_x_m,y_m:b.max_y_m}].map(p=>geographic(p,a)),{color:'#8298a7',fill:false,dashArray:'6 5'}).bindTooltip('Terrain à explorer · couverture RF non établie').addTo(layer.terrain);
  const declared=(session.track||[]).map(p=>geographic(p.position||p,a)).filter(Boolean);
  if(declared.length){
   root.L.polyline(declared,{color:'#47b6f5',dashArray:'5 5'}).addTo(layer.track);
   root.L.circleMarker(declared.at(-1),{radius:7,color:'#47b6f5'}).bindTooltip('Récepteur · position déclarée de mission').addTo(layer.track);
  }
  for(const e of session.events||[]){
   const p=geographic(e.position,a);
   if(p)root.L.circleMarker(p,{radius:3,color:'#a5b7c3'}).bindTooltip(`Réception : ${esc(e.source_id||'UNKNOWN')}`).addTo(layer.events);
  }
  for(const p of warmPoints(guide)){
   const color=tones[p.tone].color;
   root.L.circleMarker(geographic(p.position,a),{radius:6,color:'#fff',weight:1,fillColor:color,fillOpacity:1})
    .bindTooltip(esc(warmLabel(p))).addTo(layer.guidance);
  }
  for(const v of zones(session))root.L.polygon(v.zone.polygon.map(p=>geographic(p,a)),{color:'#58dcac',fillOpacity:.2}).bindTooltip(`Zone conditionnelle : ${esc(v.source.source_id||v.source.id)}`).addTo(layer.zones);
  for(const [id,p] of Object.entries(session.truth||{})){
   const reference=geographic(p,a);
   if(reference)root.L.circleMarker(reference,{radius:5,color:'#eab65e'}).bindTooltip(`Référence déclarée : ${esc(id)} ; exclue du calcul`).addTo(layer.zones);
  }
 }
 for(const segment of track){
  if(segment.length>1)root.L.polyline(segment,{color:'#334ec0',dashArray:'4 4'}).bindTooltip('Succession de relevés de position').addTo(layer.measured);
  for(const p of segment)root.L.circleMarker(p,{radius:3,color:'#334ec0'}).addTo(layer.measured);
 }
 // A circleMarker uses screen pixels. It denotes a sample point, no area or RF range.
 for(const w of windows){
  const bearing=observedBearing(w);
  root.L.circleMarker(liveCoordinate(w.receiver),{radius:5,color:'#9b4812',fillOpacity:.65})
   .bindTooltip(`Fenêtre ${esc(w.time_utc)} · ${mhz(w.center_hz)} MHz · ${(w.nominal_duration_s*1000).toFixed(1)} ms · position ±${esc(w.receiver.accuracy_m)} m${bearing===null?'':` · orientation déclarée ${bearing}°`}`).addTo(layer.coverage);
 }
 const lastWindow=windows.at(-1), bearing=observedBearing(lastWindow);
 if(bearing!==null){
  const icon=root.L.divIcon({className:'search-bearing',iconSize:[24,24],iconAnchor:[12,12],
   html:`<span aria-hidden="true" style="transform:rotate(${bearing}deg)">↑</span>`});
  const label=`Orientation déclarée de l’antenne à la dernière fenêtre : ${bearing}°`;
  root.L.marker(liveCoordinate(lastWindow.receiver),{icon,title:label}).bindTooltip(label).addTo(layer.coverage);
 }
 if(modelShape)root.L.polygon(modelShape,{color:'#9254ad',dashArray:'5 5',fillOpacity:.11})
  .bindTooltip(`Portée conditionnelle · ${model.radius_m.toFixed(1)} m · calibration ${esc(model.calibration_id)}`).addTo(layer.range);
 if(liveCoordinate(current))root.L.circleMarker(liveCoordinate(current),{radius:7,color:'#126290',fillOpacity:.8})
  .bindTooltip(`Récepteur actuel · ${esc(current.provenance)} · précision ±${esc(current.accuracy_m)} m`).addTo(layer.measured);
 root.RescuePedestrianRoute?.update({session,map,receiver:current,connected:connected&&liveFresh,geographic});
 setTimeout(()=>map.invalidateSize(),0);
}
function finishRender(){
const choices=session.map_guidance?.sources||[];
$('search-guidance-label').hidden=choices.length===0;
fillOptions($('search-guidance-source'),choices.map(s=>[s.source_id,s.source_id]),'Aucune source associée');
drawMap();
fillOptions($('search-calibration').elements.observation_id,(session.events||[]).filter(e=>e.purpose==='CALIBRATION'&&e.quality?.eligible).map(e=>[e.id,`${e.source_id} · ${e.power_db} dB · ${e.captured_utc}`]),'Prendre un relevé de calibration admissible');for(const form of ['search-truth','search-confirm'])fillOptions($(form).elements.source_id,(session.sources||[]).map(s=>[s.source_id||s.id,s.source_id||s.id]),'Aucune source associée');controls();
}
function pose(f){return{x_m:Number(f.get('x_m')),y_m:Number(f.get('y_m')),accuracy_m:Number(f.get('accuracy_m')),provenance:'OPERATOR_DECLARED'};}
function submit(id,work){$(id).addEventListener('submit',e=>{e.preventDefault();const f=new FormData(e.target);action(()=>work(f));});}
submit('search-create',async f=>{const w=Number(f.get('width')),h=Number(f.get('height')),config={mode:'REAL',label:f.get('label'),bounds:{min_x_m:-w/2,max_x_m:w/2,min_y_m:-h/2,max_y_m:h/2}};if(Number(f.get('search_relevance'))||f.get('constraint_justification'))config.mission_constraints={search_relevance:Number(f.get('search_relevance')),justification:f.get('constraint_justification')};if(f.get('latitude_deg')!==''||f.get('longitude_deg')!==''){if(f.get('latitude_deg')===''||f.get('longitude_deg')==='')throw Error('Latitude et longitude requises ensemble');config.anchor={latitude_deg:Number(f.get('latitude_deg')),longitude_deg:Number(f.get('longitude_deg')),accuracy_m:Number(f.get('anchor_accuracy')),x_axis_bearing_deg:Number(f.get('x_axis_bearing_deg')),provenance:'OPERATOR_DECLARED'};}const created=await request('/api/search-missions',config);liveOnly=false;render(created);$('search-mission-setup').open=false;await missionList();});
function mission(){if(!session.id)throw Error('Créez une mission dans Mission et repère');return session.id;}
submit('search-measure',async f=>render(await request('/api/search-missions/measure',{id:mission(),position:pose(f),purpose:f.get('purpose')})));
submit('search-calibration',async f=>render(await request('/api/search-missions/calibration',{id:mission(),observation_id:f.get('observation_id'),known_distance_m:Number(f.get('known_distance_m'))})));
submit('search-truth',async f=>render(await request('/api/search-missions/truth',{id:mission(),source_id:f.get('source_id'),position:pose(f)})));
submit('search-confirm',async f=>render(await request('/api/search-missions/confirmation',{id:mission(),source_id:f.get('source_id'),status:f.get('status'),note:f.get('note')})));
$('search-refresh').onclick=()=>action(async()=>render(await request('/api/search-missions'+(session.id?'?id='+encodeURIComponent(session.id):''))));

root.addEventListener('online',()=>{$('search-feedback').textContent='Connexion rétablie. Actualisez les preuves.';});root.addEventListener('offline',()=>{liveFresh=false;connected=false;controls();drawMap();$('search-rf-coverage').innerHTML=coverageHTML(live.coverage,false);$('search-feedback').textContent='Hors ligne : dernières preuves conservées, aucune nouvelle mesure reçue.';});
api.update=state=>{if(typeof state?.connected==='boolean'&&connected!==state.connected){connected=state.connected;if(!connected)liveFresh=false;controls();drawMap();$('search-rf-coverage').innerHTML=coverageHTML(live.coverage,connected&&liveFresh);if(connected)refresh().then(missionList);}if(map&&!$('locate').hidden)map.invalidateSize();};
let archiveRequest=0, simulatedMissionId=null;
async function showArchive(id){
 const requestId=++archiveRequest;
 const result=$('lab-map-result');
 result.replaceChildren();
 simulatedMissionId=null;
 $('lab-map-sim-point').hidden=true;
 if(!id)return;
 try{
  const data=await request('/api/search-missions?id='+encodeURIComponent(id));
  if(requestId!==archiveRequest)return;
  const archive=data.mission||data;
  if(!['REPLAY','SIMULATED'].includes(archive.mode))throw Error('Provenance incompatible');
  if(archive.mode==='SIMULATED'){simulatedMissionId=id;$('lab-map-sim-point').hidden=false;}
  result.innerHTML=`<p><b>${esc(archive.mode)}</b> · ${esc(archive.label)} · ${(archive.events||[]).length} relevés historiques ou synthétiques.</p>${localSVG(archive)}<a class="button" href="/api/search-missions/report?id=${encodeURIComponent(id)}&format=html" target="_blank" rel="noopener">Ouvrir le rapport archivé</a>`;
 }catch(error){if(requestId===archiveRequest)result.textContent=error.message;}
}
$('lab-map-archive').onchange=event=>showArchive(event.target.value);
$('lab-map-create').onsubmit=async event=>{
 event.preventDefault();
 const form=event.currentTarget, button=event.submitter, data=new FormData(form);
 const mode=data.get('mode'), reference=data.get('source_mission_id');
 if(mode==='REPLAY'&&!reference){$('lab-map-result').textContent='Sélectionnez une mission REAL à relire.';return;}
 button.disabled=true;
 try{
  const mission=await request('/api/search-missions',{mode,label:data.get('label'),source_mission_id:mode==='REPLAY'?reference:undefined});
  await missionList();
  $('lab-map-archive').value=mission.id;
  await showArchive(mission.id);
 }catch(error){$('lab-map-result').textContent=error.message;}
 finally{button.disabled=false;}
};
$('lab-map-sim-point').onsubmit=async event=>{
 event.preventDefault();
 const id=simulatedMissionId;
 if(!id)return;
 const data=new FormData(event.currentTarget), button=event.submitter, feedback=$('lab-map-sim-feedback');
 button.disabled=true;
 feedback.textContent='';
 try{
  await request('/api/search-missions/measure',{id,position:{x_m:Number(data.get('x')),y_m:Number(data.get('y')),accuracy_m:1,provenance:'OPERATOR_DECLARED'},purpose:'VALIDATION'});
  if(id===simulatedMissionId)await showArchive(id);
 }catch(error){feedback.textContent=error.message;}
 finally{button.disabled=false;}
};
async function refresh(){if(!connected||busy||document.hidden||$('locate').hidden)return;try{const next=await request('/api/search-missions'+(session.id?'?id='+encodeURIComponent(session.id):''));render(next);}catch(e){liveFresh=false;render({...session,sources:(session.sources||[]).map(s=>({...s,zone:{...s.zone,status:'STALE'},freshness:'STALE'}))});$('search-feedback').textContent='Connexion interrompue : preuves historiques conservées, aucune zone actuelle validée.';}}
const timer=root.setInterval(refresh,15000);root.addEventListener('pagehide',()=>root.clearInterval(timer),{once:true});
render(session);
refresh();
})(typeof window!=='undefined'?window:globalThis);

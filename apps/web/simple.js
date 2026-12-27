(function (root) {
 'use strict';
 const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const number = value => typeof value === 'number' && Number.isFinite(value);
 const format = (value, digits = 1) => number(value) ? value.toLocaleString('fr-FR', {maximumFractionDigits: digits}) : '—';
 function humanizeError(value, context = 'receiver') {
  const text = String(value || '');
  if (/no pluto device|device not found|no device|usb.*(offline|disappear|disconnect)|carte.*(absente|introuvable)/i.test(text)) return 'La carte SDR n’est plus accessible. Vérifiez son état ; les relevés restent conservés.';
  if (/timeout|timed out|deadline|délai/i.test(text)) return 'La capture a été interrompue après une attente trop longue. Relancez un relevé lorsque la réception reprend.';
  if (/déjà en cours|already.*(running|progress)|wait.*capture/i.test(text)) return 'Un relevé est déjà en cours. Attendez la fin ou annulez-le avant de vous déplacer.';
  if (/origin|origine/i.test(text) && /point|relev|mesur|lock|verrou/i.test(text)) return 'L’origine est fixée pour cette série. Effacez les relevés avant de la modifier.';
  if (/x_m|y_m|coordinate|coordonnée|hors limites|finite number/i.test(text)) return 'Vérifiez la position : indiquez des coordonnées en mètres comprises entre −10 000 et 10 000.';
  if (/running.*pluto|démarrer.*réception|fresh.*receiver|réception.*(arrêt|ancienne)/i.test(text)) return 'Reprenez l’écoute et attendez une nouvelle capture avant de mesurer.';
  return context === 'receiver' ? 'Réception indisponible. Consultez l’interface complète pour les détails.' : 'Cette action n’a pas pu être effectuée. Consultez l’interface complète pour les détails.';
 }
 function nextError(currentKind, receiverError) {
  if (receiverError) return {kind:'receiver', message:humanizeError(receiverError)};
  if (currentKind === 'receiver' || currentKind === 'network') return {kind:null, message:''};
  return null;
 }
 function model(state, offline = false) {
  const receiver = state?.receiver || {}, session = state?.session || {}, collection = session.collection || {};
  const waiting = collection.status === 'WAITING_FOR_CAPTURE';
  const usable = !offline && state?.mode === 'REAL' && receiver.running === true && !receiver.stale && !receiver.last_error;
  return {usable, waiting, running: receiver.running === true,
   status: offline ? 'Connexion interrompue' : receiver.last_error ? 'Récepteur à vérifier' : receiver.stale ? 'Dernière capture ancienne' : receiver.running ? 'Écoute radio active' : 'Écoute arrêtée',
   button: waiting ? 'Mesure en cours…' : !usable ? 'Réception nécessaire' : 'Mesurer ici',
   progress: waiting ? `Restez immobile · ${Math.min(3, Math.max(0, collection.collected_captures || 0))} / ${collection.target_captures || 3} captures` : collection.status === 'ERROR' ? humanizeError(collection.last_error) : '',
   points: (session.points || []).filter(p => number(p.x_m) && number(p.y_m) && number(p.power_relative_db)),
   analysis: session.analysis?.message || 'Aucun relevé enregistré. Commencez au point 0, 0.'};
 }
 function pointColor(point, points) {
  if (!points.length || !number(point.power_relative_db)) return '#4b88ad';
  const values = points.map(p => p.power_relative_db).filter(number), min = Math.min(...values), max = Math.max(...values);
  return max - min >= 1.5 && point.power_relative_db >= max - .5 ? '#b65a19' : '#4b88ad';
 }
 function localPlan(points) {
  const width = 700, height = 450, pad = 65;
  let max = Math.max(3, ...points.flatMap(p => [Math.abs(p.x_m), Math.abs(p.y_m)]));
  max = Math.ceil(max * 1.25);
  const scale = Math.min((width - 2*pad)/(2*max), (height - 2*pad)/(2*max));
  const x = value => width/2 + value*scale, y = value => height/2 - value*scale;
  const step = Math.max(1, Math.ceil(max/5));
  let grid = '';
  for (let n = -Math.floor(max/step)*step; n <= max; n += step) {
   grid += `<path d="M${x(n)} ${pad/2}V${height-pad/2}M${pad/2} ${y(n)}H${width-pad/2}" stroke="${n === 0 ? '#b5c8d4' : '#d7e2e8'}" stroke-width="${n === 0 ? 1.4 : 1}"/>`;
   if (n !== 0) grid += `<text x="${x(n)}" y="${height/2+18}" text-anchor="middle" fill="#718997" font-size="10">${n}</text><text x="${width/2-9}" y="${y(n)-5}" text-anchor="end" fill="#718997" font-size="10">${n}</text>`;
  }
  const dots = points.map((p, index) => `<g><title>Relevé ${index+1} : ${escape(format(p.power_relative_db))} dB relatifs, position ${escape(format(p.x_m))}, ${escape(format(p.y_m))} m</title><circle cx="${x(p.x_m)}" cy="${y(p.y_m)}" r="9" fill="${pointColor(p, points)}" stroke="white" stroke-width="3"/><text x="${x(p.x_m)+13}" y="${y(p.y_m)-12}" fill="#173148" font-size="12" font-weight="600">${index+1}</text></g>`).join('');
  const empty = points.length ? '' : `<text x="350" y="126" text-anchor="middle" fill="#557589" font-size="15">Le premier relevé apparaîtra ici</text><text x="350" y="148" text-anchor="middle" fill="#708a99" font-size="12">L’origine du plan est votre point de départ.</text>`;
  return `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Positions de réception sur un plan en mètres"><rect width="700" height="450" fill="#eaf0f3"/>${grid}<text x="350" y="23" text-anchor="middle" font-size="11" fill="#527186">Avant (+)</text><text x="670" y="244" text-anchor="end" font-size="11" fill="#527186">Droite (+)</text><circle cx="350" cy="225" r="3" fill="#718997"/>${empty}${dots}<text x="38" y="425" fill="#527186" font-size="11">Graduations en mètres</text></svg>`;
 }
 function geographicPoint(origin, point) {
  if (!origin || !number(origin.latitude_deg) || !number(origin.longitude_deg)) return null;
  const cosine = Math.cos(origin.latitude_deg * Math.PI / 180);
  if (Math.abs(cosine) < .01) return null;
  return [origin.latitude_deg + point.y_m/111320, origin.longitude_deg + point.x_m/(111320*cosine)];
 }
 function mount() {
  const $ = id => document.getElementById(id);
  let current = null, offline = false, disposed = false, timer = null, controller = null, busy = false, locating = false, errorKind = null, map = null, layer = null, view = 'plan', fittedOrigin = '';
  const showError = (value, kind = 'action') => { errorKind = value ? kind : null; $('error').textContent = value || ''; $('error').hidden = !value; };
  async function request(url, body, signal) {
   const response = await fetch(url, {method: body === undefined ? 'GET' : 'POST', headers: body === undefined ? {} : {'Content-Type':'application/json'}, body: body === undefined ? undefined : JSON.stringify(body), signal});
   const data = await response.json();
   if (!response.ok) throw Error(data.error || 'Le serveur n’a pas pu effectuer cette action.');
   return data;
  }
  function drawMap(m) {
   $('local-plan').innerHTML = localPlan(m.points);
   if (view !== 'map') return;
   if (!root.L) { $('geographic-map').textContent = 'Carte indisponible. Le plan local reste utilisable.'; return; }
   if (!map) {
    map = root.L.map('geographic-map', {zoomControl:true}).setView([46.6,2.4], 5);
    root.L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom:19, attribution:'© OpenStreetMap'}).addTo(map);
    layer = root.L.layerGroup().addTo(map);
   }
   map.invalidateSize(); layer.clearLayers();
   const origin = current?.session?.origin;
   if (!origin || !number(origin.latitude_deg) || !number(origin.longitude_deg)) return;
   const key = `${origin.latitude_deg},${origin.longitude_deg}`;
   if (key !== fittedOrigin) { map.setView([origin.latitude_deg,origin.longitude_deg], 19); fittedOrigin = key; }
   if (number(origin.accuracy_m) && origin.accuracy_m > 0) {
    root.L.circle([origin.latitude_deg,origin.longitude_deg], {radius:origin.accuracy_m,color:'#718fa1',weight:1,dashArray:'4 4',fillColor:'#b9ceda',fillOpacity:.13})
     .bindTooltip(`Incertitude de l’origine du plan : ${escape(format(origin.accuracy_m))} m. Ce cercle ne localise pas un émetteur.`).addTo(layer);
   }
   root.L.circleMarker([origin.latitude_deg,origin.longitude_deg], {radius:4,color:'#527186',fillOpacity:1}).bindTooltip('Origine déclarée du plan').addTo(layer);
   m.points.forEach((point,index) => {
    const position = geographicPoint(origin, point); if (!position) return;
    root.L.circleMarker(position, {radius:7,color:'#fff',weight:2,fillColor:pointColor(point,m.points),fillOpacity:1})
     .bindTooltip(`Relevé ${index+1} · ${escape(format(point.power_relative_db))} dB relatifs`).addTo(layer);
   });
  }
  function render() {
   const m = model(current, offline), receiver = current?.receiver || {}, modules = current?.modules || {}, origin = current?.session?.origin;
   $('live-status').textContent = m.status;
   $('live-dot').className = 'dot ' + (m.usable ? 'live' : 'warning');
   $('measure').textContent = m.button; $('measure').disabled = !m.usable || m.waiting || busy || locating;
   $('pose-fields').disabled = m.waiting || busy;
   $('collection').textContent = m.progress; $('cancel').hidden = !m.waiting;
   $('cancel').disabled = busy;
   $('analysis').textContent = m.analysis;
   $('listen').textContent = m.running ? 'Suspendre l’écoute' : 'Reprendre l’écoute';
   $('listen').disabled = offline || !current || busy || m.waiting;
   $('reset').disabled = !current || busy || m.waiting || !m.points.length;
   $('locate').disabled = busy || locating || m.waiting || m.points.length > 0;
   $('locate').title = m.points.length ? 'Effacez les relevés pour modifier l’origine de cette série.' : 'Positionner l’origine avant le premier relevé';
   $('sensor-sdr').textContent = offline ? 'Connexion interrompue' : m.status;
   $('sdr-detail').textContent = number(receiver.capture_duration_s) ? `Captures de ${format(receiver.capture_duration_s*1000,0)} ms · pauses de ${format(receiver.interval_s)} s` : 'Réception par captures intermittentes';
   const decoded = modules.sdr_ble || {};
   if (m.usable && decoded.status === 'READY' && number(decoded.decoded_crc_packets)) $('sdr-detail').textContent += ` · ${format(decoded.decoded_crc_packets,0)} paquets BLE validés sur la capture analysée`;
   const wifi = modules.wifi || {}, ble = modules.bluetooth || {};
   $('sensor-wifi').textContent = offline ? 'Connexion interrompue' : wifi.status === 'OBSERVED' && number(wifi.count) ? `${format(wifi.count,0)} enregistrements` : 'Non disponible';
   $('sensor-ble').textContent = offline ? 'Connexion interrompue' : ble.status === 'OBSERVED' && number(ble.count) ? `${format(ble.count,0)} annonceurs` : 'Non disponible';
   $('freshness').textContent = offline ? 'Dernières données conservées · connexion interrompue' : number(receiver.age_s) ? `Dernière capture : il y a ${format(receiver.age_s,0)} s` : 'En attente d’une capture réelle';
   $('history').innerHTML = m.points.length ? `<ol aria-label="Derniers relevés">${m.points.slice(-4).map((p,index) => `<li>Relevé ${m.points.length-Math.min(m.points.length,4)+index+1}<span>${escape(format(p.x_m))}, ${escape(format(p.y_m))} m · ${escape(format(p.power_relative_db))} dB</span></li>`).join('')}</ol>` : '';
   $('origin-note').textContent = (origin ? `Origine du plan : ${format(origin.latitude_deg,5)}, ${format(origin.longitude_deg,5)}. Incertitude déclarée : ${format(origin.accuracy_m)} m. Les axes du plan doivent être orientés vers l’est et le nord pour correspondre à la carte.` : 'Sans localisation : le plan utilise des mètres par rapport au point de départ.') + (m.points.length ? ' Pour modifier l’origine, effacez d’abord les relevés.' : '');
   $('map-note').textContent = view === 'map' && !origin ? 'Positionnez le plan pour afficher les relevés sur la carte.' : 'Les points représentent la position de l’antenne, pas celle d’une personne.';
   drawMap(m);
  }
  async function poll() {
   if (disposed || document.hidden) return;
   clearTimeout(timer); controller?.abort(); const ownController = new AbortController(); controller = ownController;
   try {
    const updated = await request('/api/field',undefined,ownController.signal);
    if (disposed || controller !== ownController) return;
    current = updated; offline = false;
    if (!busy) { const error = nextError(errorKind,current.receiver?.last_error); if (error) showError(error.message,error.kind); }
   }
   catch (error) { if (error.name !== 'AbortError' && !disposed && controller === ownController) { offline = true; showError('Connexion au serveur interrompue. Vérifiez que DORaM est lancé.','network'); } }
   if (!disposed && controller === ownController) { render(); if (!document.hidden) timer = setTimeout(poll, 2000); }
  }
  async function action(url, body) {
   if (busy || disposed) return;
   busy = true; showError(''); render();
   try { await request(url, body); }
   catch (error) { if (!disposed) showError(humanizeError(error.message,'action')); }
   finally { busy = false; if (!disposed) await poll(); }
  }
  $('measure-form').addEventListener('submit', event => { event.preventDefault(); const x = Number($('x-m').value), y = Number($('y-m').value); if (number(x) && number(y) && Math.abs(x) <= 10000 && Math.abs(y) <= 10000) action('/api/field/measure',{x_m:x,y_m:y}); });
  $('listen').addEventListener('click', () => action(`/api/pluto/${current?.receiver?.running ? 'stop' : 'start'}`,{}));
  $('cancel').addEventListener('click', () => action('/api/field/cancel',{}));
  $('reset').addEventListener('click', () => action('/api/field/reset',{}));
  function chooseView(value) { view=value; $('local-plan').hidden=value!=='plan'; $('geographic-map').hidden=value!=='map'; $('view-plan').setAttribute('aria-pressed',String(value==='plan')); $('view-map').setAttribute('aria-pressed',String(value==='map')); render(); }
  $('view-plan').addEventListener('click', () => chooseView('plan'));
  $('view-map').addEventListener('click', () => chooseView('map'));
  $('locate').addEventListener('click', () => {
   if (locating || busy || model(current).waiting || model(current).points.length) return;
   if (!navigator.geolocation) { showError('La localisation du navigateur est indisponible. Le plan local reste utilisable.'); return; }
   locating=true;render();
   navigator.geolocation.getCurrentPosition(position => {
    locating=false;if(disposed)return;
    action('/api/field/origin',{latitude_deg:position.coords.latitude,longitude_deg:position.coords.longitude,accuracy_m:position.coords.accuracy});
   }, () => { locating=false;if(disposed)return;render();showError('Position non obtenue. Utilisez le plan local en mètres.'); }, {enableHighAccuracy:true,timeout:12000,maximumAge:0});
  });
  function visibility() { if (document.hidden) { clearTimeout(timer);controller?.abort(); } else poll(); }
  function unmount() { disposed=true;clearTimeout(timer);controller?.abort();map?.remove();document.removeEventListener('visibilitychange',visibility);root.removeEventListener('pagehide',unmount); }
  document.addEventListener('visibilitychange',visibility);root.addEventListener('pagehide',unmount);
  poll(); return unmount;
 }
 root.DoramSimple = {model,pointColor,localPlan,geographicPoint,humanizeError,nextError,mount};
 if (typeof document !== 'undefined') mount();
})(typeof window !== 'undefined' ? window : globalThis);

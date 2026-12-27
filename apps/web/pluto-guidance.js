'use strict';
(() => {
  const finite = value => typeof value === 'number' && Number.isFinite(value);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num = (value, digits=1) => finite(value) ? value.toLocaleString('fr-FR',{maximumFractionDigits:digits}) : 'Inconnue';
  const list = value => Array.isArray(value) ? value : [];
  let current = null;

  function render() {
    return `<section class="panel pluto-guidance" id="pluto-guidance"><div class="panel-head"><h2>Se déplacer pour comparer les signaux</h2><span class="chip">ESSAI LOCAL</span></div>
      <p>Les coordonnées ci-dessous décrivent la position de <strong>l’antenne</strong>, dans un repère local en mètres. Elles ne sont pas un GPS et ne localisent pas une personne. Aucun ordre n’est envoyé au drone.</p>
      <details class="guidance-setup" open><summary>1. Choisir la bande et l’antenne de cet essai</summary>
      <form id="guidance-config-form"><div class="guidance-fields">
      <label>Fréquence centrale · MHz<input id="guidance-frequency" type="number" min="2400" max="2484" step="0.001" value="2402" required></label>
      <label>Largeur analysée · MHz<input id="guidance-bandwidth" type="number" min="0.03" max="20" step="0.01" value="2" required></label>
      <label>Antenne utilisée<select id="guidance-antenna"><option value="Plate noire 1.3–10 GHz">Plate noire · 1,3–10 GHz annoncés</option><option value="Plate bleue 13 MHz–10 GHz annoncés">Plate bleue · bande annoncée à vérifier</option><option value="UWB 2.4–10.5 GHz">Troisième plate UWB · 2,4–10,5 GHz annoncés</option></select></label>
      <label>Source de référence<input id="guidance-source" maxlength="120" placeholder="Ex. balise de test identifiée"></label></div>
      <label class="guidance-check"><input id="guidance-controlled" type="checkbox">Je teste une source identifiée et contrôlée. Une fréquence seule ne prouve pas cette identité.</label>
      <p class="guidance-hint">Ce choix analyse une bande des captures existantes ; il ne règle pas la fréquence de la radio. Une bande hors capture sera refusée. Changer la configuration recommence la série de points.</p>
      <button class="button secondary" type="submit" id="guidance-configure">Commencer cette série de mesures</button></form></details>
      <form id="guidance-point-form"><h3>2. Mesurer à la position actuelle de l’antenne</h3><div class="guidance-fields">
      <label>X local · m<input id="guidance-x" type="number" step="0.1" value="0" required></label>
      <label>Y local · m<input id="guidance-y" type="number" step="0.1" value="0" required></label>
      <label>Orientation locale · degrés<input id="guidance-heading" type="number" min="0" max="359.9" step="0.1" value="0" required></label>
      <label>Distance de référence · m (facultatif)<input id="guidance-known-distance" type="number" min="0.1" step="0.1" placeholder="Uniquement si mesurée"></label></div>
      <p class="guidance-hint">0° regarde vers +Y local, pas nécessairement vers le nord. Garder la même orientation pendant les déplacements. Pour tester une rotation, faire une série séparée.</p>
      <p class="guidance-hint">La mesure collecte automatiquement trois nouvelles captures après cette déclaration de position. Rester immobile et garder l’orientation jusqu’à la fin, puis se déplacer. Le niveau vient du serveur, jamais d’une valeur saisie ici. La position reste déclarée par l’opérateur.</p>
      <button class="button" type="submit" id="guidance-add-point">Mesurer ici — rester immobile</button>
      <button class="button secondary" type="button" id="guidance-cancel" hidden>Annuler la mesure avant de déplacer l’antenne</button></form>
      <p id="guidance-message" role="status" aria-live="polite">Connexion aux mesures de guidage…</p><div id="guidance-result"></div></section>`;
  }

  const collecting = state => state?.collection?.status === 'WAITING_FOR_CAPTURE';
  function currentAnalysis(state) {
    return !state?.last_error && !['WAITING_FOR_CAPTURE','ERROR','CANCELLED'].includes(state?.collection?.status)
      && !['STALE','AWAITING_NEW_POINT'].includes(state?.analysis?.status);
  }
  function suggestionOf(state) {
    const analysis = state?.analysis || {}, suggestion = analysis.suggestion;
    if (state?.session?.controlled_source !== true || !suggestion || !finite(suggestion.x_m) || !finite(suggestion.y_m)) return null;
    if (!currentAnalysis(state) || analysis.status !== 'EXPERIMENTAL_GUIDANCE') return null;
    return suggestion;
  }

  function map(state) {
    const points = list(state?.points).filter(p => p && p.mode !== 'SIMULATED' && finite(p.x_m) && finite(p.y_m) && finite(p.power_db)).slice(-200);
    if (!points.length) return '<p class="guidance-hint">La carte locale apparaîtra après le premier relevé réel associé à une position.</p>';
    const suggestion = suggestionOf(state), all = suggestion ? [...points,suggestion] : points;
    const minX=Math.min(...all.map(p=>p.x_m)),maxX=Math.max(...all.map(p=>p.x_m)),minY=Math.min(...all.map(p=>p.y_m)),maxY=Math.max(...all.map(p=>p.y_m));
    const span=Math.max(2,maxX-minX,maxY-minY), cx=(minX+maxX)/2,cy=(minY+maxY)/2;
    // Keep the same pixels/metre on both axes: a square metre stays square.
    const x=value=>255+(value-cx)*270/span, y=value=>190-(value-cy)*270/span;
    const last=points.at(-1);
    const marks=points.map(p=>`<g><circle cx="${x(p.x_m).toFixed(2)}" cy="${y(p.y_m).toFixed(2)}" r="5" fill="#245e88"/><title>Antenne X ${num(p.x_m)} m, Y ${num(p.y_m)} m ; niveau ${num(p.power_db)} dB relatifs</title><text x="${(x(p.x_m)+8).toFixed(2)}" y="${(y(p.y_m)-7).toFixed(2)}">${esc(num(p.power_db))} dB</text></g>`).join('');
    const next=suggestion?`<line x1="${x(last.x_m).toFixed(2)}" y1="${y(last.y_m).toFixed(2)}" x2="${x(suggestion.x_m).toFixed(2)}" y2="${y(suggestion.y_m).toFixed(2)}" stroke="#b36727" stroke-width="2" stroke-dasharray="6 4"/><circle cx="${x(suggestion.x_m).toFixed(2)}" cy="${y(suggestion.y_m).toFixed(2)}" r="8" fill="none" stroke="#b36727"/><text x="20" y="383" fill="#874c22">Cercle orange : prochain point d’essai, pas une personne trouvée.</text>`:'';
    return `<svg class="guidance-map" viewBox="0 0 510 405" role="img" aria-label="Positions locales déclarées de l’antenne et niveaux radio mesurés"><path d="M50 30V325H480" fill="none" stroke="#becbd2"/><text x="20" y="20">+Y local ↑</text><text x="350" y="353">+X local →</text>${marks}${next}<text x="20" y="400">Positions de l’antenne · aucun GPS de l’émetteur</text></svg>`;
  }

  function renderState(state) {
    state = state || {};
    const analysis=state.analysis || {}, session=state.session, suggestion=suggestionOf(state), collection=state.collection || {};
    let result=state.last_error?`<p class="guidance-error" role="alert">${esc(state.last_error)}</p>`:'';
    if (!session) return result+'<p>Commencer une série pour relier les captures réelles aux positions de l’antenne.</p>';
    result+=`<p class="guidance-session"><strong>Série :</strong> ${esc(session.source_label || 'Source non identifiée')} · ${num(session.frequency_hz/1e6,3)} MHz · ${esc(session.antenna_label)}</p>`;
    if (collecting(state)) result+=`<div class="guidance-collection" role="status"><strong>Mesure en cours : ${num(collection.collected_captures,0)} / ${num(collection.target_captures,0)} captures.</strong><p>Rester immobile à X ${num(collection.pose?.x_m)} m, Y ${num(collection.pose?.y_m)} m, orientation ${num(collection.pose?.heading_deg)}°. Les captures antérieures à la demande ne sont pas utilisées. Attendre la fin avant de déplacer l’antenne, ou annuler.</p></div>`;
    if (collection.status==='COMPLETE') result+='<p class="guidance-complete">Mesure à ce point terminée : trois nouvelles captures collectées. Tu peux préparer le point suivant.</p>';
    if (collection.status==='ERROR') result+=`<p class="guidance-error" role="alert"><strong>Mesure interrompue.</strong> ${esc(collection.last_error || 'Vérifier la réception puis relancer à la position déclarée.')} Les points précédents restent visibles ; aucune ancienne suggestion n’est réutilisée.</p>`;
    if (collection.status==='CANCELLED') result+='<p class="guidance-warning">Mesure annulée. Déclarer la nouvelle position avant de relancer.</p>';
    if (session.controlled_source !== true) result+='<p class="guidance-warning">Source non confirmée : la bande peut contenir plusieurs émetteurs. Aucun guidage vers un appareil n’est validé.</p>';
    result+=`<div class="guidance-summary"><h3>${suggestion?'Prochain point de mesure proposé':'Mesures à compléter'}</h3><p>${esc(analysis.reason || 'Collecter des captures comparables depuis plusieurs positions.')}</p>`;
    if (suggestion) result+=`<p class="guidance-next"><strong>${esc(suggestion.label || 'Essai de déplacement')}</strong> · X ${num(suggestion.x_m)} m, Y ${num(suggestion.y_m)} m</p><p>Suggestion expérimentale pour échantillonner le signal ; vérifier le terrain et les obstacles avant tout déplacement.</p>`;
    const gradient=list(analysis.gradient_db_per_m);
    if (currentAnalysis(state) && gradient.length===2 && gradient.every(finite)) result+=`<p>Variation locale estimée : X ${num(gradient[0],2)} ; Y ${num(gradient[1],2)} dB/m. Ce gradient ne donne pas une direction certaine vers l’émetteur.</p>`;
    const distanceValid=currentAnalysis(state) && finite(analysis.distance_m);
    result+=`<p>Distance : <strong>${distanceValid?num(analysis.distance_m)+' m · modèle calibré conditionnel':'inconnue sans calibration et mesure actuelle exploitables'}</strong>.</p>`;
    const interval=list(analysis.distance_interval_m);
    if (distanceValid && interval.length===2 && interval.every(finite)) result+=`<p>Intervalle conditionnel : ${num(interval[0])} à ${num(interval[1])} m ; les réflexions et obstacles peuvent invalider le modèle.</p>`;
    result+=`<p>GPS de l’émetteur : inconnu. Présence humaine : non établie.</p></div>${map(state)}`;
    if (list(analysis.limits).length) result+=`<details><summary>Conditions du calcul</summary><ul>${analysis.limits.slice(0,12).map(v=>`<li>${esc(v)}</li>`).join('')}</ul></details>`;
    return result;
  }

  const node = id => document.getElementById(id);
  const live = state => current === state && !state.abort.signal.aborted;
  const value = id => node(id)?.value ?? '';
  function fieldNumber(id, optional=false) {
    const text=String(value(id)).trim();
    if (!text && optional) return null;
    const result=Number(text);
    if (!text || !finite(result)) throw new Error('Une valeur numérique finie est nécessaire pour les coordonnées et fréquences.');
    return result;
  }
  function paint(state, data) {
    if (!live(state)) return;
    state.data=data;
    const result=node('guidance-result');if(result) result.innerHTML=renderState({...data,last_error:state.requestError || data.last_error});
    const configure=node('guidance-configure'), add=node('guidance-add-point'), cancel=node('guidance-cancel'), pending=collecting(data);
    if(configure) configure.disabled=state.busy || pending;
    if(add) add.disabled=state.busy || pending || !data.session;
    if(cancel){cancel.hidden=!pending;cancel.disabled=state.busy;}
    for (const id of ['guidance-frequency','guidance-bandwidth','guidance-antenna','guidance-source','guidance-controlled','guidance-x','guidance-y','guidance-heading','guidance-known-distance']) {
      const field=node(id);if(field)field.disabled=state.busy || pending;
    }
    if(state.requestError) message(state,state.requestError,true);
    else if(pending) message(state,`Rester immobile : ${num(data.collection.collected_captures,0)} / ${num(data.collection.target_captures,0)} nouvelles captures reçues.`);
    else if(data.collection?.status==='COMPLETE') message(state,'Mesure terminée : trois nouvelles captures reçues.');
    else if(data.collection?.status==='ERROR') message(state,data.collection.last_error || 'Mesure interrompue.',true);
  }
  function message(state,text,error=false) {
    if(!live(state)) return;
    const output=node('guidance-message');if(output){output.textContent=text;output.className=error?'guidance-error':'';}
  }
  async function request(state,path='',body) {
    const response=await fetch('/api/pluto/guidance'+path,{signal:state.abort.signal,cache:'no-store',...(body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});
    const data=await response.json();
    if(!response.ok) throw new Error(data.error || `Erreur HTTP ${response.status}`);
    return data;
  }
  function schedule(state) {
    clearTimeout(state.timer);
    if(live(state) && !document.hidden) state.timer=setTimeout(()=>poll(state),5000);
  }
  async function poll(state) {
    if(!live(state) || state.polling || document.hidden) return;
    state.polling=true;
    try {const data=await request(state);if(live(state)){state.requestError=null;paint(state,data);if(!state.hasMessage && !data.collection?.status)message(state,'Mesures réelles associées aux positions déclarées.');}}
    catch(error){if(live(state)){state.requestError=error.message;paint(state,state.data || {});}}
    finally{state.polling=false;schedule(state);}
  }
  async function submit(state,path,makeBody) {
    if(!live(state) || state.busy) return;
    if(collecting(state.data) && path!=='/cancel') return;
    state.busy=true;paint(state,state.data || {});
    try {
      const body=makeBody(), data=await request(state,path,body);
      if(live(state)){state.requestError=null;paint(state,data);state.hasMessage=true;if(path==='/configure')message(state,'Nouvelle série démarrée. Les positions seront celles que tu déclares.');else if(path==='/cancel')message(state,'Mesure annulée. Déclarer la nouvelle position avant de relancer.');}
    }catch(error){if(live(state)){state.hasMessage=true;state.requestError=error.message;paint(state,state.data || {});}}
    finally{state.busy=false;if(live(state))paint(state,state.data || {});}
  }
  function mount() {
    unmount();
    if(!node('pluto-guidance')) return;
    const state={abort:new AbortController(),timer:null,data:null,busy:false,polling:false,hasMessage:false,requestError:null};current=state;
    state.visibility=()=>{clearTimeout(state.timer);if(!document.hidden)poll(state);};
    document.addEventListener('visibilitychange',state.visibility);
    state.configure=event=>{event.preventDefault();return submit(state,'/configure',()=>({frequency_hz:fieldNumber('guidance-frequency')*1e6,bandwidth_hz:fieldNumber('guidance-bandwidth')*1e6,antenna_label:value('guidance-antenna'),source_label:value('guidance-source'),controlled_source:node('guidance-controlled')?.checked===true}));};
    state.point=event=>{event.preventDefault();return submit(state,'/point',()=>({x_m:fieldNumber('guidance-x'),y_m:fieldNumber('guidance-y'),heading_deg:fieldNumber('guidance-heading'),known_distance_m:fieldNumber('guidance-known-distance',true)}));};
    state.cancel=()=>submit(state,'/cancel',()=>({}));
    node('guidance-config-form')?.addEventListener('submit',state.configure);
    node('guidance-point-form')?.addEventListener('submit',state.point);
    node('guidance-cancel')?.addEventListener('click',state.cancel);
    poll(state);
  }
  function unmount() {
    if(!current)return;
    const state=current;current=null;state.abort.abort();clearTimeout(state.timer);
    document.removeEventListener('visibilitychange',state.visibility);
    node('guidance-config-form')?.removeEventListener('submit',state.configure);
    node('guidance-point-form')?.removeEventListener('submit',state.point);
    node('guidance-cancel')?.removeEventListener('click',state.cancel);
  }
  window.DoramPlutoGuidance={render,renderState,mount,unmount};
})();

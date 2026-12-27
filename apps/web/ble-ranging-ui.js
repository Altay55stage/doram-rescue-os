/* Receiver positions and conditional ranges from recorded USRP observations. */
(function(global){
  'use strict';
  const $=id=>document.getElementById(id);
  const finite=n=>typeof n==='number'&&Number.isFinite(n);
  const list=n=>Array.isArray(n)?n:[];
  const esc=n=>String(n??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fmt=(n,d=1)=>finite(n)?n.toLocaleString('fr-FR',{maximumFractionDigits:d}):'—';
  let current=null;
  const saved={points:[],result:null,source:'',frequency:''};
  function plot(observations=[],ranges=[],position=null){
    const points=list(observations).filter(p=>finite(p.x_m)&&finite(p.y_m));
    const rings=list(ranges).filter(p=>finite(p.x_m)&&finite(p.y_m)&&finite(p.lower_m)&&finite(p.upper_m)&&p.lower_m>=0&&p.upper_m>=p.lower_m);
    const target=position&&finite(position.x_m)&&finite(position.y_m)?position:null;
    const coords=points.map(p=>[p.x_m,p.y_m]);if(target)coords.push([target.x_m,target.y_m]);
    if(!coords.length)coords.push([0,0]);
    const cx=(Math.min(...coords.map(p=>p[0]))+Math.max(...coords.map(p=>p[0])))/2;
    const cy=(Math.min(...coords.map(p=>p[1]))+Math.max(...coords.map(p=>p[1])))/2;
    let half=Math.max(4,...coords.flatMap(p=>[Math.abs(p[0]-cx),Math.abs(p[1]-cy)]));
    rings.forEach(r=>{half=Math.max(half,Math.abs(r.x_m-cx)+Math.min(200,r.upper_m),Math.abs(r.y_m-cy)+Math.min(200,r.upper_m));});
    half*=1.15;const scale=225/half,px=x=>300+(x-cx)*scale,py=y=>265-(y-cy)*scale;
    const sx=x=>Number(x.toFixed(3));
    let svg='<svg class="brg-plot" viewBox="0 0 600 540" role="img" aria-label="Plan des positions mesurées de l’antenne et des distances conditionnelles"><defs><clipPath id="brg-clip"><rect x="58" y="20" width="484" height="490"/></clipPath></defs><rect class="brg-ground" x="58" y="20" width="484" height="490"/>';
    for(let i=-2;i<=2;i++){
      const x=300+i*100,y=265+i*100;
      svg+=`<path class="brg-grid" d="M${x} 20V510 M58 ${y}H542"/><text class="brg-axis" x="${x}" y="528" text-anchor="middle">${esc(fmt(cx+i*100/scale))}</text><text class="brg-axis" x="50" y="${y+4}" text-anchor="end">${esc(fmt(cy-i*100/scale))}</text>`;
    }
    svg+='<text class="brg-axis" x="540" y="528">x (m)</text><text class="brg-axis" x="61" y="14">y (m)</text><g clip-path="url(#brg-clip)">';
    rings.forEach(r=>{
      const x=sx(px(r.x_m)),y=sx(py(r.y_m)),ro=sx(Math.min(r.upper_m,200)*scale),ri=sx(Math.min(r.lower_m,200)*scale);
      svg+=`<path class="brg-annulus" fill-rule="evenodd" d="M${x-ro} ${y}a${ro} ${ro} 0 1 0 ${2*ro} 0a${ro} ${ro} 0 1 0 ${-2*ro} 0 M${x-ri} ${y}a${ri} ${ri} 0 1 0 ${2*ri} 0a${ri} ${ri} 0 1 0 ${-2*ri} 0"/><circle class="brg-range" cx="${x}" cy="${y}" r="${sx(Math.min(200,r.distance_m||0)*scale)}"/>`;
    });
    points.forEach((p,i)=>{svg+=`<circle class="brg-receiver" cx="${sx(px(p.x_m))}" cy="${sx(py(p.y_m))}" r="5"><title>Mesure ${i+1} : antenne (${esc(fmt(p.x_m))}, ${esc(fmt(p.y_m))}) m, ${esc(fmt(p.relative_power_db))} dB relatifs</title></circle><text class="brg-point-label" x="${sx(px(p.x_m)+9)}" y="${sx(py(p.y_m)-9)}">${i+1}</text>`;});
    if(target)svg+=`<path class="brg-target" d="M${sx(px(target.x_m)-8)} ${sx(py(target.y_m))}h16 M${sx(px(target.x_m))} ${sx(py(target.y_m)-8)}v16"><title>Position calculée sous hypothèses, pas une présence humaine confirmée</title></path>`;
    svg+='</g></svg>';
    if(!points.length)svg+='<p class="brg-empty">Le plan attend une position renseignée de l’antenne. Aucune direction de signal n’est inventée.</p>';
    if(rings.some(r=>r.upper_m>200))svg+='<p>Affichage des rayons limité à 200 m ; les valeurs complètes restent dans le tableau.</p>';
    return svg;
  }
  function renderResult(result,points=[]){
    const observations=list(result?.observations).length?result.observations:points;
    const ranges=list(result?.ranges);
    const position=result?.position;
    const labels={NEEDS_CALIBRATION:'Calibration nécessaire',CALIBRATED_RANGE:'Distances conditionnelles calculées',POSITION_ESTIMATED:'Position calculée sous hypothèses',INSUFFICIENT_GEOMETRY:'Distances disponibles · positions d’antenne insuffisantes',INVALID_CALIBRATION:'Calibration non exploitable'};
    let html=`<div class="brg-result-head"><h3>${esc(labels[result?.status]||'Positions de mesure')}</h3><span>${observations.length} mesure(s)</span></div><div class="brg-result-grid"><div>${plot(observations,ranges,position)}<p class="brg-legend"><span class="brg-key-receiver">●</span> Position renseignée de l’antenne <span class="brg-key-range">◯</span> Distance conditionnelle ${position?'<span class="brg-key-target">+</span> Source calculée':''}</p></div><div class="brg-result-copy">`;
    if(result?.model){const m=result.model;html+=`<h4>Modèle calibré sur cette source</h4><p>P(d) = A − 10 n log₁₀(d)</p><dl><div><dt>A à 1 m</dt><dd>${fmt(m.reference_power_db)} dB relatifs</dd></div><div><dt>Exposant n</dt><dd>${fmt(m.n,2)}</dd></div><div><dt>Résidu de calibration</dt><dd>${fmt(m.rmse_db)} dB</dd></div></dl><p>Les couronnes montrent une plage de sensibilité du modèle. Ce n’est pas un intervalle de confiance à 95 %.</p>`;}
    else html+='<h4>Ce que montre le plan</h4><p>Chaque point représente une position de l’antenne que tu renseignes. Le niveau radio vient du fichier USRP. Sans calibration, aucune distance en mètres ni position de source n’est calculée.</p>';
    if(position)html+=`<p><strong>Source calculée : (${fmt(position.x_m)} ; ${fmt(position.y_m)}) m.</strong><br>Résidu des distances : ${fmt(position.residual_rms_m)} m. À vérifier sur le terrain ; ce résultat ne confirme pas une personne.</p>`;
    html+='<p>Une seule position fournit au mieux une couronne, jamais une direction. Pour croiser les distances, déplacer l’antenne à au moins trois positions non alignées pendant que la source reste immobile.</p></div></div>';
    if(observations.length){html+='<div class="brg-table-wrap"><table><thead><tr><th>Mesure</th><th>Antenne x / y</th><th>Niveau RX2</th><th>Distance connue</th><th>Distance calculée / plage</th></tr></thead><tbody>';html+=observations.map((p,i)=>{const r=ranges.find(r=>r.run_id===p.run_id);return `<tr><td>${i+1} <small>${esc(p.run_id)}</small></td><td>${fmt(p.x_m)} / ${fmt(p.y_m)} m</td><td>${fmt(p.relative_power_db)} dB relatifs</td><td>${finite(p.known_distance_m)?fmt(p.known_distance_m)+' m':'—'}</td><td>${r?`${fmt(r.distance_m)} m / ${fmt(r.lower_m)}–${fmt(r.upper_m)} m`:'Non calibrée'}</td></tr>`;}).join('');html+='</tbody></table></div>';}
    if(list(result?.limits).length)html+='<details><summary>Conditions du calcul</summary><ul>'+result.limits.map(s=>'<li>'+esc(s)+'</li>').join('')+'</ul></details>';
    return html;
  }
  function render(){return `<section class="brg-panel" aria-labelledby="brg-title"><div class="brg-heading"><div><h2 id="brg-title">Atelier de distance et plan 2D</h2><p>Tester une même émission reçue sur RX2 depuis des positions connues. L’environnement est un repère local en mètres ; ses murs ne sont pas mesurés.</p></div><span class="chip">Mesures USRP</span></div><div class="brg-workflow"><p><strong>Calibrer.</strong> Au moins trois captures à deux distances connues ou plus, avec un rapport d’au moins deux entre la plus grande et la plus petite distance. Garder le même groupe, canal, gain et orientation.</p><p><strong>Localiser.</strong> Garder la source immobile, déplacer l’antenne à trois positions non alignées et relever ses coordonnées. Relancer une capture USRP ci-dessus à chaque position.</p></div><div class="brg-form"><label>Groupe temporaire<select id="brg-source" disabled><option>Aucune capture disponible</option></select></label><label>Bande reçue<select id="brg-band" disabled><option>—</option></select></label><label>Antenne x (m)<input id="brg-x" type="number" min="-1000" max="1000" step="any" value="0"></label><label>Antenne y (m)<input id="brg-y" type="number" min="-1000" max="1000" step="any" value="0"></label><label class="brg-calibration"><span><input id="brg-known" type="checkbox"> Distance source–antenne connue</span><input id="brg-distance" aria-label="Distance de calibration en mètres" type="number" min="0.2" max="1000" step="any" placeholder="Distance mesurée en mètres" disabled></label></div><p id="brg-capture" class="brg-capture">Chargement de la dernière capture réelle…</p><div class="brg-actions"><button id="brg-add" class="button secondary" disabled>Enregistrer cette mesure</button><button id="brg-analyze" class="button" disabled>Calculer les distances et la zone</button><button id="brg-clear" class="button secondary small">Effacer les points de cet atelier</button></div><p id="brg-status" role="status">Les positions et distances connues sont renseignées par l’opérateur.</p><div id="brg-result">${renderResult(saved.result,saved.points)}</div><small>Les points restent dans cet onglet pendant la navigation. Ils ne sont pas conservés après rechargement. Une adresse qui change interrompt la comparaison ; ne pas fusionner les groupes sur la seule puissance.</small></section>`;}
  function live(s){return current===s&&!s.abort.signal.aborted;}
  function text(id,value){if($(id))$(id).textContent=value;}
  function selected(s){return list(s.latest?.captures).find(c=>String(Math.round(c.frequency_hz))===$('brg-band')?.value&&list(c.sources).some(p=>p.id===$('brg-source')?.value&&finite(p.relative_power_db_median)));}
  function draw(s){if(!live(s))return;if($('brg-result'))$('brg-result').innerHTML=renderResult(saved.result,saved.points);$('brg-analyze').disabled=!saved.points.length||s.busy;}
  function updateCapture(s){
    const c=selected(s),source=list(c?.sources).find(p=>p.id===$('brg-source').value);
    $('brg-add').disabled=!c||!source||s.busy;
    text('brg-capture',c?`Capture ${c.run_id} · ${c.source_created_utc||s.latest.created_utc||'date non renseignée'} · gain ${fmt(c.gain_db)} dB · ${fmt(source?.relative_power_db_median)} dB relatifs · ${fmt(source?.packet_count,0)} paquets. Ce relevé est un instant enregistré.`:'Ce groupe n’est pas présent dans la bande de la dernière capture. Relancer une capture USRP ou choisir un groupe disponible.');
    $('brg-source').disabled=!!saved.points.length||!list(s.latest?.sources).length;
    $('brg-band').disabled=!!saved.points.length||!list(s.latest?.captures).length;
    $('brg-analyze').disabled=!saved.points.length||s.busy;
  }
  async function api(s,path,body){const r=await fetch('/api'+path,{signal:s.abort.signal,...(body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});const d=await r.json();if(!r.ok)throw Error(d.error||'Erreur du calcul');return d;}
  async function refresh(s){if(!live(s)||s.refreshing)return;s.refreshing=true;try{const d=await api(s,'/ble/status');if(!live(s))return;const a=d.last_analysis;if(a?.mode!=='REAL'||a?.source!=='USRP_RX2'||!a.report_path){s.latest=null;text('brg-capture','Lancer une capture avec l’USRP ci-dessus pour commencer.');$('brg-add').disabled=true;return;}s.latest=a;
      const sourceValue=saved.source||$('brg-source').value;
      const sources=list(a.sources).filter(p=>typeof p.id==='string').slice(0,256);
      if(saved.source&&!sources.some(p=>p.id===saved.source))sources.unshift({id:saved.source,packet_count:0});
      $('brg-source').innerHTML=sources.map(p=>`<option value="${esc(p.id)}">${esc(p.id)} · ${fmt(p.packet_count,0)} paquets</option>`).join('');
      $('brg-source').value=sources.some(p=>p.id===sourceValue)?sourceValue:(sources[0]?.id||'');
      const bandValue=saved.frequency||$('brg-band').value;
      const bands=[...new Set(list(a.captures).filter(c=>finite(c.frequency_hz)).map(c=>String(Math.round(c.frequency_hz))))];
      $('brg-band').innerHTML=bands.map(b=>`<option value="${esc(b)}">${fmt(Number(b)/1e6)} MHz</option>`).join('');$('brg-band').value=bands.includes(bandValue)?bandValue:(bands[0]||'');updateCapture(s);
    }catch(e){if(live(s))text('brg-status','Lecture indisponible : '+e.message);}finally{s.refreshing=false;}}
  function add(s){if(!live(s)||s.busy)return;try{const c=selected(s);if(!c)throw Error('Aucune capture réelle compatible sélectionnée.');if(saved.points.length>=60)throw Error('Limite de 60 mesures atteinte.');const source=$('brg-source').value,p=list(c.sources).find(p=>p.id===source);const x=Number($('brg-x').value),y=Number($('brg-y').value);if(!$('brg-x').value.trim()||!$('brg-y').value.trim()||!finite(x)||!finite(y)||Math.abs(x)>1000||Math.abs(y)>1000)throw Error('Renseigner x et y entre −1000 et 1000 mètres.');let distance=null;if($('brg-known').checked){distance=Number($('brg-distance').value);if(!finite(distance)||distance<.2||distance>1000)throw Error('Distance connue entre 0,2 et 1000 mètres requise.');}if(saved.points.some(p=>p.run_id===c.run_id&&p.source_id===source))throw Error('Cette capture est déjà enregistrée. Faire une nouvelle capture après déplacement.');saved.source=source;saved.frequency=String(Math.round(c.frequency_hz));saved.points.push({report_path:s.latest.report_path,source_id:source,run_id:c.run_id,x_m:x,y_m:y,known_distance_m:distance,relative_power_db:p.relative_power_db_median});saved.result=null;draw(s);updateCapture(s);text('brg-status','Mesure enregistrée. Déplacer l’antenne et relancer une capture pour ajouter un autre relevé.');}catch(e){text('brg-status',e.message);}}
  async function analyze(s){if(!live(s)||s.busy||!saved.points.length)return;s.busy=true;updateCapture(s);text('brg-status','Vérification des captures et calcul…');try{const observations=saved.points.map(({relative_power_db,...ref})=>ref);const r=await api(s,'/ble/ranging',{observations});if(!live(s))return;saved.result=r;draw(s);text('brg-status',r.status==='NEEDS_CALIBRATION'?'Ajouter des captures à distances connues pour calibrer le modèle.':'Calcul terminé ; consulter les conditions et la plage de sensibilité.');}catch(e){if(live(s))text('brg-status','Calcul non disponible : '+e.message);}finally{if(live(s)){s.busy=false;updateCapture(s);}}}
  function mount(){unmount();if(!$('brg-source'))return;const s={abort:new AbortController(),latest:null,refreshing:false,busy:false};current=s;const on=(id,event,fn)=>$(id).addEventListener(event,fn,{signal:s.abort.signal});on('brg-source','change',()=>updateCapture(s));on('brg-band','change',()=>updateCapture(s));on('brg-known','change',()=>{$('brg-distance').disabled=!$('brg-known').checked;});on('brg-add','click',()=>add(s));on('brg-analyze','click',()=>analyze(s));on('brg-clear','click',()=>{saved.points=[];saved.result=null;saved.source='';saved.frequency='';draw(s);updateCapture(s);text('brg-status','Points effacés de l’atelier. Les captures USRP restent conservées.');});draw(s);refresh(s);s.timer=setInterval(()=>refresh(s),10000);}
  function unmount(){if(!current)return;current.abort.abort();clearInterval(current.timer);current=null;}
  global.DoramRanging={render,mount,unmount,renderResult,plot};
})(window);

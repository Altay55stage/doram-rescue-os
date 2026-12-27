/* CPU replay of measured NVIDIA 5G SRS. Never accepts ordinary Wi-Fi/BLE I/Q. */
(function(root){
  'use strict';
  const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const finite=value=>typeof value==='number'&&Number.isFinite(value);
  const fmt=(value,digits=2)=>finite(value)?value.toFixed(digits):'—';
  const ENDPOINT='/api/lab/nvidia-isac';
  function axis(values){
    if(!Array.isArray(values)||values.length<2||values.length>1024||!values.every(value=>finite(value)&&Math.abs(value)<1e9))return false;
    const increasing=values[1]>values[0];return values.every((value,index)=>!index||(increasing?value>values[index-1]:value<values[index-1]));
  }
  function frames(report){
    if(report?.mode!=='REPLAY'||!Array.isArray(report.frames))return [];
    return report.frames.filter(frame=>finite(frame.time_s)&&axis(frame.range_m)&&axis(frame.range_rate_mps)&&Array.isArray(frame.power_db)&&frame.power_db.length===frame.range_rate_mps.length&&frame.power_db.every(row=>Array.isArray(row)&&row.length===frame.range_m.length&&row.every(finite)));
  }
  function validPoint(point){return point&&finite(point.time_s)&&finite(point.range_m)&&Math.abs(point.time_s)<1e12&&Math.abs(point.range_m)<1e9;}
  function series(report){
    if(report?.mode!=='REPLAY')return [];
    return (Array.isArray(report.tracks)?report.tracks:[]).slice(0,100).map(track=>({id:String(track.id??'Hypothèse'),points:(Array.isArray(track.points)?track.points:[]).filter(validPoint).slice(0,2000)})).filter(track=>track.points.length);
  }
  function metricRows(metrics){
    if(!metrics||typeof metrics!=='object')return '';
    const labels={truth_samples:'Références attendues',matched_samples:'Références appariées',missed_truth_samples:'Références manquées',unmatched_detections:'Détections sans référence associée',matched_range_rmse_m:'RMSE portée sur appariements (m)',matched_range_rate_rmse_mps:'RMSE vitesse sur appariements (m/s)',runtime_s:'Calcul CPU (s)',matched_pairs:'Paires comparables',matched_count:'Paires comparables',range_rmse_m:'RMSE portée (m)',range_mae_m:'MAE portée (m)',range_rate_rmse_mps:'RMSE vitesse de portée (m/s)',range_rate_mae_mps:'MAE vitesse de portée (m/s)',unmatched_truth:'Références sans correspondance',detections:'Détections',frames:'Fenêtres traitées',processing_seconds:'Calcul CPU (s)'};
    return Object.entries(labels).filter(([key])=>finite(metrics[key])).map(([key,label])=>`<tr><th>${label}</th><td>${escape(Number.isInteger(metrics[key])?metrics[key]:fmt(metrics[key],4))}</td></tr>`).join('');
  }
  function outcomeHTML(report){
    const m=report?.metrics||{};if(!finite(m.truth_samples)||!finite(m.matched_samples))return '';
    return `<p class="notice warning"><strong>${escape(m.matched_samples)} / ${escape(m.truth_samples)} références appariées</strong> · ${finite(m.unmatched_detections)?escape(m.unmatched_detections):'—'} pics sans correspondance. ${m.matched_samples===0?'Aucune cible de référence retrouvée dans les seuils de cette expérience. Les erreurs RMSE ne sont pas calculables.':'Les erreurs sur appariements excluent les références manquées.'}</p>`;
  }
  function comparisonHTML(comparison, neural=false){
    if(comparison?.mode!=='REPLAY'||comparison.input_kind!=='NVIDIA_5G_SRS_TRACE')return '';
    const labels=neural?{gram_rank_1:'Gram · rang 1',gram_rank_1_neural_mti:'Gram · rang 1 + NeuralMTI'}:
      {raw:'Sans suppression',gram_rank_1:'Gram · rang 1',gram_rank_2:'Gram · rang 2 (référence)'};
    const rows=Object.entries(labels).filter(([id])=>comparison.methods?.[id]).map(([id,label])=>{
      const result=comparison.methods[id],m=result.metrics||{},shared=result.common_pair_errors||{};
      return `<tr><th scope="row">${label}</th><td>${fmt(m.matched_samples,0)}</td><td>${fmt(m.missed_truth_samples,0)}</td><td>${fmt(m.unmatched_detections,0)}</td><td>${fmt(shared.range_rmse_m)}</td><td>${fmt(shared.range_rate_rmse_mps)}</td><td>${fmt(result.runtime_s??result.detector_and_association_wall_s,3)}</td><td>${fmt(finite(result.peak_traced_bytes)?result.peak_traced_bytes/1048576:null,2)}</td></tr>`;
    }).join('');
    if(!rows)return '';
    const title=neural?'NeuralMTI · comparaison sur sa grille d’entrée':'Comparaison CPU sur les mêmes fenêtres';
    const commonCount=comparison.common_pairs?.length??Object.values(comparison.methods)[0]?.common_pair_errors?.count;
    const context=neural?`Grille 128 × 4096 et fenêtre Blackman. Inférence NeuralMTI cumulée : ${fmt(comparison.neural_inference_wall_s,3)} s. La grille diffère de la première comparaison.`:
      'La mémoire représente les allocations tracées du détecteur.';
    return `<h3>${title}</h3><p class="caption">REPLAY · ${fmt(comparison.windows,0)} fenêtres · paires communes : ${fmt(commonCount,0)}. Les RMSE utilisent ce sous-ensemble commun. ${context}</p><div class="table-scroll"><table><thead><tr><th>Méthode</th><th>Appariées</th><th>Manquées</th><th>Pics non associés</th><th>RMSE (m)</th><th>RMSE (m/s)</th><th>Détection et suivi (s)</th><th>Mio tracés</th></tr></thead><tbody>${rows}</tbody></table></div>`;

  }
  function pointList(points){return (Array.isArray(points)?points:[]).filter(point=>point&&finite(point.range_m)&&finite(point.range_rate_mps)).slice(0,30);}
  function frameTable(frame){
    const detections=pointList(frame?.detections),truth=pointList(frame?.ground_truth);
    if(!detections.length&&!truth.length)return '<p class="caption">Aucune détection ni référence exploitable dans cette fenêtre.</p>';
    return `<div class="table-scroll"><table><thead><tr><th>Origine</th><th>Portée excédentaire (m)</th><th>Vitesse de portée (m/s)</th></tr></thead><tbody>${detections.map(p=>`<tr><td>Détection ${escape(p.track_id??'non associée')}</td><td>${fmt(p.range_m)}</td><td>${fmt(p.range_rate_mps)}</td></tr>`).join('')}${truth.map(p=>`<tr><td>Référence ${escape(p.target??'')}</td><td>${fmt(p.range_m)}</td><td>${fmt(p.range_rate_mps)}</td></tr>`).join('')}</tbody></table></div>`;
  }
  function trackSVG(report){
    const tracks=series(report),points=tracks.flatMap(track=>track.points);
    if(!points.length)return '<p class="caption">Aucune trajectoire temporelle établie sur cet extrait.</p>';
    const xs=points.map(p=>p.time_s),ys=points.map(p=>p.range_m),minX=Math.min(...xs),maxX=Math.max(...xs),minY=Math.min(...ys),maxY=Math.max(...ys),x=v=>45+(v-minX)*500/Math.max(maxX-minX,.001),y=v=>170-(v-minY)*130/Math.max(maxY-minY,.001);
    return `<svg viewBox="0 0 580 215" role="img" aria-label="Hypothèses de suivi : portée excédentaire selon le temps" class="isac-tracks"><path d="M45 25V175H550" fill="none" stroke="#527787"/><text x="45" y="17" fill="#9bb7c4" font-size="11">Portée excédentaire (m) · hypothèses, sans identification humaine</text>${tracks.map((track,index)=>`<polyline points="${track.points.map(p=>`${x(p.time_s)},${y(p.range_m)}`).join(' ')}" fill="none" stroke="${['#61e2bd','#56bdf1','#ffbc78'][index%3]}" stroke-width="2"/><circle cx="${x(track.points[0].time_s)}" cy="${y(track.points[0].range_m)}" r="3" fill="#61e2bd"/>`).join('')}<text x="45" y="200" fill="#9bb7c4" font-size="11">${fmt(minX)} s</text><text x="480" y="200" fill="#9bb7c4" font-size="11">${fmt(maxX)} s</text><text x="2" y="43" fill="#9bb7c4" font-size="11">${fmt(maxY,1)}</text><text x="2" y="174" fill="#9bb7c4" font-size="11">${fmt(minY,1)}</text></svg>`;
  }
  function provenanceHTML(report){
    const p=report?.provenance||{};
    const fields=[['SDK',p.sdk_commit],['Dataset',p.dataset_revision],['Capture',p.run_id],['SHA-256 de l’extrait',p.subset_sha256||p.trace_sha256],['Licence SDK',p.sdk_license],['Licence données',p.dataset_license]];
    return `<dl class="reading-list">${fields.filter(([,value])=>typeof value==='string'||finite(value)).map(([label,value])=>`<dt>${label}</dt><dd class="isac-provenance">${escape(value)}</dd>`).join('')}</dl>`;
  }
  root.RescueISAC={frames,series,outcomeHTML,metricRows,frameTable,trackSVG,provenanceHTML,comparisonHTML,escape};
  if(typeof document==='undefined')return;
  const lab=document.getElementById('lab');if(!lab)return;
  const card=document.createElement('article');card.className='card lab-tools';card.id='nvidia-isac';
  card.innerHTML='<div class="card-heading"><h2>NVIDIA ISAC · expérimental</h2><span class="badge warning">REPLAY · 5G SRS mesuré</span></div><p>Traitement CPU d’un extrait de capture NVIDIA : estimation de canal, suppression du clutter et carte Range-Doppler. Il s’agit d’un enregistrement de référence, sans mesure actuelle de la Pluto.</p><div class="button-row"><button class="button primary" id="isac-run">Recalculer l’extrait sur CPU</button><button class="button" id="isac-compare">Comparer les méthodes sur CPU</button><button class="button" id="isac-refresh">Actualiser les résultats</button></div><p class="lab-status" id="isac-status" role="status" aria-live="polite">Chargement des preuves enregistrées…</p><div id="isac-content"></div><div id="isac-comparison"></div><p class="caption"><a href="https://github.com/NVIDIA/aerial-isac-sdk" target="_blank" rel="noopener">SDK NVIDIA officiel</a> · <a href="https://huggingface.co/datasets/nvidia/aerial-isac-srs-iq" target="_blank" rel="noopener">Dataset SRS mesuré</a></p>';
  lab.appendChild(card);
  const get=id=>document.getElementById(id);let report=null,index=0,busy=false;
  function status(text,error=false){get('isac-status').textContent=text;get('isac-status').className='lab-status'+(error?' error':'');}
  function draw(frame){
    const canvas=get('isac-map');if(!canvas||!frame)return;
    const rows=frame.power_db,height=rows.length,width=frame.range_m.length;canvas.width=width;canvas.height=height;
    const ctx=canvas.getContext('2d');let lo=Infinity,hi=-Infinity;for(const row of rows)for(const value of row){lo=Math.min(lo,value);hi=Math.max(hi,value);}const span=Math.max(hi-lo,1);
    rows.forEach((row,j)=>row.forEach((value,i)=>{const a=Math.max(0,Math.min(1,(value-lo)/span));ctx.fillStyle=`rgb(${Math.round(9+230*a)},${Math.round(29+175*a)},${Math.round(41+80*a)})`;ctx.fillRect(i,height-j-1,1,1);}));
    const rMin=frame.range_m[0],rMax=frame.range_m.at(-1),vMin=frame.range_rate_mps[0],vMax=frame.range_rate_mps.at(-1);ctx.lineWidth=Math.max(width/170,1);
    for(const [points,color]of [[pointList(frame.detections),'#fff'],[pointList(frame.ground_truth),'#ff3ed1']]){
      ctx.strokeStyle=color;points.forEach(p=>{const x=(p.range_m-rMin)/(rMax-rMin)*(width-1),y=height-1-(p.range_rate_mps-vMin)/(vMax-vMin)*(height-1);if(x<0||x>=width||y<0||y>=height)return;ctx.beginPath();ctx.arc(x,y,Math.max(width/90,2),0,2*Math.PI);ctx.stroke();});
    }
    get('isac-frame-label').textContent=`Temps ${fmt(frame.time_s,4)} s · X : ${fmt(rMin)} à ${fmt(rMax)} m · Y : ${fmt(vMin)} à ${fmt(vMax)} m/s · intensité relative ${fmt(lo,0)} à ${fmt(hi,0)} dB`;
    get('isac-frame-table').innerHTML=frameTable(frame);
  }
  function render(){
    const valid=frames(report),content=get('isac-content');
    if(!valid.length){content.innerHTML=`<p class="caption">Aucune carte Range-Doppler vérifiable enregistrée. Le recalcul nécessite l’extrait SRS compatible déjà présent sur le disque.</p>${provenanceHTML(report)}`;return;}
    index=Math.min(index,valid.length-1);
    content.innerHTML=`${outcomeHTML(report)}<p class="caption">${valid.length} fenêtres réelles relues. La portée excédentaire bistatique est une longueur de trajet corrigée, pas la distance directe à une personne.</p><label>Fenêtre temporelle<input id="isac-frame" type="range" min="0" max="${valid.length-1}" value="${index}" step="1"></label><p class="caption" id="isac-frame-label"></p><canvas id="isac-map" role="img" aria-label="Carte Range-Doppler issue des données 5G SRS NVIDIA" class="isac-map"></canvas><p class="caption">Cercles blancs : détections. Magenta : vérité terrain disponible. Les références ne servent pas à choisir les détections.</p><div id="isac-frame-table"></div>${trackSVG(report)}<h3>Erreurs sur les références comparables</h3>${metricRows(report.metrics)?`<div class="table-scroll"><table><tbody>${metricRows({...report.metrics,runtime_s:report.runtime_s})}</tbody></table></div>`:'<p class="caption">Comparaison chiffrée non établie.</p>'}<p class="caption">${(Array.isArray(report.limitations)?report.limitations:[]).map(escape).join(' ')}</p><details><summary>Provenance et reproductibilité</summary>${provenanceHTML(report)}<p class="caption">Validation NVIDIA en REPLAY. Une adaptation algorithmique à DORaM et une validation physique Pluto sont des preuves distinctes.</p></details>`;
    get('isac-frame').oninput=event=>{index=Number(event.target.value);draw(valid[index]);};draw(valid[index]);
  }
  async function load(action=null){
    if(busy)return;busy=true;get('isac-run').disabled=true;get('isac-refresh').disabled=true;get('isac-compare').disabled=true;
    status(action?'Calcul CPU en cours sur l’extrait local. Les paramètres SDR restent inchangés.':'Lecture du résultat enregistré…');
    try{
      const response=await fetch(ENDPOINT,action?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action})}:{cache:'no-store'});
      const result=await response.json();if(!response.ok||result.error)throw new Error(result.error||'Résultat indisponible.');
      report=result.report||result;render();
      get('isac-comparison').innerHTML=comparisonHTML(result.comparison||report.comparison)+comparisonHTML(result.neural_comparison||report.neural_comparison,true);
      status(frames(report).length?(report.metrics?.matched_samples===0?'REPLAY calculé · résultat non concluant : aucune référence appariée.':'REPLAY NVIDIA chargé. Résultats limités à cet extrait mesuré.'):report.message||'Aucun traitement SRS terminé. Consultez la disponibilité de l’extrait.');
    }catch(error){status('Lecture impossible : '+String(error.message||error).slice(0,240)+(report?' Le résultat affiché reste une archive.':''),true);}
    finally{busy=false;get('isac-run').disabled=false;get('isac-refresh').disabled=false;get('isac-compare').disabled=false;}
  }
  get('isac-run').onclick=()=>load('run');get('isac-compare').onclick=()=>load('compare');get('isac-refresh').onclick=()=>load();load();
})(globalThis);

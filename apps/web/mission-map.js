/* DORaM field map. Leaflet is vendored locally; no network tiles are requested.
 * Demo coordinates are fictional local metres and never enter the field API.
 */
(function (global) {
  'use strict';
  const finite = value => typeof value === 'number' && Number.isFinite(value);
  const clamp = value => finite(value) ? Math.min(1, Math.max(0, value)) : 0;
  const target = {x_m: 670, y_m: 430};
  const sectors = [
    {name:'Secteur A — lisière ouest',x_m:520,y_m:340,radius_m:230,mode:'SIMULATED'},
    {name:'Secteur B — crête est',x_m:810,y_m:340,radius_m:230,mode:'SIMULATED'},
    {name:'Secteur C — clairière nord',x_m:670,y_m:570,radius_m:230,mode:'SIMULATED'}
  ];
  // Three prescribed patrol loops are a teaching scenario, not a localization solver.
  const route = sectors.flatMap(sector => {
    const start=Math.atan2(target.y_m-sector.y_m,target.x_m-sector.x_m);
    return Array.from({length:13},(_,i)=>{
      const angle=start+i*Math.PI/6;
      return [sector.x_m+205*Math.cos(angle),sector.y_m+205*Math.sin(angle)];
    });
  }).concat([[target.x_m,target.y_m]]);
  function routeIndexAt(progress) {
    const p=clamp(progress), patrolEnd=route.length-2;
    return p<.78 ? p/.78*patrolEnd : patrolEnd+clamp((p-.78)/.15);
  }
  const events = [.18, .30, .42, .54, .64, .76];
  const stages = [
    {at: 0, phase: 'survey', title: 'Le drone explore le secteur', description: 'Trois patrouilles fictives explorent successivement des secteurs qui se recouvrent. Le récepteur écoute les émissions.'},
    {at: .18, phase: 'signal', title: 'Des événements radio sont observés', description: 'Les points indiquent les positions du récepteur lors des observations simulées, pas des personnes.'},
    {at: .43, phase: 'convergence', title: 'Une zone radio à inspecter se précise', description: 'Le recoupement est illustratif : une même source est supposée associée aux mesures et les directions sont supposées étalonnées. La position et l’ellipse sont calculées à partir des relèvements simulés.'},
    {at: .78, phase: 'inspection', title: 'Le drone approche pour vérifier', description: 'Une source radio ne suffit pas à confirmer une personne. Une inspection visuelle fictive commence.'},
    {at: .93, phase: 'confirmed', title: 'Une personne est confirmée dans la démo', description: 'Confirmation visuelle simulée, distincte de la détection radio. Ce résultat illustre l’objectif, pas une capacité terrain démontrée.'}
  ];
  // Equivalent two-dimensional weighted bearing solver to backend triangulate().
  function solveBearings(bearings) {
    if(!Array.isArray(bearings)||bearings.length<2||bearings.length>100)throw new Error('2..100 calibrated bearings required');
    bearings.forEach(b=>{
      if(!b||!['x_m','y_m','bearing_deg','sigma_deg'].every(k=>finite(b[k])))throw new Error('finite local coordinates, bearing and sigma required');
      if(Math.abs(b.x_m)>1e7||Math.abs(b.y_m)>1e7||b.bearing_deg<0||b.bearing_deg>=360)throw new Error('coordinates or angle outside supported bounds');
      if(b.calibrated!==true||b.sigma_deg<=0||b.sigma_deg>45)throw new Error('calibrated directional bearing and sigma in (0,45] required');
      if(!['REAL','SIMULATED'].includes(b.mode))throw new Error('explicit provenance required');
    });
    if(new Set(bearings.map(b=>b.mode)).size!==1)throw new Error('mixed provenance modes');
    const unknown=reason=>({status:'UNKNOWN',position:null,reason});
    const angles=bearings.map(b=>b.bearing_deg*Math.PI/180);
    const normals=angles.map(a=>[Math.cos(a),-Math.sin(a)]);
    const rhs=bearings.map((b,i)=>normals[i][0]*b.x_m+normals[i][1]*b.y_m);
    function normalSystem(weights) {
      let a=0,b=0,d=0,u=0,v=0;
      normals.forEach(([nx,ny],i)=>{const w=weights[i];a+=w*nx*nx;b+=w*nx*ny;d+=w*ny*ny;u+=w*nx*rhs[i];v+=w*ny*rhs[i];});
      const spread=Math.hypot(a-d,2*b),small=(a+d-spread)/2,large=(a+d+spread)/2;
      const determinant=a*d-b*b;
      return {a,b,d,u,v,condition:small>0?large/small:Infinity,determinant};
    }
    function inverse(m){return [[m.d/m.determinant,-m.b/m.determinant],[-m.b/m.determinant,m.a/m.determinant]];}
    function estimateFrom(m,covariance){return [covariance[0][0]*m.u+covariance[0][1]*m.v,covariance[1][0]*m.u+covariance[1][1]*m.v];}
    let information=normalSystem(bearings.map(()=>1));
    if(information.condition>1e4)return unknown('parallel or ill-conditioned bearing geometry');
    let covariance=inverse(information),estimate=estimateFrom(information,covariance),weights=[];
    for(let iteration=0;iteration<5;iteration++) {
      weights=bearings.map(b=>{
        const distance=Math.max(Math.hypot(b.x_m-estimate[0],b.y_m-estimate[1]),1);
        return 1/Math.max(distance*b.sigma_deg*Math.PI/180,.01)**2;
      });
      information=normalSystem(weights);
      if(information.condition>1e6)return unknown('insufficient independent bearing geometry');
      covariance=inverse(information);estimate=estimateFrom(information,covariance);
    }
    if(bearings.some((b,i)=>(estimate[0]-b.x_m)*Math.sin(angles[i])+(estimate[1]-b.y_m)*Math.cos(angles[i])<=0))return unknown('intersection lies behind a directional bearing');
    const residual=normals.map(([nx,ny],i)=>nx*estimate[0]+ny*estimate[1]-rhs[i]);
    const reduced=residual.reduce((sum,r,i)=>sum+weights[i]*r*r,0)/Math.max(bearings.length-2,1);
    if(reduced>9)return unknown('bearings inconsistent with stated uncertainty');
    covariance=covariance.map(row=>row.map(v=>v*Math.max(1,reduced)));
    const a=covariance[0][0],b=covariance[0][1],d=covariance[1][1],spread=Math.hypot(a-d,2*b);
    const eigenvalues=[Math.max(0,(a+d-spread)/2),Math.max(0,(a+d+spread)/2)];
    const angle=.5*Math.atan2(2*b,a-d),cos=Math.cos(angle),sin=Math.sin(angle);
    return {status:'ESTIMATED',mode:bearings[0].mode,
      position:{x_m:estimate[0],y_m:estimate[1],frame:'LOCAL_OPERATOR_SUPPLIED'},
      covariance_m2:covariance,ellipse_95_axes_m:eigenvalues.map(v=>Math.sqrt(v*5.991)),
      ellipse_vectors:[[-sin,cos],[cos,sin]],residual_m:residual,
      normal_matrix:[[information.a,information.b],[information.b,information.d]],rhs:[information.u,information.v],
      weights:weights,reduced_chi_square:reduced,iterations:5,gps:null,
      limits:'Conditional on independent calibrated bearing errors and local-plane coordinates; not a GNSS fix.'};
  }
  function positionAt(progress,approachTarget=null) {
    const scaled = routeIndexAt(progress);
    const index = Math.min(route.length - 2, Math.floor(scaled));
    const part = scaled - index;
    const endpoint=index===route.length-2 ? (approachTarget?[approachTarget.x_m,approachTarget.y_m]:route[index]) : route[index+1];
    return {x_m: route[index][0] + (endpoint[0] - route[index][0]) * part,
      y_m: route[index][1] + (endpoint[1] - route[index][1]) * part};
  }
  function getDemoSnapshot(progress,options={}) {
    const p = clamp(progress);
    const stage = stages.filter(step => step.at <= p).at(-1);
    const sectorIndex=Math.min(2,Math.floor(p/.26));
    const sectorProgress=(p-sectorIndex*.26)/.26;
    const scanMode=p<.78 && sectorProgress>=.55 && sectorProgress<.8 ? 'SIMULATED_ACTIVE_DISCOVERY' : 'PASSIVE_LISTENING';
    const noise=finite(options.bearingNoiseDeg)&&options.bearingNoiseDeg>=0&&options.bearingNoiseDeg<=30?options.bearingNoiseDeg:6;
    const sigma=Math.max(noise,.05),errors=[-.6,.45,-.8,.5,-.35,.65];
    const observations = events.filter(time => time <= p).map((time, index) => {
      const receiver=positionAt(time);
      const trueBearing=Math.atan2(target.x_m-receiver.x_m,target.y_m-receiver.y_m)*180/Math.PI;
      const measured=(trueBearing+errors[index]*noise+360)%360;
      return {...receiver,timestamp_s:time*90,event_index:index+1,
        bearing_deg:measured,sigma_deg:sigma,residual_m:null,calibrated:true,
        excess_db:[4.8,6.2,5.1,8.4,7.2,10.3][index],mode:'SIMULATED',
        interpretation:'Position du récepteur avec relèvement directionnel simulé, pas de la source'};
    });
    const bearings=observations.map(o=>({x_m:o.x_m,y_m:o.y_m,bearing_deg:o.bearing_deg,sigma_deg:o.sigma_deg,
      calibrated:true,mode:'SIMULATED',timestamp_s:o.timestamp_s}));
    const result=bearings.length>=3 ? solveBearings(bearings) : {status:'INSUFFICIENT_DATA',position:null,reason:'At least three simulated observations required'};
    if(result.residual_m)observations.forEach((o,i)=>{o.residual_m=result.residual_m[i];});
    const calculation={...result,method:'WEIGHTED_BEARING_LEAST_SQUARES',observationCount:bearings.length,bearings,
      formula:'nᵢ=(cos θᵢ, −sin θᵢ); bᵢ=nᵢ·rᵢ; Wᵢ=1/max(dᵢσθᵢ,0.01)²; p̂=(AᵀWA)⁻¹AᵀWb; ellipse₉₅=√(5.991·λ(C))',
      assumptions:['Une seule source simulée associée aux observations.',
        'Relèvements directionnels simulés et supposés étalonnés ; une antenne verticale unique ne fournit pas ces angles.',
        'Erreurs angulaires indépendantes et σ déclaré ; ellipse conditionnelle, pas une garantie terrain.',
        'Le niveau radio simulé ne sert pas à convertir directement la puissance en distance.'],bearingNoiseDeg:noise};
    const zone=p>=.43&&result.status==='ESTIMATED' ? {x_m:result.position.x_m,y_m:result.position.y_m,
      radius_m:Math.max(...result.ellipse_95_axes_m),ellipse_95_axes_m:result.ellipse_95_axes_m.map(x=>x),
      ellipse_vectors:result.ellipse_vectors.map(row=>row.slice()),covariance_m2:result.covariance_m2.map(row=>row.slice()),mode:'SIMULATED'} : null;
    const plannedRoute=route.map(([x_m,y_m])=>({x_m,y_m}));
    plannedRoute[plannedRoute.length-1]=result.status==='ESTIMATED'?{x_m:result.position.x_m,y_m:result.position.y_m}:{...plannedRoute.at(-2)};
    return {...stage,sectorIndex,sectorName:sectors[sectorIndex].name,scanMode,sectors:sectors.map(s=>({...s})),mode:'SIMULATED',progress:p,
      receiver:{...positionAt(p,result.position),mode:'SIMULATED'},observations,zone,calculation,
      personConfirmed:p>=.93&&result.status==='ESTIMATED',confirmationSource:p>=.93&&result.status==='ESTIMATED'?'SIMULATED_VISUAL_INSPECTION':null,
      humanPresence:p>=.93&&result.status==='ESTIMATED'?'SIMULATED_VISUAL_CONFIRMATION':'UNKNOWN',
      terrain:'FICTIONAL_LOCAL_METRES',route:plannedRoute};
  }
  function realData(input = {}) {
    const rawPoses = Array.isArray(input.poses) ? input.poses : [];
    const rawZones = Array.isArray(input.zones) ? input.zones : [];
    const acceptablePose = p => p && p.mode === 'REAL' && finite(p.x_m) && finite(p.y_m) && typeof p.frame_id === 'string';
    const acceptableZone = z => z && z.mode === 'REAL' && typeof z.frame_id === 'string' && z.localization?.status === 'ESTIMATED';
    const poses = rawPoses.filter(acceptablePose).slice(-500);
    const zones = rawZones.filter(acceptableZone).slice(-20);
    const frame = poses.at(-1)?.frame_id || zones.at(-1)?.frame_id || null;
    return {frame, poses: poses.filter(p => p.frame_id === frame), zones: zones.filter(z => z.frame_id === frame)};
  }
  function ellipsePoints(zone) {
    const loc = zone.localization || {};
    const position = loc.position;
    const x = Array.isArray(position) ? position[0] : position?.x_m;
    const y = Array.isArray(position) ? position[1] : position?.y_m;
    const axes = loc.ellipse_95_axes_m;
    const vectors = loc.ellipse_vectors;
    if (!finite(x) || !finite(y) || !Array.isArray(axes) || axes.length !== 2 || !axes.every(v => finite(v) && v >= 0) ||
      !Array.isArray(vectors) || vectors.length !== 2 || !vectors.every(row => Array.isArray(row) && row.length === 2 && row.every(finite))) return [];
    return Array.from({length: 65}, (_, i) => {
      const angle = i * Math.PI / 32;
      const a = Math.cos(angle) * axes[0], b = Math.sin(angle) * axes[1];
      return [y + vectors[1][0] * a + vectors[1][1] * b, x + vectors[0][0] * a + vectors[0][1] * b];
    });
  }
  let instance = null;
  const droneSvg = '<svg viewBox="0 0 44 44" width="38" height="38" xmlns="http://www.w3.org/2000/svg"><g fill="white" stroke="#205a88" stroke-width="2"><circle cx="10" cy="10" r="7"/><circle cx="34" cy="10" r="7"/><circle cx="10" cy="34" r="7"/><circle cx="34" cy="34" r="7"/><path d="M12 12L32 32M32 12L12 32"/><rect x="16" y="16" width="12" height="12" rx="4" fill="#205a88"/></g></svg>';
  const personSvg = '<svg viewBox="0 0 34 44" width="28" height="36" xmlns="http://www.w3.org/2000/svg"><circle cx="17" cy="8" r="5" fill="#245f4a"/><path d="M17 15v15m-8-9 8-6 8 6m-8 9-6 11m6-11 6 11" stroke="#245f4a" stroke-width="4" stroke-linecap="round" fill="none"/></svg>';
  function terrainSvg() {
    const trees = [[75,90],[200,95],[315,90],[360,150],[80,290],[130,340],[190,390],[250,450],[75,510],[100,620],[180,700],[290,730],[345,650],[390,580],[450,680],[570,735],[590,635],[620,550],[710,685],[1010,720],[1100,660],[1120,560],[1060,470],[1130,390],[1000,360],[1000,220],[1100,150],[1030,70],[900,80],[780,100],[670,80],[580,145],[480,100]];
    let svg = '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="800" viewBox="0 0 1200 800"><rect width="1200" height="800" fill="#eff2eb"/>';
    svg += '<g fill="#dbe5d4"><path d="M0 50Q200 0 400 80T720 60L670 210 430 235 230 170 0 240Z"/><path d="M0 330Q150 250 270 430T510 570L580 800H0Z"/><path d="M1000 0Q900 170 1080 300T1030 650L1200 800V0Z"/></g>';
    svg += '<g fill="none" stroke="#b6c3ad" stroke-width="1.2" opacity=".6">';
    for (let i = 0; i < 7; i++) svg += `<path d="M${-80+i*38} 800Q${20+i*42} ${390-i*22} ${350+i*40} ${430-i*12}T${820+i*36} ${30+i*18}"/>`;
    svg += '</g><path d="M510 0C490 130 720 220 650 360S740 570 670 800" stroke="#aecbda" stroke-width="17" fill="none"/><path d="M510 0C490 130 720 220 650 360S740 570 670 800" stroke="#c6dce7" stroke-width="11" fill="none"/>';
    svg += '<g fill="none" stroke-linecap="round"><path d="M0 675C180 700 280 540 470 510S770 260 1200 200" stroke="#d6caba" stroke-width="16"/><path d="M0 675C180 700 280 540 470 510S770 260 1200 200" stroke="#faf7ef" stroke-width="10"/><path d="M320 800Q380 650 470 510T835 165" stroke="#c3b79f" stroke-width="2" stroke-dasharray="7 6"/></g>';
    svg += '<g fill="#91ad85" fill-opacity=".6" stroke="#7c9972" stroke-width="1">';
    trees.forEach(([x,y],i) => {svg += `<path d="M${x} ${y-18}l-13 27h26Z"/><path d="M${x+16} ${y-5}l-10 21h20Z"/>`;});
    svg += '</g><g font-family="Arial,sans-serif" fill="#667762" font-size="20"><text x="115" y="190">Bois du Levant</text><text x="870" y="115">Crête des Pins</text><text x="70" y="755">Accès de secours</text><text x="760" y="455" transform="rotate(-31 760 455)">Sentier de liaison</text></g><g stroke="#9cae99" stroke-width="1" opacity=".17">';
    for(let x=0;x<=1200;x+=100) svg += `<path d="M${x} 0V800"/>`;
    for(let y=0;y<=800;y+=100) svg += `<path d="M0 ${y}H1200"/>`;
    return svg + '</g></svg>';
  }
  function gridSvg(bounds) {
    const [minY,minX,maxY,maxX] = bounds;
    const w=maxX-minX,h=maxY-minY;
    const step=Math.max(1,Math.pow(10,Math.floor(Math.log10(Math.max(w,h)/5))));
    let svg=`<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="800" viewBox="${minX} ${-maxY} ${w} ${h}"><rect x="${minX}" y="${-maxY}" width="${w}" height="${h}" fill="#f0f3f5"/><g stroke="#ccd5dc" stroke-width="${Math.max(w,h)/1500}">`;
    for(let x=Math.ceil(minX/step)*step;x<=maxX;x+=step) svg+=`<path d="M${x} ${-maxY}V${-minY}"/>`;
    for(let y=Math.ceil(minY/step)*step;y<=maxY;y+=step) svg+=`<path d="M${minX} ${-y}H${maxX}"/>`;
    return svg+'</g></svg>';
  }
  function destroy() {
    if (!instance) return;
    instance.resizeObserver?.disconnect();
    instance.map?.remove();
    instance.container?.replaceChildren();
    instance = null;
  }
  function mount(container, options = {}) {
    destroy();
    if (typeof container === 'string') container=global.document?.querySelector(container);
    if (!container) return false;
    const L = global.L;
    if (!L) {container.textContent='La carte est indisponible. Rechargez la page pour charger la bibliothèque locale.'; return false;}
    const mode = options.mode === 'demo' ? 'demo' : 'real';
    const map = L.map(container,{crs:L.CRS.Simple,minZoom:-3,maxZoom:4,zoomSnap:.25,attributionControl:false,zoomControl:false,keyboard:true,scrollWheelZoom:false});
    L.control.zoom({zoomInTitle:'Agrandir la carte',zoomOutTitle:'Réduire la carte'}).addTo(map);
    const layer=L.layerGroup().addTo(map);
    const base=L.layerGroup().addTo(map);
    instance={map,container,mode,layer,base,fitted:false,bounds:null};
    const legend=L.control({position:'bottomleft'});
    legend.onAdd=function(){const el=L.DomUtil.create('div','doram-map-note');el.style.cssText='background:rgba(255,255,255,.94);padding:7px 10px;color:#35465a;font:11px/1.5 Arial,sans-serif;border:1px solid #cbd3db;border-radius:3px;max-width:230px;';el.textContent=mode==='demo'?'Terrain fictif · scénario simulé · distances locales en mètres':'Repère local en mètres · aucune carte géographique reçue';L.DomEvent.disableClickPropagation(el);return el;};legend.addTo(map);
    const north=L.control({position:'topright'});
    north.onAdd=function(){const el=L.DomUtil.create('div','doram-map-north');el.style.cssText='background:white;padding:7px 10px;text-align:center;border:1px solid #cbd3db;border-radius:3px;color:#35465a;font:12px Arial;';el.textContent=mode==='demo'?'↑ N':'↑ y';return el;};north.addTo(map);L.control.scale({position:'bottomright',imperial:false,metric:true,maxWidth:100}).addTo(map);
    const fitControl=L.control({position:'topleft'});
    fitControl.onAdd=function(){const button=L.DomUtil.create('button','doram-map-fit');button.type='button';button.textContent='Recentrer';button.style.cssText='background:white;border:1px solid #bcc8d0;border-radius:3px;color:#35465a;padding:7px 9px;font:12px Arial;cursor:pointer;';button.setAttribute('aria-label','Recentrer la carte sur les données disponibles');L.DomEvent.disableClickPropagation(button);L.DomEvent.on(button,'click',()=>{if(instance?.bounds)map.fitBounds(instance.bounds,{padding:[32,32],animate:false});});return button;};fitControl.addTo(map);
    if(typeof global.ResizeObserver==='function') {
      const current=instance;
      let lastWidth=0,lastHeight=0;
      current.resizeObserver=new global.ResizeObserver(entries=>{
        if(instance!==current) return;
        const rect=entries[0]?.contentRect;
        if(!rect || rect.width<=0 || rect.height<=0 || (rect.width===lastWidth && rect.height===lastHeight)) return;
        lastWidth=rect.width;lastHeight=rect.height;
        map.invalidateSize({pan:false});
        if(current.bounds)map.fitBounds(current.bounds,{padding:mode==='demo'?[12,12]:[25,25],animate:false});
      });
      current.resizeObserver.observe(container);
    }
    if(mode==='demo') {
      L.imageOverlay('data:image/svg+xml;charset=utf-8,'+encodeURIComponent(terrainSvg()),[[0,0],[800,1200]],{interactive:false,pane:'tilePane'}).addTo(base);
      instance.bounds=L.latLngBounds([[0,0],[800,1200]]);map.fitBounds(instance.bounds,{padding:[12,12],animate:false});
      demoStep(0);
    } else update(options);
    return {update,destroy,demoStep,getDemoSnapshot};
  }
  function icon(svg) {return global.L.divIcon({html:svg,className:'doram-map-marker',iconSize:[38,38],iconAnchor:[19,19]});}
  function namedMarker(coords,svg,label) {
    return global.L.marker(coords,{icon:icon(svg),title:label,alt:label,keyboard:true}).on('add',function(){
      this.getElement()?.setAttribute('aria-label',label);
    });
  }
  function demoStep(progress,options={}) {
    const snapshot=getDemoSnapshot(progress,options);
    if(!instance || instance.mode!=='demo') return snapshot;
    const {layer}=instance,L=global.L;layer.clearLayers();
    snapshot.sectors.forEach((sector,index)=>{
      const current=index===snapshot.sectorIndex,scanned=index<snapshot.sectorIndex;
      L.circle([sector.y_m,sector.x_m],{radius:sector.radius_m,color:current?'#244f73':'#8ba1af',weight:current?2:1,
        dashArray:current?null:'5 6',fillColor:scanned?'#9bb6ca':'#b9cad4',fillOpacity:current?.12:scanned?.08:.025})
        .bindTooltip(sector.name+' · secteur de patrouille fictif, pas une portée mesurée').addTo(layer);
      const letter=['A','B','C'][index];
      const label=L.divIcon({className:'doram-sector-label',html:'<span>'+letter+'</span>',iconSize:[26,26],iconAnchor:[13,13]});
      L.marker([sector.y_m+sector.radius_m-25,sector.x_m],{icon:label,interactive:false,keyboard:false}).addTo(layer);
    });
    const path=snapshot.route.map(p=>[p.y_m,p.x_m]);
    L.polyline(path,{color:'#7f94a5',weight:2,dashArray:'5 7',opacity:.8}).addTo(layer);
    const scaled=routeIndexAt(snapshot.progress),last=Math.floor(scaled);
    const travelled=snapshot.route.slice(0,last+1).map(p=>[p.y_m,p.x_m]);travelled.push([snapshot.receiver.y_m,snapshot.receiver.x_m]);
    L.polyline(travelled,{color:'#205a88',weight:3}).addTo(layer);
    L.circleMarker([route[0][1],route[0][0]],{radius:5,color:'#205a88',weight:2,fillColor:'white',fillOpacity:1}).bindTooltip('Départ du parcours fictif').addTo(layer);
    snapshot.observations.forEach(p=>L.circleMarker([p.y_m,p.x_m],{radius:5,color:'#205a88',weight:2,fillColor:'#e8f0f6',fillOpacity:1}).bindTooltip('Observation radio simulée n° '+p.event_index+' · position du récepteur').addTo(layer));
    if(snapshot.zone) {
      const polygon=ellipsePoints({localization:{position:snapshot.calculation.position,ellipse_95_axes_m:snapshot.zone.ellipse_95_axes_m,ellipse_vectors:snapshot.zone.ellipse_vectors}});
      L.polygon(polygon,{color:'#b28135',weight:2,fillColor:'#c99b4b',fillOpacity:.16,dashArray:'6 5'}).bindTooltip('Ellipse conditionnelle calculée sur relèvements simulés · présence humaine non établie par la radio').addTo(layer);
      L.circleMarker([snapshot.zone.y_m,snapshot.zone.x_m],{radius:3,color:'#b28135',fillOpacity:1}).bindTooltip('Position estimée par moindres carrés pondérés').addTo(layer);
    }
    if(snapshot.phase==='convergence'||snapshot.phase==='inspection')snapshot.observations.forEach(p=>{
      const angle=p.bearing_deg*Math.PI/180,length=650;
      L.polyline([[p.y_m,p.x_m],[p.y_m+length*Math.cos(angle),p.x_m+length*Math.sin(angle)]],{color:'#b28135',weight:1,dashArray:'4 5',opacity:.55})
        .bindTooltip('Relèvement simulé '+p.bearing_deg.toFixed(1)+'° ± '+p.sigma_deg.toFixed(1)+'°').addTo(layer);
    });
    if(snapshot.personConfirmed) namedMarker([target.y_m,target.x_m],personSvg,'Personne fictive, confirmation visuelle simulée').bindTooltip('Personne fictive · confirmation visuelle simulée',{permanent:true,direction:'bottom',offset:[0,20]}).addTo(layer);
    namedMarker([snapshot.receiver.y_m,snapshot.receiver.x_m],droneSvg,'Drone simulé, position fictive').bindTooltip('Drone simulé · position fictive').addTo(layer);
    return snapshot;
  }
  function update(input = {}) {
    if(!instance || instance.mode!=='real') return false;
    const {poses,zones}=realData(input),L=global.L,{layer,base,map}=instance;
    layer.clearLayers();base.clearLayers();
    const coords=poses.map(p=>[p.y_m,p.x_m]);
    const ellipses=zones.map(ellipsePoints).filter(points=>points.length);
    const all=coords.concat(...ellipses);
    const bounds=all.length ? L.latLngBounds(all) : L.latLngBounds([[-200,-300],[200,300]]);
    if(all.length && bounds.getSouthWest().equals(bounds.getNorthEast())) {bounds.extend([bounds.getSouth()-50,bounds.getWest()-50]);bounds.extend([bounds.getNorth()+50,bounds.getEast()+50]);}
    const padded=bounds.pad(.2);instance.bounds=padded;
    const gridBounds=[padded.getSouth(),padded.getWest(),padded.getNorth(),padded.getEast()];
    L.imageOverlay('data:image/svg+xml;charset=utf-8,'+encodeURIComponent(gridSvg(gridBounds)),padded,{interactive:false,pane:'tilePane'}).addTo(base);
    if(coords.length>1)L.polyline(coords,{color:'#205a88',weight:3}).addTo(layer);
    poses.filter((_,i)=>i%Math.max(1,Math.floor(poses.length/80))===0).forEach(p=>L.circleMarker([p.y_m,p.x_m],{radius:3,color:'#205a88',weight:1,fillOpacity:.8}).bindTooltip('Position du récepteur mesurée ou déclarée · pas de position de téléphone').addTo(layer));
    if(coords.length)namedMarker(coords.at(-1),droneSvg,'Dernière position reçue du récepteur, présence humaine inconnue').bindTooltip('Dernière position du récepteur reçue · ce point ne désigne pas une personne').addTo(layer);
    ellipses.forEach(points=>L.polygon(points,{color:'#b28135',weight:2,dashArray:'5 5',fillOpacity:.14}).bindTooltip('Zone radio estimée à inspecter · présence humaine inconnue').addTo(layer));
    if(!instance.fitted || (!instance.hadData&&all.length)){map.fitBounds(padded,{padding:[25,25],animate:false});instance.fitted=true;}
    instance.hadData=Boolean(all.length);
    return {mode:'REAL',poseCount:poses.length,zoneCount:ellipses.length,frame_id:realData(input).frame};
  }
  const api={mount,update,destroy,demoStep,getDemoSnapshot,solveBearings};
  global.DoramMap=api;
  if(typeof module!=='undefined'&&module.exports) module.exports={...api,_realData:realData,_ellipsePoints:ellipsePoints};
})(typeof window!=='undefined'?window:globalThis);

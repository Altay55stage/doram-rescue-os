/* Operator-confirmed pedestrian directions for live, geo-referenced search zones. */
(function(root){
'use strict';

function coordinates(latitude, longitude){
    return typeof latitude==='number' && typeof longitude==='number' &&
       Math.abs(latitude)<=90 && Math.abs(longitude)<=180
       ? {latitude_deg:latitude, longitude_deg:longitude} : null;
}

function routeInputs(session, receiver, geographic){
    const origin=session?.mode==='REAL' && receiver?.mode==='REAL' && receiver.status==='CURRENT' &&
        typeof receiver.accuracy_m==='number' && receiver.accuracy_m>=0 && receiver.accuracy_m<=50
        ? coordinates(receiver.latitude_deg, receiver.longitude_deg) : null;
    const dests=[];
    if(origin && session.anchor && Math.abs(session.anchor.latitude_deg)<89.9){
        for(const source of session.sources||[]){
            const id=source.source_id||source.id;
            const zone=source.zone||{};
            if(!id||id==='UNKNOWN'||source.freshness!=='CURRENT_ELIGIBLE'||
               zone.mode!=='REAL'||zone.status!=='ESTIMATED'||zone.polygon?.length<3||
               !Array.isArray(zone.polygon)||!Number.isFinite(zone.uncertainty?.radius_m))continue;
            const point=geographic(zone.estimate,session.anchor);
            const destination=point&&coordinates(...point);
            if(destination)dests.push({id,destination,radius:zone.uncertainty.radius_m});
        }
    }
    return {origin,dests};
}

const api={routeInputs};
if(typeof module!=='undefined'&&module.exports)module.exports=api;
root.RescuePedestrianRoute=api;
if(!root.document)return;

let ui, context, selected, signature, requestId=0, layer, busy=false, online=false, configuration;
const el=(tag,text)=>{
    const node=document.createElement(tag);
    if(text)node.textContent=text;
    return node;
};

function mount(){
    const node=document.getElementById('search-pedestrian-route');
    if(!node)return;
    const card=el('details');
    card.className='card';
    const title=el('summary','Itinéraire piéton');
    const privacy=el('p','Le bouton envoie le départ et le centre de la zone sélectionnée à openrouteservice (HeiGIT). Ce tracé suit les chemins cartographiés. Vérifiez l’accès et les conditions sur le terrain.');
    privacy.className='caption';
    const status=el('p');
    status.setAttribute('role','status');
    const select=el('select');
    const label=el('label','Zone de recherche REAL');
    label.append(select);
    const coordinatesText=el('p');
    coordinatesText.className='caption';
    const consent=el('input');
    consent.type='checkbox';
    const confirmation=el('label','Je valide les deux points affichés et leur envoi à HeiGIT.');
    confirmation.className='check';
    confirmation.prepend(consent);
    const button=el('button','Calculer l’itinéraire');
    button.type='button';
    button.className='button';
    const result=el('div');
    card.append(title,privacy,status,label,coordinatesText,confirmation,button,result);
    node.append(card);
    ui={status,select,label,coordinatesText,consent,confirmation,button,result};
    select.addEventListener('change',()=>{
        selected=select.value;
        paint();
    });
    consent.addEventListener('change',controls);
    button.addEventListener('click',run);
}

function clearResult(){
    requestId++;
    busy=false;
    layer?.remove();
    layer=null;
    ui.result.replaceChildren();
    ui.consent.checked=false;
}

function controls(){
    const available=online && configuration?.status==='CONFIGURED' &&
        Boolean(context?.map && context.inputs.origin && context.inputs.dests.length);
    ui.label.hidden=!available;
    ui.coordinatesText.hidden=!available;
    ui.confirmation.hidden=!available||!selected;
    ui.button.hidden=!available;
    ui.select.disabled=busy;
    ui.consent.disabled=busy;
    ui.button.disabled=!available||!selected||!ui.consent.checked||busy;
}

function statusText(){
    if(!online)return 'Hors ligne · itinéraire indisponible.';
    const issues=[];
    if(!context?.map)issues.push('Carte géographique indisponible.');
    if(!context?.inputs.origin)issues.push('Position actuelle du récepteur indisponible ou trop incertaine.');
    else if(!context.inputs.dests.length)issues.push('Aucune zone REAL géoréférencée suffisamment caractérisée.');
    if(!configuration)issues.push('Vérification du service de routage…');
    else if(configuration.status!=='CONFIGURED')issues.push(configuration.reason);
    return issues.join(' ')||'Choisissez une zone puis confirmez les coordonnées avant le calcul.';
}

function describe(point){
    return `${point.latitude_deg.toFixed(5)}, ${point.longitude_deg.toFixed(5)}`;
}

function paint(){
    const {inputs,session,map}=context;
    const zone=inputs.dests.find(value=>value.id===selected);
    const next=JSON.stringify([session?.id,inputs.origin,zone,Boolean(map),online]);
    if(next!==signature){
        signature=next;
        clearResult();
        ui.status.textContent=statusText();
    }
    const options=inputs.dests.map(item=>[item.id,item.id]);
    const oldOptions=Array.from(ui.select.options).map(option=>option.value);
    const nextOptions=['',...options.map(item=>item[0])];
    if(JSON.stringify(oldOptions)!==JSON.stringify(nextOptions)){
        ui.select.replaceChildren(new Option('Choisissez une zone',''),
            ...options.map(([value,label])=>new Option(label,value)));
    }
    if(!zone)selected='';
    ui.select.value=selected;
    ui.coordinatesText.textContent=zone?
        `Départ ${describe(inputs.origin)} (incertitude déclarée ±${context.receiver.accuracy_m.toFixed(1)} m). Centre de la zone ${describe(zone.destination)} (sensibilité RF ${zone.radius.toFixed(1)} m, à laquelle s’ajoute l’incertitude du repère).`:'';
    controls();
}

async function configure(){
    try{
        const response=await fetch('/api/pedestrian-route',{cache:'no-store'});
        if(!response.ok)throw Error();
        configuration=await response.json();
        if(!['CONFIGURED','NOT_CONFIGURED'].includes(configuration.status))throw Error();
    }catch(error){
        configuration={status:'PROVIDER_UNAVAILABLE',reason:'Configuration du service de routage indisponible.'};
    }
    if(!ui||!context)return;
    ui.status.textContent=statusText();
    controls();
}

async function run(){
    if(ui.button.disabled||busy)return;
    const zone=context.inputs.dests.find(value=>value.id===selected);
    if(!zone||!context.inputs.origin)return;
    busy=true;
    const ticket=++requestId;
    layer?.remove();
    layer=null;
    ui.result.replaceChildren();
    ui.status.textContent='Calcul piéton en cours…';
    controls();
    try{
        const response=await fetch('/api/pedestrian-route',{
            method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({mission_id:context.session.id,source_id:zone.id,consent:true,
                                 confirmed_origin:context.inputs.origin,confirmed_destination:zone.destination}),
        });
        const data=await response.json();
        if(ticket!==requestId)return;
        if(!response.ok)throw Error(data.error||'Demande de routage refusée.');
        if(data.status!=='AVAILABLE')throw Error(data.reason||'Aucun itinéraire disponible.');
        const steps=el('ol');
        for(const step of data.steps){
            steps.append(el('li',`${step.instruction} · ${Math.round(step.distance_m)} m`));
        }
        layer=root.L.polyline(data.geometry_lonlat.map(([lon,lat])=>[lat,lon]),{
            color:'#f7cf71',weight:5,opacity:.9,
        }).bindTooltip('Itinéraire piéton cartographié · openrouteservice').addTo(context.map);
        context.map.fitBounds(layer.getBounds(),{maxZoom:19,padding:[24,24]});
        ui.result.append(
            el('p',`${Math.round(data.distance_m)} m · ${Math.round(data.duration_s/60)} min estimées · cap initial ${data.initial_bearing_deg}° par rapport au nord.`),
            el('p',`Écart entre les points demandés et le parcours cartographié : départ ${data.origin_snap_m} m, arrivée ${data.destination_snap_m} m. Le trajet s’arrête sur le réseau cartographié.`),
            steps,el('small',data.attribution),
        );
        ui.status.textContent='Itinéraire proposé jusqu’au secteur à vérifier.';
    }catch(error){
        if(ticket===requestId)ui.status.textContent=`Itinéraire indisponible · ${error.message}`;
    }finally{
        if(ticket===requestId){
            busy=false;
            ui.consent.checked=false;
            controls();
        }
    }
}

api.setConnected=connected=>{
    if(online===connected)return;
    online=connected;
    if(ui&&context)paint();
    if(online&&configuration?.status==='PROVIDER_UNAVAILABLE')configure();
};
api.update=({session,map,receiver,connected,geographic})=>{
    if(!ui){
        mount();
        if(!ui)return;
        configure();
    }
    context={session,map,receiver,inputs:routeInputs(session,receiver,geographic)};
    online=connected;
    paint();
};
})(typeof window!=='undefined'?window:globalThis);

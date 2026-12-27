'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const code=fs.readFileSync('apps/web/pluto-guidance.js','utf8');
const simple={};vm.runInNewContext(code,{window:simple});
const ui=simple.DoramPlutoGuidance;
assert(ui.render().includes('Mesurer ici — rester immobile'));
assert(ui.render().includes('trois nouvelles captures après cette déclaration'));
assert(ui.render().includes('max="2484"'));
assert(ui.render().includes('max="20"'));
assert(ui.render().includes('Aucun ordre n’est envoyé au drone'));
assert(ui.renderState({}).includes('Commencer une série'));
const sample={session:{frequency_hz:2402000000,bandwidth_hz:2000000,source_label:'<img src=x onerror=alert(1)>',antenna_label:'Antenne <b>',controlled_source:true},
 points:[{mode:'REAL',x_m:0,y_m:0,power_db:-40},{mode:'REAL',x_m:2,y_m:1,power_db:-35}],
 analysis:{status:'EXPERIMENTAL_GUIDANCE',reason:'Comparer <la source>',suggestion:{label:'Aller <gauche>',x_m:1,y_m:2},gradient_db_per_m:[1,2],distance_m:null,limits:['<script>test</script>']}};
let html=ui.renderState(sample);
assert(html.includes('Prochain point de mesure proposé'));
assert(html.includes('Aller &lt;gauche&gt;'));
assert(html.includes('&lt;img src=x onerror=alert(1)&gt;'));
assert(!html.includes('<img src=x'));
assert(html.includes('&lt;script&gt;test&lt;/script&gt;'));
assert(html.includes('inconnue sans calibration et mesure actuelle exploitables'));
assert(html.includes('Présence humaine : non établie'));
assert(html.includes('pas une personne trouvée'));
assert(!html.includes('NaN'));
html=ui.renderState({...sample,session:{...sample.session,controlled_source:false}});
assert(html.includes('Source non confirmée'));
assert(!html.includes('Aller &lt;gauche&gt;'));
assert(!html.includes('Cercle orange'));
html=ui.renderState({...sample,analysis:{...sample.analysis,status:'INSUFFICIENT_DATA'}});
assert(!html.includes('Prochain point de mesure proposé'));
assert(!html.includes('Cercle orange'));
for (const status of ['STALE','AWAITING_NEW_POINT','READY','UNRECOGNIZED_STATUS']) {
 html=ui.renderState({...sample,analysis:{...sample.analysis,status}});
 assert(!html.includes('Prochain point de mesure proposé'));
 assert(!html.includes('Cercle orange'));
}
const calibrated={...sample,analysis:{...sample.analysis,distance_m:5,distance_interval_m:[3,9]}};
html=ui.renderState({...calibrated,collection:{status:'WAITING_FOR_CAPTURE',pose:{x_m:2,y_m:1,heading_deg:0},collected_captures:1,target_captures:3}});
assert(html.includes('Rester immobile'));
assert(html.includes('1 / 3 captures'));
assert(!html.includes('Prochain point de mesure proposé'));
assert(!html.includes('Cercle orange'));
assert(!html.includes('Intervalle conditionnel'));
assert(!html.includes('Variation locale estimée'));
html=ui.renderState({...calibrated,collection:{status:'ERROR',last_error:'USB <offline>'}});
assert(html.includes('USB &lt;offline&gt;'));
assert(!html.includes('Cercle orange'));
assert(!html.includes('Intervalle conditionnel'));
html=ui.renderState({...calibrated,last_error:'Requête refusée'});
assert(!html.includes('Cercle orange'));
assert(!html.includes('Intervalle conditionnel'));
html=ui.renderState({...sample,points:[{mode:'SIMULATED',x_m:100,y_m:100,power_db:25}],analysis:{...sample.analysis,suggestion:null,distance_m:5,distance_interval_m:[3,9]}});
assert(html.includes('Intervalle conditionnel'));
assert(!html.includes('<svg'));

(async()=>{
 const nodes=new Map(),timers=new Map(),listeners=new Map(),calls=[];let seq=0,mode='ok',aborted=false;
 const defaults={'guidance-frequency':'2402','guidance-bandwidth':'2','guidance-antenna':'Antenne noire','guidance-source':'Balise test','guidance-x':'1','guidance-y':'2','guidance-heading':'0','guidance-known-distance':''};
 const node=id=>{
  if(!nodes.has(id))nodes.set(id,{innerHTML:'',textContent:'',className:'',disabled:false,checked:id==='guidance-controlled',value:defaults[id]??'',
   events:new Map(),addEventListener(e,fn){this.events.set(e,fn);},removeEventListener(e,fn){if(this.events.get(e)===fn)this.events.delete(e);}});
  return nodes.get(id);
 };
 const document={hidden:false,getElementById:node,addEventListener:(e,fn)=>listeners.set(e,fn),removeEventListener:e=>listeners.delete(e)};
 const runtime={};let finish,serverData=sample;
 vm.runInNewContext(code,{window:runtime,document,AbortController,
  setTimeout:(fn,delay)=>{assert.equal(delay,5000);timers.set(++seq,fn);return seq;},clearTimeout:id=>timers.delete(id),
  fetch:async(url,options)=>{
   calls.push({url,method:options.method||'GET',body:options.body});
   options.signal.addEventListener('abort',()=>{aborted=true;});
   if(mode==='pending')return await new Promise(resolve=>{finish=resolve;});
   if(mode==='error')return {ok:false,status:409,json:async()=>({error:'Capture déjà utilisée'})};
   if(options.method==='POST'){
    if(url.endsWith('/point'))serverData={...sample,collection:{status:'WAITING_FOR_CAPTURE',pose:JSON.parse(options.body),collected_captures:0,target_captures:3}};
    else if(url.endsWith('/cancel'))serverData={...sample,collection:{status:'CANCELLED',collected_captures:0,target_captures:3}};
    else serverData={...sample,collection:{status:'IDLE',collected_captures:0,target_captures:3}};
   }
   return {ok:true,json:async()=>serverData};
  }});
 const instance=runtime.DoramPlutoGuidance;
 instance.mount();await new Promise(setImmediate);
 assert.equal(calls.length,1);assert.equal(calls[0].method,'GET');assert.equal(calls[0].url,'/api/pluto/guidance');
 assert.equal(node('guidance-add-point').disabled,false);
 assert.equal(node('guidance-x').value,'1');
 const submit=id=>node(id).events.get('submit')({preventDefault(){}});
 await submit('guidance-config-form');
 assert.equal(calls.at(-1).method,'POST');assert.equal(calls.at(-1).url,'/api/pluto/guidance/configure');
 assert.deepEqual(JSON.parse(calls.at(-1).body),{frequency_hz:2402000000,bandwidth_hz:2000000,antenna_label:'Antenne noire',source_label:'Balise test',controlled_source:true});
 await submit('guidance-point-form');
 const body=JSON.parse(calls.at(-1).body);
 assert.deepEqual(body,{x_m:1,y_m:2,heading_deg:0,known_distance_m:null});
 assert(!('power_db' in body));assert(!('capture_id' in body));
 assert.equal(node('guidance-add-point').disabled,true);
 assert.equal(node('guidance-configure').disabled,true);
 assert.equal(node('guidance-x').disabled,true);
 assert.equal(node('guidance-cancel').hidden,false);
 assert(node('guidance-message').textContent.includes('Rester immobile'));
 assert(!node('guidance-result').innerHTML.includes('Cercle orange'));
 const pendingCalls=calls.length;await submit('guidance-config-form');await submit('guidance-point-form');assert.equal(calls.length,pendingCalls);
 await node('guidance-cancel').events.get('click')();
 assert.equal(calls.at(-1).url,'/api/pluto/guidance/cancel');assert.equal(calls.at(-1).body,'{}');
 assert.equal(node('guidance-add-point').disabled,false);assert.equal(node('guidance-x').disabled,false);
 assert.equal(node('guidance-cancel').hidden,true);
 mode='error';await submit('guidance-point-form');
 assert.equal(node('guidance-message').textContent,'Capture déjà utilisée');
 assert.equal(node('guidance-x').value,'1');assert(node('guidance-result').innerHTML.includes('Série'));
 assert(!node('guidance-result').innerHTML.includes('Cercle orange'));
 const count=calls.length;node('guidance-x').value='';await submit('guidance-point-form');
 assert.equal(calls.length,count);assert(node('guidance-message').textContent.includes('valeur numérique finie'));
 document.hidden=true;listeners.get('visibilitychange')();assert.equal(timers.size,0);
 mode='pending';document.hidden=false;listeners.get('visibilitychange')();await new Promise(setImmediate);
 const before=node('guidance-result').innerHTML;
 instance.unmount();assert(aborted);assert.equal(timers.size,0);assert.equal(listeners.size,0);
 assert.equal(node('guidance-config-form').events.size,0);assert.equal(node('guidance-point-form').events.size,0);
 assert.equal(node('guidance-cancel').events.size,0);
 finish({ok:true,json:async()=>({...sample,last_error:'late response'})});await new Promise(setImmediate);
 assert.equal(node('guidance-result').innerHTML,before);assert.equal(timers.size,0);
 console.log('pluto-guidance: future-capture collection, stationary/cancel controls, stale/error advice gates, source gates, escaping, GET-only mount and lifecycle passed');
})().catch(error=>{console.error(error);process.exitCode=1;});

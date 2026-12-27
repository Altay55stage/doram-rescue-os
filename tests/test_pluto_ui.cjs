'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const code = fs.readFileSync('apps/web/pluto-ui.js','utf8');
const window = {};
vm.runInNewContext(code,{window});
const ui = window.DoramPluto;
assert(ui.render().includes('Trois modules, trois rôles'));
assert(ui.render().includes('https://github.com/NVIDIA/aerial-isac-sdk'));
assert(ui.renderResult({mode:'REAL'}).includes('Aucune capture réelle disponible'));
const latest={captured_utc:'2026-12-08T13:29:13Z',sample_count:1048576,nominal_duration_s:.034,
 settings:{frequency_hz:2400000000,sample_rate_sps:30720000,rf_bandwidth_hz:18000000,gain_mode:'slow_attack',gain_db:69},
 quality:{near_scale_limit_fraction:.0386,clipping_detected:true},
 spectrum:{frequency_hz:[2399000000,2400000000,2401000000],power_relative_db:[-30,-10,-20]},
 candidates:[{center_hz:2400000000,width_hz:1000000,above_floor_db:20,bandwidth_valid:true,touches_edge:false,protocol:'UNKNOWN'}],notes:['<script>unsafe</script>']};
let html=ui.renderResult({mode:'REAL',latest,stale:true,age_s:90,last_error:'USB <offline>'});
assert(html.includes('USB &lt;offline&gt;'));
assert(html.includes('Mesure ancienne'));
assert(html.includes('Saturation à corriger'));
assert(html.includes('Capture saturée'));
assert(html.includes('Non validée'));
assert(!html.includes('Exploitable sous'));
assert(html.includes('&lt;script&gt;unsafe&lt;/script&gt;'));
assert(html.includes('Distance et présence humaine : inconnues'));
assert(!html.includes('NaN'));
assert(!ui.renderResult({mode:'SIMULATED',latest}).includes('MESURE RÉELLE'));
const unclipped={...latest,quality:{clipping_detected:false}};
html=ui.renderResult({mode:'REAL',latest:unclipped,age_s:1});
assert(html.includes('Exploitable sous les hypothèses'));
html=ui.renderResult({mode:'REAL',latest:{...unclipped,candidates:[{...latest.candidates[0],touches_edge:true}]}});
assert(html.includes('Signal au bord de la fenêtre'));
assert(!html.includes('Exploitable sous'));
const detector={name:'NVIDIA <CA-CFAR>',nominal_pfa:.001,pfa_validated:false,cfar_bins:12,
 guard_cells:7,training_cells:30,status:'ADAPTED_WINDOW_TO_SPAN',guard_half_width_hz:100000,eligible_bins:1900};
html=ui.renderResult({mode:'REAL',latest:{...unclipped,detector,candidates:[
 {...latest.candidates[0],cfar_supported:true},
 {...latest.candidates[0],cfar_supported:false},
 {...latest.candidates[0],cfar_supported:null}]}});
assert(html.includes('Détection CFAR NVIDIA'));
assert(html.includes('Le composant CA-CFAR est appliqué'));
assert(html.includes('Confirmé au seuil local'));
assert(html.includes('Non confirmé'));
assert(html.includes('Fenêtre CFAR incomplète'));
assert(html.includes('Pfa non validée expérimentalement'));
assert(html.includes('ni une probabilité de présence humaine'));
assert(html.includes('fenêtre CFAR a été adaptée'));
assert(html.includes('NVIDIA &lt;CA-CFAR&gt;'));
assert(!html.includes('<CA-CFAR>'));
assert(ui.render().includes('composant CA-CFAR intégré'));
assert(ui.render().includes('href="/nvidia-reference.html"'));
assert(ui.render().includes('Seuls les annotations et les métadonnées sont téléchargés'));
assert(ui.render().includes('les captures Pluto restent indépendantes'));
assert(!ui.renderResult({mode:'REAL',latest:unclipped}).includes('Détection CFAR NVIDIA · méthode'));

(async()=>{
 const calls=[],nodes=new Map(),timers=new Map(),listeners=new Map();let sequence=0,getCount=0,aborted=false;
 const node=id=>{
  if(id==='pluto-spectrum')return null;
  if(!nodes.has(id))nodes.set(id,{textContent:'',innerHTML:'',disabled:false,addEventListener(event,fn){this[event]=fn;}});
  return nodes.get(id);
 };
 const document={hidden:false,getElementById:node,addEventListener:(event,fn)=>listeners.set(event,fn),removeEventListener:event=>listeners.delete(event)};
 const runtime={addEventListener:(event,fn)=>listeners.set('window:'+event,fn),removeEventListener:event=>listeners.delete('window:'+event)};
 vm.runInNewContext(code,{window:runtime,document,AbortController,
  setTimeout:(fn,delay)=>{assert.equal(delay,3000);timers.set(++sequence,fn);return sequence;},
  clearTimeout:id=>timers.delete(id),
  fetch:async(url,options)=>{
   calls.push({url,method:options.method||'GET'});
   options.signal.addEventListener('abort',()=>{aborted=true;});
   if(options.method==='POST')return {ok:true,json:async()=>({ok:true})};
   getCount++;
   if(getCount===4)throw Error('USB unavailable');
   return {ok:true,json:async()=>({mode:'REAL',status:'WAITING',running:getCount!==2,latest,age_s:1,stale:false})};
  }});
 runtime.DoramPluto.mount();await new Promise(setImmediate);
 assert.deepEqual(calls,[{url:'/api/pluto',method:'GET'}]);
 assert.equal(node('pluto-start').disabled,true);
 assert.equal(node('pluto-stop').disabled,false);
 await node('pluto-stop').click();await new Promise(setImmediate);
 assert(calls.some(c=>c.url==='/api/pluto/stop'&&c.method==='POST'));
 assert.equal(node('pluto-start').disabled,false);
 await node('pluto-start').click();await new Promise(setImmediate);
 assert(calls.some(c=>c.url==='/api/pluto/start'&&c.method==='POST'));
 const callback=[...timers.values()].at(-1);await callback();await new Promise(setImmediate);
 assert(node('pluto-result').innerHTML.includes('USB unavailable'));
 assert(node('pluto-result').innerHTML.includes('Mesure ancienne'));
 assert(node('pluto-result').innerHTML.includes('MESURE RÉELLE'));
 document.hidden=true;listeners.get('visibilitychange')();
 assert.equal(timers.size,0);
 const count=calls.length;document.hidden=false;listeners.get('visibilitychange')();await new Promise(setImmediate);
 assert.equal(calls.length,count+1);
 runtime.DoramPluto.unmount();
 assert(aborted);assert.equal(timers.size,0);assert.equal(listeners.size,0);
 const app=fs.readFileSync('apps/web/app.js','utf8'),index=fs.readFileSync('apps/web/index.html','utf8');
 assert(app.includes("['pluto','Réception SDR']"));
 assert(app.includes('window.DoramPluto?.unmount()'));
 assert(index.includes('/pluto-ui.js'));assert(index.includes('/pluto.css'));
 console.log('pluto-ui: real-only rendering, quality gates, stale/error retention, escaping, read-only mount, explicit controls and lifecycle cleanup passed');
})().catch(error=>{console.error(error);process.exitCode=1;});

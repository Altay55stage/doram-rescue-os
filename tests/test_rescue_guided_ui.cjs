const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const ctx=vm.createContext({});vm.runInContext(fs.readFileSync('apps/web/rescue-guided.js','utf8'),ctx);const u=ctx.RescueGuide;
assert.equal(u.view().state,'IDLE');assert.equal(u.view().canMeasure,false);
assert.equal(u.view({state:'MOVE_FORWARD',target:{x_m:2,y_m:0}}).moving,true);
assert.match(u.view({state:'MOVE_FORWARD',target:{x_m:2,y_m:0}}).target,/X 2.0 m/);
assert.equal(u.view({state:'SIGNAL_LOST'}).arrow,'⊘');assert.equal(u.view({state:'COMPLETED'}).canMeasure,false);
for(const state of ['BASELINE','MEASURE','INCONCLUSIVE','SIGNAL_LOST'])assert.equal(u.view({state}).canMeasure,true);
assert.doesNotMatch(u.view({target:{x_m:NaN,y_m:Infinity}}).target,/NaN|Infinity/);
const html=fs.readFileSync('experiments/rescue-os-legacy.html','utf8');assert.match(html,/rescue-guided.js/);assert.match(html,/Parcours manuel avancé/);assert.match(html,/id="measure"/);
console.log('Guided UI: declared movements, persistent session states, measurement gates, preserved manual interface passed.');

assert.doesNotMatch(u.zoneHTML({guidance:{B:{estimate:{x_m:NaN,y_m:2,uncertainty_m:3}}}}),/X NaN/);
assert.match(u.zoneHTML({guidance:{B:{source_association:'ESTABLISHED',estimate:{x_m:2,y_m:3,uncertainty_m:4}}}}),/X 2.0 m/);
assert.match(u.zoneHTML({guidance:{B:{source_association:'NOT_ESTABLISHED',estimate:{x_m:2,y_m:3,uncertainty_m:4}}}}),/non déterminée/);

assert.match(u.view({measurement_source:'NATIVE_WIFI'}).progress,/cinq relectures/);
const wifi=u.wifiHTML({id:'guided_test',measurement_source:'NATIVE_WIFI',native_source:{bssid:'<script>',channel:44},last_measurement:{power_db:-64,scatter_db:1.5}});
assert.match(wifi,/-64.0 dBm/);assert.match(wifi,/canal 44/);assert.match(wifi,/report\?id=guided_test/);assert.doesNotMatch(wifi,/<script>/);
assert.equal(u.wifiHTML({measurement_source:'SDR'}),'');

assert.match(u.permissionMessage({status:'PENDING',note:'generic'}),/Répondre à la demande macOS/);
assert.match(u.permissionMessage({status:'DENIED'}),/Service de localisation/);
assert.match(u.permissionMessage({status:'AUTHORIZED'}),/Mesurer ici/);

const initialWifi=u.view({measurement_source:'NATIVE_WIFI',state:'MOVE_FORWARD',label:'AVANCER'});
assert.equal(initialWifi.label,'DÉPLACEMENT TEST');assert.equal(initialWifi.arrow,'↔');assert.equal(initialWifi.exploratory,true);assert.equal(initialWifi.moving,true);
assert.equal(u.view({measurement_source:'NATIVE_WIFI',state:'CONTINUE'}).exploratory,false);

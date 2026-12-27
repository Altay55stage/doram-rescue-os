/* NVIDIA measured replay presentation gates and data integrity. */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const context=vm.createContext({});
vm.runInContext(fs.readFileSync('apps/web/rescue-isac.js','utf8'),context);
const ui=context.RescueISAC,plain=x=>JSON.parse(JSON.stringify(x));
const frame={time_s:9.125,range_m:[0,1,2],range_rate_mps:[1,0,-1],power_db:[[1,2,3],[2,4,2],[0,2,0]],detections:[{range_m:1,range_rate_mps:0,track_id:'<script>x</script>'}],ground_truth:[{target:'person_<img>',range_m:1.2,range_rate_mps:-.1}]};
const report={mode:'REPLAY',frames:[frame],tracks:[{id:'one',points:[{time_s:9,range_m:1},{time_s:10,range_m:2}]}]};
assert.equal(ui.frames(report).length,1);
assert.equal(ui.frames({...report,mode:'SIMULATED'}).length,0);
assert.equal(ui.frames({...report,mode:'REAL'}).length,0);
assert.equal(ui.frames({mode:'REPLAY',frames:[{...frame,power_db:[[0]]}]}).length,0);
assert.equal(ui.frames({mode:'REPLAY',frames:[{...frame,time_s:null}]}).length,0);
assert.equal(ui.frames({mode:'REPLAY',frames:[{...frame,range_m:[1,1,1]}]}).length,0);
assert.equal(ui.frames({mode:'REPLAY',frames:[{...frame,range_rate_mps:[0,1,-1]}]}).length,0);
assert.equal(ui.frames({mode:'REPLAY',frames:[{...frame,range_m:[0,NaN,2]}]}).length,0);
assert.equal(ui.frames({mode:'REPLAY',frames:[{...frame,power_db:[[1,2,3],[2,Infinity,2],[0,2,0]]}]}).length,0);
assert.deepEqual(plain(ui.series({...report,tracks:[{id:'one',points:[{time_s:9,range_m:1},{time_s:'10',range_m:2}]}]})),[{id:'one',points:[{time_s:9,range_m:1}]}]);
assert.deepEqual(plain(ui.series({...report,mode:'REAL'})),[]);
const table=ui.frameTable(frame);assert.match(table,/1\.20/);assert.match(table,/Référence/);assert.doesNotMatch(table,/<script>|<img>/);
assert.match(ui.metricRows({range_rmse_m:1.23456,range_mae_m:Infinity,unrelated:99}),/1\.2346/);assert.doesNotMatch(ui.metricRows({unrelated:99,range_rmse_m:NaN}),/99|NaN/);
assert.match(ui.trackSVG(report),/<polyline/);assert.doesNotMatch(ui.trackSVG({...report,tracks:[{id:'<script>',points:[{time_s:1,range_m:NaN}]}]}),/<polyline|<script>/);
const provenance=ui.provenanceHTML({provenance:{sdk_commit:'<script>',dataset_revision:'test',sdk_license:'Apache-2.0',dataset_license:'CC-BY-4.0'}});assert.match(provenance,/CC-BY-4\.0/);assert.doesNotMatch(provenance,/<script>/);
assert.equal(JSON.stringify(frame),JSON.stringify(report.frames[0])); // Rendering does not rewrite measured data or truth.
const source=fs.readFileSync('apps/web/rescue-isac.js','utf8');assert.match(source,/\/api\/lab\/nvidia-isac/);assert.doesNotMatch(source,/\/api\/pluto|Math\.random|setInterval/);
console.log('NVIDIA ISAC UI: measured REPLAY gate, finite aligned maps, provenance escaping, independent detections/truth, tracks and CPU-only action passed.');

const metrics={truth_samples:8,matched_samples:0,missed_truth_samples:8,unmatched_detections:5};
assert.match(ui.metricRows(metrics),/Références manquées/);
assert.match(ui.metricRows(metrics),/Détections sans référence associée/);
assert.match(ui.outcomeHTML({metrics:{truth_samples:8,matched_samples:0,unmatched_detections:5}}),/0 \/ 8 références appariées/);
assert.match(ui.outcomeHTML({metrics:{truth_samples:8,matched_samples:0,unmatched_detections:5}}),/5 pics sans correspondance/);
assert.match(ui.outcomeHTML({metrics:{truth_samples:8,matched_samples:0,unmatched_detections:5}}),/ne sont pas calculables/);

assert.doesNotMatch(source, /style=|\.style\./, 'ISAC rendering must respect the app CSP');

const compared={mode:'REPLAY',input_kind:'NVIDIA_5G_SRS_TRACE',windows:8,methods:{
  gram_rank_1:{metrics:{matched_samples:3},common_pair_errors:{count:3,range_rmse_m:.85}},
  gram_rank_1_neural_mti:{metrics:{matched_samples:6},common_pair_errors:{count:3,range_rmse_m:1.05}}
}};
assert.match(ui.comparisonHTML(compared,true),/Gram · rang 1 \+ NeuralMTI/);
assert.match(ui.comparisonHTML(compared,true),/Grille 128 × 4096/);
assert.doesNotMatch(ui.comparisonHTML(compared),/Gram · rang 1 \+ NeuralMTI/);
assert.equal(ui.comparisonHTML({...compared,mode:'REAL'},true),'');

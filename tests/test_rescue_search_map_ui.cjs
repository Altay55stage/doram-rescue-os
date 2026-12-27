const test=require('node:test');const assert=require('node:assert/strict');const ui=require('../apps/web/rescue-search-map.js');
test('no geographic coordinates without explicit complete anchor',()=>{assert.equal(ui.geographic({x_m:1,y_m:2},null),null);assert.equal(ui.geographic({x_m:1,y_m:2},{latitude_deg:47,longitude_deg:6}),null);});
test('axis transform respects east and north',()=>{const p=ui.geographic({x_m:10,y_m:0},{latitude_deg:47,longitude_deg:6,x_axis_bearing_deg:90});assert.ok(Math.abs(p[0]-47)<1e-8);assert.ok(p[1]>6);});
test('unknown sources have no candidate polygon',()=>{const s={sources:[{id:'one',zone:{status:'UNKNOWN',estimate:{x_m:0,y_m:0}}}],track:[],events:[]};assert.ok(!ui.localSVG(s).includes('<polygon'));assert.ok(ui.sourceHTML(s.sources[0]).includes('Localisation indéterminée'));assert.ok(ui.sourceHTML(s.sources[0]).includes('Présence humaine non déterminée'));});
test('only calculated finite polygons appear, receiver marker independent',()=>{const zone={status:'ESTIMATED',polygon:[{x_m:1,y_m:1},{x_m:2,y_m:1},{x_m:1,y_m:2}]};assert.equal(ui.validZone(zone),true);assert.ok(ui.localSVG({sources:[{id:'A',zone}],track:[],events:[]}).includes('<polygon'));assert.ok(!ui.localSVG({sources:[{id:'A',zone}],track:[],events:[]}).includes('<circle'));zone.polygon[0].x_m=NaN;assert.equal(ui.validZone(zone),false);});
test('labels escape untrusted names',()=>assert.ok(!ui.sourceHTML({id:'<script>bad</script>'}).includes('<script>')));
test('live position requires real bounded coordinates and never defaults to a station',()=>{
 assert.equal(ui.liveCoordinate({mode:'REAL',latitude_deg:48}),null);
 assert.equal(ui.liveCoordinate({mode:'SIMULATED',latitude_deg:48,longitude_deg:2}),null);
 assert.deepEqual(ui.liveCoordinate({mode:'REAL',latitude_deg:48,longitude_deg:2}),[48,2]);
});
test('receiver markers and routing refuse old moving fixes',()=>{
 const receiver={status:'CURRENT',mode:'REAL',latitude_deg:48,longitude_deg:2,timestamp_s:90,
  freshness_limit_s:5};
 assert.equal(ui.currentReceiver(receiver,100),null);
 assert.equal(ui.currentReceiver(receiver,94),receiver);
});
test('measured trail does not join separate sources or gaps',()=>{
 const item={mode:'REAL',latitude_deg:47,longitude_deg:6,source:'GNSS',
  semantics:'MEASURED_RECEIVER_TRAIL_NOT_PLANNED_PATH'};
 const track=[1,3,200,201].map(timestamp_s=>({...item,timestamp_s}));
 track[3].source='BROWSER';
 assert.deepEqual(ui.liveTrackSegments(track).map(points=>points.length),[2,1,1]);
});
test('coverage displays sampling gaps and spatial abstention even with real windows',()=>{
 const html=ui.coverageHTML({mode:'REAL',capture_windows:1,usable_windows:1,georeferenced_windows:0,
  sampled_duration_s:.065536,window_s:300,unobserved_frequency_intervals_hz:[[2400e6,2420e6]]},false);
 assert.match(html,/2400\.000–2420\.000/);
 assert.match(html,/Étendue spatiale indéterminée/);
 assert.match(html,/Dernier relevé connu/);
});
test('warm/cold is labeled by provenance and expires even without a new response',()=>{
 const when='2026-12-16T00:00:00+00:00';
 const source={current:true,reason:'Essayer un autre axe et remesurer.',points:[{
  tone:'HOT',position:{x_m:2,y_m:0,accuracy_m:1},power_db:-57,power_unit:'dBm',captured_utc:when,
  comparison:{change_db:7,threshold_db:3}
 }]};
 const real={mode:'REAL',live_age_limit_s:120};
 assert.match(ui.guidanceHTML(real,source,true,Date.parse(when)+1000),/autre axe/);
 assert.match(ui.guidanceHTML(real,source,true,Date.parse(when)+125000),/périmée/);
 assert.doesNotMatch(ui.guidanceHTML(real,source,false,Date.parse(when)),/autre axe/);
 assert.match(ui.guidanceHTML({mode:'REPLAY'},source,false),/REPLAY/);
 assert.match(ui.guidanceHTML({},null,true),/Source non attribuée/);
 const plan=ui.localSVG({},source);
 assert.match(plan,/Chaud.*7\.0 dB/);
 assert.doesNotMatch(plan,/<polygon/);
});
test('conditionally calibrated modeled coverage requires a valid anchored REAL polygon',()=>{
 const model={status:'CALIBRATED_CONDITIONAL',mode:'REAL',radius_m:12,calibration_id:'ref',
  receiver:{mode:'REAL',latitude_deg:48,longitude_deg:2},
  geometry:{type:'Polygon',coordinates:[[[2,48],[2.001,48],[2.001,48.001],[2,48]]]}};
 assert.deepEqual(ui.conditionalGeometry(model)[1],[48,2.001]);
 assert.match(ui.rangeHTML(model),/Portée conditionnelle/);
 assert.equal(ui.conditionalGeometry({...model,mode:'SIMULATED'}),null);
 assert.equal(ui.conditionalGeometry({...model,receiver:{}}),null);
 assert.match(ui.rangeHTML({...model,calibration_id:null}),/Portée inconnue/);
});
test('screen-space bearing reflects a bound real capture and carries no radius',()=>{
 const w={mode:'REAL',antenna_confirmed_utc:'2026-12-23T12:00:00Z',antenna_orientation_deg:0};
 assert.equal(ui.observedBearing(w),0);
 assert.equal(ui.observedBearing({...w,mode:'SIMULATED'}),null);
 assert.equal(ui.observedBearing({...w,antenna_confirmed_utc:null}),null);
 assert.equal(ui.observedBearing({...w,antenna_orientation_deg:361}),null);
});

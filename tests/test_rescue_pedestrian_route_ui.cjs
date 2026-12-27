const assert = require('node:assert/strict');
const {routeInputs} = require('../apps/web/rescue-pedestrian-route.js');

const geo=(point,origin)=>point&&origin?[47.5,6.801]:null;
const receiver={mode:'REAL',status:'CURRENT',latitude_deg:47.5,longitude_deg:6.8,accuracy_m:5};
const source={source_id:'WIFI:test',freshness:'CURRENT_ELIGIBLE',
    zone:{mode:'REAL',status:'ESTIMATED',polygon:[{},{},{}],estimate:{x_m:80,y_m:0},
          uncertainty:{radius_m:8}}};
const session={mode:'REAL',anchor:{latitude_deg:47.5},sources:[source]};

assert.deepEqual(routeInputs(session,receiver,geo),{origin:{latitude_deg:47.5,longitude_deg:6.8},
    dests:[{id:'WIFI:test',destination:{latitude_deg:47.5,longitude_deg:6.801},radius:8}]});
for(const mode of ['REPLAY','SIMULATED'])assert.deepEqual(routeInputs({...session,mode},receiver,geo).dests,[]);
assert.deepEqual(routeInputs(session,{...receiver,status:'STALE'},geo).dests,[]);
assert.deepEqual(routeInputs(session,{...receiver,accuracy_m:70},geo).dests,[]);
assert.deepEqual(routeInputs(session,{...receiver,latitude_deg:null},geo).dests,[]);
assert.deepEqual(routeInputs({...session,anchor:null},receiver,geo).dests,[]);
assert.deepEqual(routeInputs({...session,sources:[{...source,freshness:'STALE'}]},receiver,geo).dests,[]);
assert.deepEqual(routeInputs({...session,sources:[{...source,source_id:'UNKNOWN'}]},receiver,geo).dests,[]);
console.log('Pedestrian routing visibility uses current REAL coordinates and attributable candidate zones only.');

'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const window={};
vm.runInNewContext(fs.readFileSync('apps/web/usrp-ble-ui.js','utf8'),{window});
const {render,renderResult}=window.DoramBLE;
assert(render().includes('port RX2'));
assert(render().includes('Le Bluetooth du Mac n’intervient pas'));
assert(render().includes('disabled'));
assert(renderResult(null).includes('Aucune analyse'));
const empty=renderResult({mode:'REAL',decoded_crc_packets:0,advertising_packets:0,sources:[]});
assert(empty.includes('Aucun paquet BLE validé'));
assert(empty.includes('ne démontre pas une absence'));
assert(empty.includes('ne sont pas un nombre de téléphones'));
const result=renderResult({mode:'REAL',source:'USRP_RX2',created_utc:'2026-11-17T14:00:00Z',decoded_crc_packets:20,advertising_packets:18,sources:[{id:'abc123',packet_count:18,frequencies_hz:[2402e6],relative_power_db_median:-45.5}],captures:[{run_id:'test',frequency_hz:2403e6,sample_rate_sps:4e6,antenna_port:'RX2',quality:{overflow_events:2,timeouts:0,estimated_missing_samples:50}}],limits:['No calibrated distance']});
assert(result.includes('Mesures réelles'));
assert(result.includes('2402')||result.includes('2 402'));
assert(result.includes('dB relatifs'));
assert(result.includes('pas une puissance calibrée en dBm'));
assert(result.includes('Pertes de réception signalées'));
assert(result.includes('No calibrated distance'));
assert(renderResult({mode:'SIMULATED'}).includes('ne valide pas une réception matérielle réelle'));
const injection=renderResult({mode:'<img src=x>',source:'<script>alert(1)</script>',sources:[{id:'<svg onload=alert(1)>',packet_count:NaN,relative_power_db_median:NaN}],captures:[{run_id:'<iframe>',antenna_port:'<img src=x>'}],limits:['<script>bad</script>']});
assert(!injection.includes('<script>'));
assert(!injection.includes('<iframe>'));
assert(!injection.includes('<svg'));
assert(!injection.includes('NaN'));
assert(injection.includes('&lt;script&gt;'));
console.log('usrp-ble-ui: USRP provenance, zero/unknown/simulated results, uncalibrated levels, losses and escaped output passed');

(async()=>{
  const calls=[];
  const nodes=new Map();
  const node=id=>{if(!nodes.has(id))nodes.set(id,{textContent:'',innerHTML:'',disabled:false,addEventListener(name,callback){this[name]=callback;}});return nodes.get(id);};
  const runtime={};
  const response=value=>Promise.resolve({ok:true,status:200,json:async()=>value});
  vm.runInNewContext(fs.readFileSync('apps/web/usrp-ble-ui.js','utf8'),{
    window:runtime,document:{getElementById:node},AbortController,
    fetch:(url,options)=>{calls.push({url,method:options.method||'GET'});if(url==='/api/ble/status')return response({available:true,last_analysis:null,active_job:null});if(url==='/api/ble/scan')return response({job_id:'sample'});return response({status:'completed',result:{mode:'REAL',source:'USRP_RX2',decoded_crc_packets:5,advertising_packets:5,sources:[]}});},
    setInterval:()=>1,clearInterval(){},setTimeout:()=>2,clearTimeout(){},Date
  });
  runtime.DoramBLE.mount();
  await new Promise(setImmediate);
  assert.deepEqual(calls,[{url:'/api/ble/status',method:'GET'}],'mount must not request acquisition');
  assert.equal(node('usrpb-scan').disabled,false);
  await node('usrpb-scan').click();
  await new Promise(setImmediate);
  assert.equal(calls.filter(c=>c.method==='POST').length,1,'an explicit click starts exactly one scan');
  assert(calls.some(c=>c.url==='/api/jobs/sample'));
  assert(node('usrpb-result').innerHTML.includes('Paquets BLE à CRC valide'));
  assert.equal(node('usrpb-scan').disabled,false);
  runtime.DoramBLE.unmount();
  console.log('usrp-ble-ui: GET-only mount, explicit capture, job completion and lifecycle cleanup passed');
})().catch(error=>{console.error(error);process.exitCode=1;});

const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const ts=require('typescript');
require.extensions['.ts']=(module,file)=>module._compile(ts.transpileModule(fs.readFileSync(file,'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020,esModuleInterop:true}}).outputText,file);
const obs=require('./observation-store.ts');
const {recordedForecast}=require('./forecast-store.ts');
const {observationTileKeys}=require('./observation-cache.ts');
const {INTERVALS}=require('./chart-utils.ts');

test('CSV preserves BOM, quoted comma/newline and escaped quotes',()=>{
 const rows=obs.parseCsv('\ufeffa,b,c\r\n"first,field","line1\nline2","quote""value"\r\n');
 assert.deepEqual(rows,[['a','b','c'],['first,field','line1\nline2','quote"value']]);
 assert.throws(()=>obs.parseCsv('a,b\n"unfinished'));
});
test('observations preserve nulls, Korean time and latest duplicate revision',()=>{
 const csv='관측일시,저수위(EL.m),유역대표강우_근사_10분(mm),여수토(수문) 방류량(m3)\n2026-10-20 09:00,248,,NaN\n2026-10-20 09:00,249,0,100\n2026-10-20 09:10,,,\n';
 const rows=obs.observationRows(csv);assert.equal(rows.length,2);assert.deepEqual(rows[0],[Date.parse('2026-10-20T09:00:00+09:00'),249,0,1]);assert.deepEqual(rows[1].slice(1),[null,null,null]);
});
test('monthly memory cache refreshes when the source CSV changes',async()=>{
 const root=fs.mkdtempSync(path.join(os.tmpdir(),'hydro-obs-'));try{
  const dir=path.join(root,'output/processed_training');fs.mkdirSync(dir,{recursive:true});const file=path.join(dir,'2026_10.csv');
  const header='관측일시,저수위(EL.m),유역대표강우_근사_10분(mm),여수토(수문) 방류량(m3)\n';
  const t=Date.parse('2026-10-20T09:00:00+09:00');fs.writeFileSync(file,header+'2026-10-20 09:00,1,,2\n');assert.equal((await obs.readObservations(t,t,root))[0][1],1);
  fs.writeFileSync(file,header+'2026-10-20 09:00,300,,2\n');assert.equal((await obs.readObservations(t,t,root))[0][1],300);
 }finally{fs.rmSync(root,{recursive:true,force:true});}
});
test('fast forecast lookup distinguishes no record and newest immutable issued revision',async()=>{
 const root=fs.mkdtempSync(path.join(os.tmpdir(),'hydro-forecast-'));try{
  const origin=Date.parse('2026-10-20T09:00:00+09:00');let result=await recordedForecast(origin,'waterLevel',root);assert.equal(result.forecastAvailable,false);assert.equal(result.canReconstruct,true);assert.deepEqual(result.model.points,[]);
  const dir=path.join(root,'output/forecasts/issued');fs.mkdirSync(dir,{recursive:true});
  const points=Array.from({length:72},(_,i)=>({time:new Date(origin+(i+1)*600000).toISOString(),actual:999,predicted:i+1}));
  const payload={origin:new Date(origin).toISOString(),issuedAt:new Date(origin+60000).toISOString(),models:{waterLevel:{points}}};
  fs.writeFileSync(path.join(dir,'20261020T0900.json'),JSON.stringify(payload));
  payload.issuedAt=new Date(origin+120000).toISOString();payload.models.waterLevel.points=points.map(p=>({...p,predicted:p.predicted+100}));fs.writeFileSync(path.join(dir,'20261020T0900-20261020T090200000000.json'),JSON.stringify(payload));
  result=await recordedForecast(origin,'waterLevel',root);assert.equal(result.forecastAvailable,true);assert.equal(result.reconstructed,false);assert.equal(result.model.points[0].predicted,101);assert.ok(result.model.points.every(p=>p.actual===null));assert.equal(result.model.name,'저수위 예측모델');
 }finally{fs.rmSync(root,{recursive:true,force:true});}
});
test('observation tiles cover boundaries and all seven requested intervals exist',()=>{
 const tile=5*86400000;assert.deepEqual(observationTileKeys(tile-1,tile+1),[0,tile]);assert.equal(INTERVALS['3h'],3*3600000);assert.equal(INTERVALS['12h'],12*3600000);assert.equal(Object.keys(INTERVALS).length,7);
});


const {releaseZoom}=require('./release-zoom.ts');
const {recordedForecastRange}=require('./forecast-store.ts');
const {expandForecast,historyTileKeys,HISTORY_TILE}=require('./history-window.ts');
test('release inset matches notebook local absolute-Q range without changing values',()=>{
 const origin=Date.parse('2026-10-20T09:00:00+09:00');
 const input=[{timestamp:origin-7*3600000,actual:1e6,postActual:null,predicted:null},{timestamp:origin,actual:1000,postActual:null,predicted:null},{timestamp:origin+600000,actual:null,postActual:1002,predicted:1001}];
 const before=JSON.stringify(input),zoom=releaseZoom(input,origin);assert.equal(zoom.rows.length,2);assert.deepEqual(zoom.domain,[999,1003]);assert.equal(JSON.stringify(input),before);
});
test('cached range keeps separate exact-origin 12h paths, never shifts an older forecast',async()=>{
 const root=fs.mkdtempSync(path.join(os.tmpdir(),'hydro-window-'));try{
 const t=Date.parse('2026-10-20T09:00:00+09:00'),dir=path.join(root,'output/forecasts/history');
 for(let i=0;i<2;i++){const origin=t+i*600000,prefix=new Date(origin+9*3600000).toISOString().replace(/[-:]/g,'').slice(0,13)+'+0900';fs.mkdirSync(path.join(dir,prefix),{recursive:true});fs.writeFileSync(path.join(dir,prefix,'release.json'),JSON.stringify({origin:new Date(origin).toISOString(),modelKey:'release',series:'spillway-gate-v2',provenance:'reconstructed',points:Array.from({length:72},(_,j)=>({time:new Date(origin+(j+1)*600000).toISOString(),predicted:i}))}));}
 const records=await recordedForecastRange(t,t+600000,'release',root);assert.equal(records.length,2);assert.equal(records[1].origin,t+600000);const response=expandForecast(records[1],'방류량 예측모델','m³');assert.equal(Date.parse(response.model.points[0].time),t+1200000);assert.equal(response.model.points[0].predicted,1);assert.ok(response.model.points.every(p=>p.actual===null));assert.equal(response.reconstructed,true);
 assert.equal((await recordedForecastRange(t+600000,t+600000,'waterLevel',root)).length,0);
 }finally{fs.rmSync(root,{recursive:true,force:true});}
});
test('five-day windows extend automatically over older month boundaries',()=>{
 const t=Date.parse('2026-10-01T00:00:00+09:00'),keys=historyTileKeys(t-HISTORY_TILE*2,t);assert.equal(keys.length,3);assert.equal(keys[1]-keys[0],HISTORY_TILE);assert.ok(keys[0]<=t-HISTORY_TILE*2);
});

const {lineSegments}=require('./chart-series.ts');
const {manualForecastWindow,HISTORY_START}=require('./history-window.ts');
test('manual preparation covers 720 exact origins ending at selection, with no future origins',()=>{
 const to=Date.parse('2026-10-20T10:00:00+09:00'),range=manualForecastWindow(to);assert.equal(range.to,to);assert.equal((range.to-range.from)/600000+1,720);assert.equal(manualForecastWindow(HISTORY_START+600000).from,HISTORY_START);
});
test('selected aggregation applies to forecast lines and keeps observation series separate',()=>{
 const origin=Date.parse('2026-10-20T10:00:00+09:00');
 const raw=Array.from({length:145},(_,i)=>({timestamp:origin+(i-72)*600000,actual:i<=72?100+i:null,postActual:i>72?200+i:null,predicted:i>72?300+i:null}));
 for(const [interval,maximum] of [['30m',25],['1h',13],['6h',3],['12h',2],['1d',1]]){
  const forecast=lineSegments(raw,'predicted',origin,origin+12*3600000,interval,'release');assert.equal(forecast.length,1);assert.ok(forecast[0].length<=maximum);assert.equal(forecast[0].at(-1).predicted,444);
  const actual=lineSegments(raw,'actual',origin,origin+12*3600000,interval,'release');assert.equal(actual.length,1);assert.ok(actual[0].every(p=>p.actual!=null));
 }
});
test('separate line data never bridges null observations or missing ten-minute slots',()=>{
 const origin=Date.parse('2026-10-20T10:00:00+09:00');
 const raw=[{timestamp:origin-1800000,actual:1,postActual:null,predicted:null},{timestamp:origin-1200000,actual:null,postActual:null,predicted:null},{timestamp:origin-600000,actual:3,postActual:null,predicted:null}];
 assert.equal(lineSegments(raw,'actual',origin,origin,'3h','waterLevel').length,2);
 assert.equal(lineSegments([raw[0],raw[2]],'actual',origin,origin,'3h','waterLevel').length,2);
});

test('release detail zoom honors the selected symmetric period and aggregated rows',()=>{
 const origin=Date.parse('2026-10-20T09:00:00+09:00');const raw=Array.from({length:289},(_,i)=>({timestamp:origin+(i-144)*600000,actual:i<=144?100+i:null,postActual:i>144?100+i:null,predicted:i>144&&i<=216?99+i:null}));
 const {aggregatePoints}=require('./chart-utils.ts');
 for(const h of [6,12,24])for(const interval of ['10m','30m','1h']){const rows=aggregatePoints(raw,interval,'release',origin),zoom=releaseZoom(rows,origin,h,h);assert.deepEqual(zoom.time,[origin-h*3600000,origin+h*3600000]);assert.ok(zoom.rows.every(p=>p.timestamp>=zoom.time[0]&&p.timestamp<=zoom.time[1]));assert.ok(zoom.rows.length<=rows.length);}
});

test('stored observation-analog rain retains explicit provenance without future observations',async()=>{
 const root=fs.mkdtempSync(path.join(os.tmpdir(),'hydro-rain-analog-'));try{
 const origin=Date.parse('2026-10-15T12:00:00+09:00'),dir=path.join(root,'output/forecasts/history/20261015T1200+0900');fs.mkdirSync(dir,{recursive:true});
 fs.writeFileSync(path.join(dir,'rainfall.json'),JSON.stringify({origin:new Date(origin).toISOString(),modelKey:'rainfall',provenance:'observation-analog',description:'관측 기반 참고 추정',points:Array.from({length:72},(_,i)=>({time:new Date(origin+(i+1)*600000).toISOString(),predicted:i/100,actual:999}))}));
 const result=await recordedForecast(origin,'rainfall',root);assert.equal(result.forecastSource,'observation-analog');assert.equal(result.reconstructed,true);assert.equal(result.model.description,'관측 기반 참고 추정');assert.ok(result.model.points.every(p=>p.actual===null));
 }finally{fs.rmSync(root,{recursive:true,force:true});}
});


test('spillway state ignores total discharge and rejects legacy release forecast caches',async()=>{
 const csv='관측일시,전체 방류량(m3),여수토(수문) 방류량(m3)\n2026-10-20 09:00,100,0\n2026-10-20 09:10,100,\n2026-10-20 09:20,100,2\n';
 assert.deepEqual(obs.observationRows(csv).map(row=>row[3]),[0,null,1]);
 assert.deepEqual(obs.observationRows(csv,true).map(row=>row[3]),[0,null,2]);
 const root=fs.mkdtempSync(path.join(os.tmpdir(),'hydro-legacy-release-'));
 try {
  const stamp=Date.parse('2026-10-20T09:00:00+09:00'),folder=path.join(root,'output/forecasts/history/20261020T0900+0900');
  fs.mkdirSync(folder,{recursive:true});
  fs.writeFileSync(path.join(folder,'release.json'),JSON.stringify({
   origin:new Date(stamp).toISOString(),modelKey:'release',
   points:Array.from({length:72},(_,i)=>({time:new Date(stamp+(i+1)*600000).toISOString(),predicted:100}))
  }));
  assert.equal((await recordedForecast(stamp,'release',root)).forecastAvailable,false);
 } finally { fs.rmSync(root,{recursive:true,force:true}); }
});

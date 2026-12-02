const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path'),ts=require('typescript');
require.extensions['.ts']=(module,file)=>module._compile(ts.transpileModule(fs.readFileSync(file,'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020,esModuleInterop:true}}).outputText,file);
const {runtimeConfig}=require('./runtime-config.ts');
const {readObservations}=require('./observation-store.ts');
const {recordedForecast}=require('./forecast-store.ts');
test('relocated config supplies paths for observations and issued forecasts',async()=>{
 const root=fs.mkdtempSync(path.join(os.tmpdir(),'reservoir-config-'));
 try {
  const write=value=>fs.writeFileSync(path.join(root,'config.json'),JSON.stringify(value));
  write({schemaVersion:1,paths:{output:'custom-output',training:'observations',python:'runtime/python.exe',snapshot:'published/latest.json'}});
  const config=runtimeConfig(root);
  assert.equal(config.python,path.join(root,'runtime/python.exe'));
  assert.equal(config.snapshot,path.join(root,'published/latest.json'));
  fs.mkdirSync(config.training,{recursive:true});
  fs.writeFileSync(path.join(config.training,'2026_10.csv'),'관측일시,저수위(EL.m),여수토(수문) 방류량(m3)\n2026-10-20 09:00,248,100\n');
  const stamp=Date.parse('2026-10-20T09:00:00+09:00');
  assert.equal((await readObservations(stamp,stamp,root))[0][3],1);
  const issued=path.join(config.forecasts,'issued');fs.mkdirSync(issued,{recursive:true});
  const points=Array.from({length:72},(_,i)=>({time:new Date(stamp+(i+1)*600000).toISOString(),predicted:i}));
  fs.writeFileSync(path.join(issued,'20261020T0900.json'),JSON.stringify({origin:new Date(stamp).toISOString(),models:{waterLevel:{points}}}));
  assert.equal((await recordedForecast(stamp,'waterLevel',root)).model.points.length,72);
  write({schemaVersion:99});assert.throws(()=>runtimeConfig(root),/schemaVersion/);
  write({schemaVersion:1,paths:{python:''}});assert.throws(()=>runtimeConfig(root),/Python/);
  fs.writeFileSync(path.join(root,'config.json'),'{broken');assert.throws(()=>runtimeConfig(root),/Cannot read/);
 } finally {fs.rmSync(root,{recursive:true,force:true});}
});

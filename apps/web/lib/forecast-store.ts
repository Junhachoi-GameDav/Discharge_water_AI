import {runtimeConfig} from './runtime-config';
import {readFile,readdir,stat} from 'node:fs/promises';
import path from 'node:path';
import {MODEL_NAMES,type Model} from './data';
import type {ModelKey} from './chart-utils';
const units={waterLevel:'EL.m',rainfall:'mm/10분',release:'ON/OFF'};
const files=new Map<string,{version:string;value:any}>();
async function json(file:string){
 const info=await stat(file),version=`${info.mtimeMs}:${info.size}`,cached=files.get(file);
 if(cached?.version===version)return cached.value;
 const value=JSON.parse(await readFile(file,'utf8'));files.delete(file);files.set(file,{version,value});while(files.size>2048)files.delete(files.keys().next().value!);return value;
}
function exact(points:any[],origin:number){
 const result=points.filter(p=>p.predicted!=null).map(p=>({time:p.time,actual:null,predicted:p.predicted}));
 return result.length===72&&result.every((p,i)=>Date.parse(p.time)===origin+(i+1)*600000&&typeof p.predicted==='number'&&Number.isFinite(p.predicted))?result:null;
}
export async function recordedForecast(origin:number,key:ModelKey,root:string,archiveNames?:string[]){
 const prefix=new Date(origin+9*3600000).toISOString().replace(/[-:]/g,'').slice(0,13);
 const directory=path.join(runtimeConfig(root).forecasts,'issued');let names:string[]=[];
 try{names=archiveNames??await readdir(directory);}catch{/* No archive yet. */}
 const availableForecastOrigins=[...new Set(names.filter(n=>/^\d{8}T\d{4}(?:-\d{8}T\d{12})?\.json$/.test(n)).map(n=>n.slice(0,13)))].sort().slice(-512).map(n=>`${n.slice(0,4)}-${n.slice(4,6)}-${n.slice(6,8)}T${n.slice(9,11)}:${n.slice(11,13)}:00+09:00`);
 const candidates=[];
 for(const name of names.filter(n=>n===prefix+'.json'||new RegExp('^'+prefix+'-\\d{8}T\\d{12}\\.json$').test(n))){
  try{const value=await json(path.join(directory,name));if(Date.parse(value.origin)===origin)candidates.push({file:path.join(directory,name),value});}catch{/* Ignore an incomplete archive entry. */}
 }
 candidates.sort((a,b)=>Date.parse(b.value.issuedAt??b.value.generatedAt)-Date.parse(a.value.issuedAt??a.value.generatedAt));
 let chosen:{points:NonNullable<ReturnType<typeof exact>>;source:string;provenance:string;description:string;issuedAt?:string}|null=null;
 for(const candidate of candidates){const model=candidate.value.models?.[key];const points=(key!=='release'||model?.series==='spillway-gate-v2')&&Array.isArray(model?.points)?exact(model.points,origin):null;if(points){chosen={points,source:path.relative(root,candidate.file),provenance:'issued-archive',description:'당시 발행하여 보관한 예측',issuedAt:candidate.value.issuedAt??candidate.value.generatedAt};break;}}
 if(!chosen){try{
  const file=path.join(runtimeConfig(root).forecasts,'history',prefix+'+0900',key+'.json'),value=await json(file);
  const points=Date.parse(value.origin)===origin&&value.modelKey===key&&(key!=='release'||value.series==='spillway-gate-v2')&&Array.isArray(value.points)?exact(value.points,origin):null;
  if(points)chosen={points,source:value.source??path.relative(root,file),provenance:value.provenance??'reconstructed',description:value.description??'이전에 계산해 보관한 모델 재현'};
 }catch{/* A missing forecast must never start inference on the fast path. */}}
 const model:Model={name:MODEL_NAMES[key],unit:units[key],origin:new Date(origin).toISOString(),points:chosen?.points??[],status:chosen?'historical-replay':'forecast-unavailable',source:chosen?.source??'',provenance:chosen?.provenance??'unavailable',description:chosen?.description??'이 시점의 보관 예측이 없습니다. 관측은 바로 탐색할 수 있으며, 필요한 원점만 모델로 복원할 수 있습니다.'};
 return {mode:'history',origin:new Date(origin).toISOString(),model,forecastAvailable:!!chosen,reconstructed:chosen?chosen.provenance!=='issued-archive':false,forecastSource:chosen?.provenance??'unavailable',issuedAt:chosen?.issuedAt,availableForecastOrigins,canReconstruct:!chosen,fast:true};
}

export async function recordedForecastRange(from:number,to:number,key:ModelKey,root:string){
 const directory=runtimeConfig(root).forecasts;
 let issued:string[]=[],cached:string[]=[];
 try{issued=await readdir(path.join(directory,'issued'));}catch{}
 try{cached=await readdir(path.join(directory,'history'));}catch{}
 const stamps=new Set<number>();
 for(const name of [...issued,...cached]){const m=/^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})/.exec(name);if(!m)continue;const t=Date.parse(`${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:00+09:00`);if(t>=from&&t<=to)stamps.add(t);}
 const records=[];
 for(const stamp of [...stamps].sort((a,b)=>a-b)){const result=await recordedForecast(stamp,key,root,issued);if(result.forecastAvailable)records.push({origin:stamp,values:result.model.points.map(p=>p.predicted!),provenance:result.forecastSource,issuedAt:result.issuedAt});}
 return records;
}

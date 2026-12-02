import {runtimeConfig} from '@/lib/runtime-config';
import path from 'node:path';
import {readFile,mkdir,writeFile,rename} from 'node:fs/promises';
import {spawn,type ChildProcess} from 'node:child_process';
import {recordedForecastRange} from '@/lib/forecast-store';
import {HISTORY_TILE,HISTORY_START} from '@/lib/history-window';
import type {ModelKey} from '@/lib/chart-utils';
export const runtime='nodejs';export const dynamic='force-dynamic';
const root=path.resolve(process.cwd(),'../..'),directory=path.join(runtimeConfig(root).forecasts,'window-jobs');
const state=globalThis as typeof globalThis & {historyWorker?:ChildProcess};
async function read(file:string){try{return JSON.parse(await readFile(file,'utf8'));}catch{return null;}}
function parameters(request:Request){const q=new URL(request.url).searchParams,from=Number(q.get('from')),model=q.get('model') as ModelKey,priority=Number(q.get('priority')),manual=q.get('window')==='1';const span=manual?719*600000:HISTORY_TILE-600000;const requestedTo=q.has('to')?Number(q.get('to')):from+span;if(manual&&(!Number.isFinite(requestedTo)||requestedTo%600000!==0||requestedTo<from||requestedTo>from+span))return null;const to=Math.min(manual?requestedTo:from+span,Math.floor(Date.now()/600000)*600000);if(!q.has('from')||!Number.isFinite(from)||from%600000!==0||(!manual&&from%HISTORY_TILE!==0)||from+span<=HISTORY_START||from>Date.now()||!['waterLevel','rainfall','release'].includes(model))return null;return {from,to,model,priority:Number.isFinite(priority)?Math.max(from,Math.min(to,priority)):from,id:`${manual?'manual-':''}${from}-${model}${model==='release'?'-spillway-v2':''}`,manual};}
export async function GET(request:Request){const p=parameters(request);if(!p)return Response.json({error:'유효한 5일 구간이 필요합니다.'},{status:400});
 const job=await read(path.join(directory,p.id+'.json'));const records=await recordedForecastRange(Math.max(HISTORY_START,p.from),p.to,p.model,root);
 return Response.json({from:p.from,to:p.to,id:p.id,records,status:job&&(job.to<p.to||(p.model==='rainfall'&&job.rainfallFallbackVersion!==1))?'queued':job?.status??'unprepared',completed:job?.completed??0,total:Math.floor((p.to-Math.max(HISTORY_START,p.from))/600000)+1,missing:job?.missing??0,updatedAt:job?.updatedAt,observationRevision:job?.observationRevision,message:job?.message},{headers:{'Cache-Control':'no-store'}});
}
export async function POST(request:Request){const source=request.headers.get('origin');if(source&&new URL(source).host!==(request.headers.get('host')??new URL(request.url).host))return Response.json({error:'Origin mismatch'},{status:403});const p=parameters(request);if(!p)return Response.json({error:'유효한 5일 구간이 필요합니다.'},{status:400});
 await mkdir(directory,{recursive:true});const file=path.join(directory,p.id+'.json');const previous=await read(file);
 const force=new URL(request.url).searchParams.get('force')==='1',rainUpgrade=p.model==='rainfall'&&previous?.rainfallFallbackVersion!==1;const restart=rainUpgrade||!previous||previous.to<p.to||(force&&p.manual&&['complete','failed'].includes(previous.status))||(previous.status==='complete'&&Date.now()-Date.parse(previous.updatedAt)>3600000)||(previous.status==='failed'&&Date.now()-Date.parse(previous.updatedAt)>10000);
 if(restart){const temporary=file+'.'+crypto.randomUUID()+'.tmp';await writeFile(temporary,JSON.stringify({...previous,...p,status:'queued',completed:previous?.completed??0,total:previous?.total??0,missing:force&&p.manual?0:(previous?.missing??0),...((force&&p.manual)||rainUpgrade?{unavailable:[],missing:0}:{}),...(p.model==='rainfall'?{rainfallFallbackVersion:1}:{}),updatedAt:new Date().toISOString()}));await rename(temporary,file);}
 // Separate priority file cannot overwrite a worker's progress update.
 await writeFile(path.join(directory,p.id+'.priority'),JSON.stringify({origin:p.priority,foreground:new URL(request.url).searchParams.get('foreground')==='1',updatedAt:Date.now()/1000}));
 if(!state.historyWorker||state.historyWorker.exitCode!==null){const python=runtimeConfig(root).python;if(!path.isAbsolute(python))return Response.json({error:'Invalid interpreter'},{status:503});const child=spawn(/*turbopackIgnore: true*/ python,[path.join(root,'scripts/prepare_history_window.py')],{cwd:root,windowsHide:true,stdio:'ignore',env:{...process.env,HYDRO_CONFIG_FILE:runtimeConfig(root).configFile,TF_CPP_MIN_LOG_LEVEL:'2',PYTHONIOENCODING:'utf-8'}});state.historyWorker=child;child.on('error',()=>{state.historyWorker=undefined;});child.on('exit',()=>{if(state.historyWorker===child)state.historyWorker=undefined;});child.unref();}
 return Response.json({id:p.id,from:p.from,to:p.to,status:restart?'queued':previous.status},{status:202});
}

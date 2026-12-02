"use client";
import {useEffect,useReducer,useState} from 'react';
import type {DashboardData} from './data';
import {MODEL_NAMES} from './data';
import type {ModelKey} from './chart-utils';
import {HISTORY_TILE,HISTORY_START,historyTileKeys,expandForecast,manualForecastWindow,type CompactForecast,type ForecastResponse} from './history-window';
const tiles=new Map<string,{records:Map<number,CompactForecast>;status:string;completed:number;total:number;missing:number;at:number;observationRevision?:string;message?:string}>();
const pending=new Map<string,Promise<void>>(),listeners=new Set<()=>void>();
function notify(){for(const listener of listeners)listener();}
export function cacheForecast(origin:number,model:ModelKey,value:ForecastResponse){
 const key=`${Math.floor(origin/HISTORY_TILE)*HISTORY_TILE}:${model}`,tile=tiles.get(key)??{records:new Map(),status:'unprepared',completed:0,total:0,missing:0,at:0};
 if(value.forecastAvailable)tile.records.set(origin,{origin,values:value.model.points.filter(p=>p.predicted!=null).map(p=>p.predicted!),provenance:value.forecastSource??(value.reconstructed?'reconstructed':'issued-archive'),issuedAt:value.issuedAt});
 tiles.set(key,tile);notify();
}
async function load(from:number,model:ModelKey,priority:number,prepare:boolean,foreground:boolean){
 const key=`${from}:${model}`;if(pending.has(key))return pending.get(key);
 const task=(async()=>{
  const query=new URLSearchParams({from:String(from),model,priority:String(Math.floor(priority/600000)*600000),foreground:foreground?'1':'0'});
  const res=await fetch('/api/history-window?'+query);if(!res.ok)throw new Error('과거 예측 구간 조회 실패');const body=await res.json();
  const records=new Map<number,CompactForecast>(tiles.get(key)?.records??[]);for(const record of body.records)records.set(record.origin,record);
  tiles.delete(key);tiles.set(key,{...body,records,at:Date.now()});while(tiles.size>32)tiles.delete(tiles.keys().next().value!);notify();
  if(prepare&&body.status!=='complete'){const response=await fetch('/api/history-window?'+query,{method:'POST'});if(!response.ok)throw new Error('과거 예측 준비 요청 실패');}
 })();pending.set(key,task);try{await task;}finally{pending.delete(key);}
}
export function useForecastWindow(origin:number,hours:number,model:ModelKey,data:DashboardData,dragging:boolean){
 const [,render]=useReducer(n=>n+1,0);const [error,setError]=useState('');
 useEffect(()=>{listeners.add(render);return()=>{listeners.delete(render);};},[]);
 useEffect(()=>{for(const key of ['waterLevel','rainfall','release'] as const){const source=data.models[key],stamp=Date.parse(source.forecastOrigin??source.origin??data.snapshotOrigin??'');const points=source.points.filter(p=>p.predicted!=null);if(Number.isFinite(stamp)&&points.length===72)cacheForecast(stamp,key,{origin:new Date(stamp).toISOString(),model:source,forecastAvailable:true,forecastSource:source.provenance??'issued-archive'});}},[data]);
 const current=Math.floor(origin/HISTORY_TILE)*HISTORY_TILE;
 const keys=historyTileKeys(Math.max(HISTORY_START,origin-hours*3600000-HISTORY_TILE),Math.min(Date.now(),origin+HISTORY_TILE));
 const keyString=keys.join(','),focus=dragging?current:Math.floor(origin/600000)*600000;
 useEffect(()=>{
  let cancelled=false,timer:ReturnType<typeof setTimeout>;
  const refresh=async()=>{
   const ordered=[...keys].sort((a,b)=>Math.abs(a-current)-Math.abs(b-current));
   for(const from of ordered){if(cancelled)return;const saved=tiles.get(`${from}:${model}`),fresh=saved&&Date.now()-saved.at<(saved.status==='complete'?300000:2000);
    try{if(!fresh)await load(from,model,origin,!dragging&&(from===current||from===current-HISTORY_TILE),from===current);if(!cancelled)setError('');}catch{if(!cancelled)setError('과거 구간 갱신에 실패했습니다. 자동 재시도 중입니다.');}
   }
   if(!cancelled)timer=setTimeout(refresh,2500);
  };
  timer=setTimeout(refresh,dragging?150:350);return()=>{cancelled=true;clearTimeout(timer);};
 },[keyString,current,focus,model,dragging,data.observedThrough]);
 const stamp=Math.floor(origin/600000)*600000,tile=tiles.get(`${current}:${model}`),record=tile?.records.get(stamp);
 return {error,forecast:record?expandForecast(record,MODEL_NAMES[model],data.models[model].unit):null,records:keys.reduce((n,key)=>n+(tiles.get(`${key}:${model}`)?.records.size??0),0),status:tile?.status??'loading',completed:tile?.completed??0,total:tile?.total??0,missing:tile?.missing??0,message:tile?.message,observationRevision:keys.map(k=>tiles.get(`${k}:${model}`)?.observationRevision??'').sort().at(-1)??''};
}

type ManualJob={id:string;from:number;to:number;model:ModelKey;status:string;completed:number;missing:number;total:number;message?:string;observationRevision?:string};
export function useManualForecastPreparation(){
 const [job,setJob]=useState<ManualJob|null>(null),[error,setError]=useState(''),[submitting,setSubmitting]=useState(false);
 const start=async(origin:number,model:ModelKey)=>{setSubmitting(true);setError('');try{
  const window=manualForecastWindow(origin),query=new URLSearchParams({from:String(window.from),to:String(window.to),model,window:'1',foreground:'1',priority:String(window.to),force:'1'});
  const res=await fetch('/api/history-window?'+query,{method:'POST'}),body=await res.json();if(!res.ok)throw new Error(body.error??'5일 예측 복원을 요청하지 못했습니다.');
  setJob({...body,model,completed:0,missing:0,total:(body.to-body.from)/600000+1});
 }catch(e){setError(e instanceof Error?e.message:'5일 예측 복원 요청 실패');}finally{setSubmitting(false);}};
 useEffect(()=>{if(!job)return;let cancelled=false,timer:ReturnType<typeof setTimeout>;
  const poll=async()=>{try{
   const query=new URLSearchParams({from:String(job.from),to:String(job.to),model:job.model,window:'1',foreground:'1',priority:String(job.to)});
   const res=await fetch('/api/history-window?'+query),body=await res.json();if(!res.ok)throw new Error(body.error??'5일 예측 복원 상태 조회 실패');
   if(cancelled)return;
   // Populate the same tile cache used by dragging; one notification per batch.
   for(const record of body.records as CompactForecast[]){const key=`${Math.floor(record.origin/HISTORY_TILE)*HISTORY_TILE}:${job.model}`,tile=tiles.get(key)??{records:new Map(),status:'unprepared',completed:0,total:0,missing:0,at:0};tile.records.set(record.origin,record);tiles.set(key,tile);}
   notify();setJob({...body,model:job.model});setError('');
   if(body.status!=='complete'){const queued=await fetch('/api/history-window?'+query,{method:'POST'});if(!queued.ok)throw new Error('5일 복원 작업 재개 요청 실패');timer=setTimeout(poll,2500);}
  }catch(e){if(!cancelled){setError(e instanceof Error?e.message:'구간 복원 상태 조회 실패');timer=setTimeout(poll,5000);}}};
  poll();return()=>{cancelled=true;clearTimeout(timer);};
 },[job?.id,job?.to]);
 return {job,error,submitting,start,busy:submitting||!!job&&!['complete','failed'].includes(job.status)};
}

'use client';
import {useEffect,useMemo,useState} from 'react';
import type {DashboardData} from './data';
import {HISTORY_TILE} from './history-window';
export type ObservationRow=[number,number|null,number|null,number|null];
const TILE=HISTORY_TILE;
const tiles=new Map<number,{rows:ObservationRow[];loadedAt:number}>();
const pending=new Map<number,Promise<void>>();
let active=0;const queue:Array<()=>void>=[];
async function slot(){if(active>=3)await new Promise<void>(resolve=>queue.push(resolve));active++;return()=>{active--;queue.shift()?.();};}
export function observationTileKeys(from:number,to:number){const result:number[]=[];for(let t=Math.floor(from/TILE)*TILE;t<=to;t+=TILE)result.push(t);return result;}
async function loadTile(key:number,refresh=false){
 const existing=tiles.get(key);const ttl=key+TILE>Date.now()-86400000?60000:30*60000;
 if(existing&&!refresh&&Date.now()-existing.loadedAt<ttl)return;
 let task=pending.get(key);if(!task){task=(async()=>{const release=await slot();try{
  const query=new URLSearchParams({from:new Date(Math.max(key,Date.UTC(2018,11,30))).toISOString(),to:new Date(key+TILE-1).toISOString()});
  const res=await fetch('/api/observations?'+query);if(!res.ok)throw new Error('관측 이력을 불러오지 못했습니다.');
  const data=await res.json();if(!Array.isArray(data.rows))throw new Error('관측 응답 형식이 올바르지 않습니다.');
  tiles.delete(key);tiles.set(key,{rows:data.rows,loadedAt:Date.now()});while(tiles.size>64)tiles.delete(tiles.keys().next().value!);
 }finally{release();}})();pending.set(key,task);}
 try{await task;}finally{pending.delete(key);}
}
export function seedObservations(data:DashboardData):ObservationRow[]{
 const map=new Map<number,ObservationRow>();
 for(const [index,key] of (['waterLevel','rainfall','release'] as const).entries())for(const p of data.models[key].points){const time=Date.parse(p.time);if(time>Date.now())continue;const row=map.get(time)??[time,null,null,null];row[index+1]=p.actual;map.set(time,row);}
 return [...map.values()].sort((a,b)=>a[0]-b[0]);
}
export function useObservationWindow(origin:number,hours:number,data:DashboardData,revision=''){
 const padding=Math.max(120,hours*.5)*3600000;
 const from=Math.max(Date.UTC(2018,11,31,15),origin-hours*3600000-padding),to=Math.min(Date.now(),origin+Math.max(12,hours)*3600000+padding);
 const keys=observationTileKeys(from,to),keyString=keys.join(',');
 const [version,setVersion]=useState(0),[loading,setLoading]=useState(false),[error,setError]=useState('');
 useEffect(()=>{
  let cancelled=false;setLoading(keys.some(k=>!tiles.has(k)));setError('');
  Promise.all(keys.map(async key=>{await loadTile(key,!!revision||key===Math.floor(Date.parse(data.observedThrough??"invalid")/TILE)*TILE);if(!cancelled)setVersion(v=>v+1);})).catch(()=>{if(!cancelled)setError('관측 구간 갱신에 실패했습니다. 이미 불러온 이력은 계속 탐색할 수 있습니다.');}).finally(()=>{if(!cancelled)setLoading(false);});
  return()=>{cancelled=true;};
 },[keyString,data.observedThrough,revision]);
 const rows=useMemo(()=>{
  const map=new Map<number,ObservationRow>();for(const row of seedObservations(data))map.set(row[0],row);
  for(const key of keys)for(const row of tiles.get(key)?.rows??[])map.set(row[0],row);
  return [...map.values()].sort((a,b)=>a[0]-b[0]);
 },[keyString,version,data.observedThrough]);
 return {rows,loading,error,cachedTiles:keys.filter(k=>tiles.has(k)).length};
}

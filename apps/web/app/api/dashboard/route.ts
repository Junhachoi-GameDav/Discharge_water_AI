import {normalizeSpillway} from '@/lib/spillway-snapshot';
import {runtimeConfig} from '@/lib/runtime-config';
import {readFile} from 'node:fs/promises';
import path from 'node:path';
import {MODEL_NAMES,type DashboardData} from '@/lib/data';
export const runtime='nodejs';
export const dynamic='force-dynamic';
export async function GET(){
  const now=new Date();const clock=now.getTime();
  try{
    const data:DashboardData=await normalizeSpillway(JSON.parse(await readFile(runtimeConfig().snapshot,'utf8')));
    let workerStatus:Record<string,unknown>|null=null;
    try{
      const raw=JSON.parse(await readFile(path.join(runtimeConfig().realtime,'status.json'),'utf8'));
      workerStatus=Object.fromEntries(['status','attemptedAt','nextAttemptAt','intervalMinutes','source','live','optionalSources','lastActualAt','freshnessMinutes','publishedAt','actualFresh','collections','processExitCode','inferenceExitCode'].filter(key=>key in raw).map(key=>[key,raw[key]]));
    }catch{/* Worker has not started; snapshot freshness remains independently visible. */}
    const actualTimes=Object.values(data.models).flatMap(m=>m.points.filter(p=>p.actual!==null&&Date.parse(p.time)<=clock).map(p=>Date.parse(p.time)));
    const observed=actualTimes.length?Math.max(...actualTimes):null;
    const age=observed===null?null:Math.max(0,(clock-observed)/60000);
    const stale=age===null||age>30;
    const configuredAge=Number(process.env.LIVE_FORECAST_MAX_AGE_MINUTES??30);
    const maxForecastAge=Number.isFinite(configuredAge)?Math.max(0,Math.min(120,configuredAge)):30;
    const models=Object.fromEntries(Object.entries(data.models).map(([key,m])=>{
      const forecastOrigin=m.origin??data.origin??'';
      const issued=Date.parse(forecastOrigin);
      const forecastAgeMinutes=Number.isFinite(issued)?(clock-issued)/60000:null;
      const freshForecast=forecastAgeMinutes!==null&&forecastAgeMinutes>=0&&forecastAgeMinutes<=maxForecastAge;
      const points=m.points.map(p=>{const time=Date.parse(p.time);return {...p,actual:time<=clock?p.actual:null,predicted:freshForecast&&time>clock&&time<=issued+12*3600000?p.predicted:null,horizonHours:(time-clock)/3600000};});
      return [key,{...m,name:MODEL_NAMES[key as keyof typeof MODEL_NAMES],points,forecastOrigin,forecastAgeMinutes,forecastMaxAgeMinutes:maxForecastAge,status:stale?'stale-observations':freshForecast?m.status:'forecast-unavailable',description:stale?'최신 수집 연결 대기 · 과거 관측을 현재 자료로 표시하지 않습니다.':m.description,forecastAvailable:freshForecast&&points.some(p=>p.predicted!==null)}];
    }));
    return Response.json({...data,mode:'live-clock',now:now.toISOString(),origin:now.toISOString(),snapshotOrigin:data.origin,observedThrough:observed===null?null:new Date(observed).toISOString(),stale,staleAgeMinutes:age,sourceStatus:stale?'수집 지연 / 최신 자료 미수집':'관측 연결',workerStatus,models,availableForecastOrigins:[data.origin].filter(Boolean)},{headers:{'Cache-Control':'no-store'}});
  }catch{return Response.json({mode:'live-clock',now:now.toISOString(),origin:now.toISOString(),stale:true,observedThrough:null,sourceStatus:'snapshot-unavailable',error:'관측 snapshot을 불러올 수 없습니다.'},{status:503,headers:{'Cache-Control':'no-store'}});}
}

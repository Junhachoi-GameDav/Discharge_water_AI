import {runtimeConfig} from '@/lib/runtime-config';
import {recordedForecast} from '@/lib/forecast-store';
import {MODEL_NAMES} from '@/lib/data';
import type {ModelKey} from '@/lib/chart-utils';
import {execFile} from 'node:child_process';
import {readFile,mkdir} from 'node:fs/promises';
import path from 'node:path';
import {promisify} from 'node:util';
const run=promisify(execFile);
export const runtime='nodejs';
export const dynamic='force-dynamic';
export const maxDuration=120;
const running=new Map<string,Promise<string>>();
let active=0;
export async function GET(request:Request){
  const params=new URL(request.url).searchParams;
  const input=params.get('origin')??'';const model=params.get('model')??'waterLevel';const interval=params.get('interval')??'10m';const hours=Number(params.get('hours')??24);
  if(!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,3})?)?(Z|[+-]\d{2}:\d{2})$/.test(input)||!['waterLevel','rainfall','release'].includes(model)||!['10m','30m','1h','3h','6h','12h','1d'].includes(interval)||!Number.isInteger(hours)||hours<1||hours>720){return Response.json({error:'유효한 원점·모델·범위(1~720시간)를 선택해 주세요.'},{status:400});}
  const date=new Date(input);const stamp=date.getTime();
  if(!Number.isFinite(stamp)||stamp%600000!==0||stamp<Date.UTC(2018,11,31)||stamp>Date.now()){return Response.json({error:'10분 단위의 수집 범위 내 과거 시각을 선택해 주세요.'},{status:400});}
  const origin=date.toISOString();const key=`${stamp}-${model}-${hours}`;
  const root=path.resolve(process.cwd(),'../..');const directory=path.join(runtimeConfig(root).forecasts,'history/responses');const output=path.join(directory,`${key}.json`);
  try{
    if(params.get('reconstruct')==='0')return Response.json(await recordedForecast(stamp,model as ModelKey,root),{headers:{'Cache-Control':'private, max-age=15'}});
    let task=running.get(key);
    if(!task){
      if(active>=2)return Response.json({error:'다른 과거 원점 계산 중입니다. 잠시 후 다시 시도해 주세요.'},{status:429,headers:{'Retry-After':'5'}});
      task=(async()=>{
        active++;try{
          await mkdir(directory,{recursive:true});
          const python=runtimeConfig(root).python;
          if(!path.isAbsolute(python))throw new Error('Interpreter must be absolute');
          await run(python,[path.join(root,'scripts/history_snapshot.py'),'--origin',origin,'--model',model,'--hours',String(hours),'--output',output],{cwd:root,timeout:95000,maxBuffer:512*1024,windowsHide:true,env:{...process.env,HYDRO_CONFIG_FILE:runtimeConfig(root).configFile,PYTHONIOENCODING:'utf-8',TF_CPP_MIN_LOG_LEVEL:'2'}});
          return await readFile(output,'utf8');
        }finally{active--;running.delete(key);}
      })();running.set(key,task);
    }
    const body=JSON.parse(await task);
    if(body.model)body.model.name=MODEL_NAMES[model as ModelKey];
    // All intervals preserve exact points; UI owns aggregation and no forecast interpolation occurs.
    return Response.json({...body,interval:'10m'},{headers:{'Cache-Control':'no-store'}});
  }catch{return Response.json({error:'해당 시각의 관측 또는 예측을 불러오지 못했습니다. 수집 범위와 모델 환경을 확인해 주세요.',forecastAvailable:false},{status:422,headers:{'Cache-Control':'no-store'}});}
}

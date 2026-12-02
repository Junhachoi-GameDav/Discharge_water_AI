import {runtimeConfig} from '@/lib/runtime-config';
import path from 'node:path';
import {readObservations} from '@/lib/observation-store';
export const runtime='nodejs';
export const dynamic='force-dynamic';
export async function GET(request:Request){
 const query=new URL(request.url).searchParams;const from=Date.parse(query.get('from')??''),requestedTo=Date.parse(query.get('to')??'');
 if(!Number.isFinite(from)||!Number.isFinite(requestedTo)||requestedTo<from||requestedTo-from>45*86400000||from<Date.UTC(2018,11,30))return Response.json({error:'유효한 45일 이내 관측 구간을 선택해 주세요.'},{status:400});
 const now=Date.now(),to=Math.min(requestedTo,now);
 try{
  const rows=to<from?[]:await readObservations(from,to,path.resolve(process.cwd(),'../..'));
  return Response.json({from,to:requestedTo,observedAt:now,columns:['timestamp','waterLevel','rainfall','release'],rows},{headers:{'Cache-Control':'private, max-age=30','Server-Timing':'source;desc="monthly observation cache"'}});
 }catch{return Response.json({error:'관측 이력을 불러올 수 없습니다.'},{status:503});}
}

import type { Point } from './data';
export type ModelKey = 'waterLevel'|'rainfall'|'release';
export type IntervalKey = '10m'|'30m'|'1h'|'3h'|'6h'|'12h'|'1d';
export type ChartPoint = {timestamp:number;actual:number|null;postActual:number|null;predicted:number|null};
export const INTERVALS:Record<IntervalKey,number>={'10m':600000,'30m':1800000,'1h':3600000,'3h':10800000,'6h':21600000,'12h':43200000,'1d':86400000};
export const snapOrigin=(value:number)=>Math.floor(value/600000)*600000;
export const timeDomain=(origin:number,pastHours:number,futureHours?:number):[number,number]=>[origin-pastHours*3600000,origin+(futureHours===undefined?pastHours*.5:futureHours)*3600000];
// Keep drag position continuous; snapping is for explicit origin selection only.
export const panOrigin=(origin:number,deltaX:number,width:number,pastHours:number)=>origin-deltaX/Math.max(width,1)*pastHours*1.5*3600000;
export function aggregatePoints(points:ChartPoint[],interval:IntervalKey,model:ModelKey,origin?:number):ChartPoint[]{
 const step=INTERVALS[interval],offset=9*3600000;
 const bins=new Map<number,ChartPoint>();
 for(const p of [...points].sort((a,b)=>a.timestamp-b.timestamp)){
  const bucket=Math.floor((p.timestamp+offset)/step)*step-offset;
  if(p.actual==null&&p.postActual==null&&p.predicted==null){if(!bins.has(bucket))bins.set(bucket,{timestamp:bucket,actual:null,postActual:null,predicted:null});}
  for(const field of ['actual','postActual','predicted'] as const){
   const value=p[field];if(value==null||!Number.isFinite(value))continue;
   const key=field!=='actual'&&origin!=null?Math.max(bucket,origin+1):bucket;
   const bin=bins.get(key)??{timestamp:key,actual:null,postActual:null,predicted:null};
   bin[field]=model==='rainfall'?(bin[field]??0)+value:value;
   bins.set(key,bin);
  }
 }
 return [...bins.values()].sort((a,b)=>a.timestamp-b.timestamp);
}
export function displayPoints(points:Point[],origin:number,now:number,history:boolean,forecastAvailable=true):ChartPoint[]{
 return points.map(p=>{const timestamp=Date.parse(p.time);const actual=p.actual!=null&&timestamp<=now?p.actual:null;return {timestamp,actual:timestamp<=origin?actual:null,postActual:history&&timestamp>origin?actual:null,predicted:forecastAvailable&&timestamp>origin&&timestamp<=origin+12*3600000?p.predicted:null};});
}

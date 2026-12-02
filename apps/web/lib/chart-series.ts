import {aggregatePoints,type ChartPoint,type IntervalKey,type ModelKey} from './chart-utils';
export type SeriesField='actual'|'postActual'|'predicted';
// Split BEFORE aggregation: unrelated series nulls never cut a line, true missing
// observations and absent ten-minute timestamps always do. Every field uses the selected interval.
export function lineSegments(raw:ChartPoint[],field:SeriesField,origin:number,now:number,interval:IntervalKey,model:ModelKey):ChartPoint[][]{
 const inRange=raw.filter(p=>field==='actual'?p.timestamp<=origin:field==='postActual'?p.timestamp>origin&&p.timestamp<=now:p.timestamp>origin&&p.timestamp<=origin+12*3600000).sort((a,b)=>a.timestamp-b.timestamp);
 const segments:ChartPoint[][]=[];let current:ChartPoint[]=[];let previous:number|undefined;
 const flush=()=>{if(current.length)segments.push(current);current=[];};
 for(const point of inRange){if(previous!=null&&point.timestamp-previous>600000)flush();if(point[field]==null){flush();}else current.push(point);previous=point.timestamp;}
 flush();
 return segments.map(segment=>aggregatePoints(segment,interval,model,origin).filter(point=>point[field]!=null));
}

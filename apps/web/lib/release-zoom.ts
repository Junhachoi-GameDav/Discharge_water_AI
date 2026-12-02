import type {ChartPoint} from './chart-utils';
// Local vertical zoom; use the selected window and already-aggregated values. Defaults preserve notebook callers.
export function releaseZoom(points:ChartPoint[],origin:number,pastHours=6,futureHours=12){
 const rows=points.filter(p=>p.timestamp>=origin-pastHours*3600000&&p.timestamp<=origin+futureHours*3600000);
 const values=rows.flatMap(p=>[p.actual,p.postActual,p.predicted]).filter((v):v is number=>v!=null&&Number.isFinite(v));
 const lo=values.length?Math.min(...values):0,hi=values.length?Math.max(...values):1,pad=Math.max((hi-lo)*.13,1);
 return {rows,domain:[Math.max(0,lo-pad),hi+pad] as [number,number],time:[origin-pastHours*3600000,origin+futureHours*3600000] as [number,number]};
}

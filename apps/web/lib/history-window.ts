import type {Model} from './data';
export const HISTORY_TILE=5*86400000;
export const HISTORY_START=Date.UTC(2018,11,31,15);
export function historyTileKeys(from:number,to:number){const keys:number[]=[];for(let t=Math.floor(Math.max(from,HISTORY_START)/HISTORY_TILE)*HISTORY_TILE;t<=to;t+=HISTORY_TILE)keys.push(t);return keys;}
export type ForecastResponse={origin:string;model:Model;forecastAvailable:boolean;reconstructed?:boolean;canReconstruct?:boolean;forecastSource?:string;issuedAt?:string};
export type CompactForecast={origin:number;values:number[];provenance:string;issuedAt?:string};
export function expandForecast(record:CompactForecast,name:string,unit:string):ForecastResponse{return {origin:new Date(record.origin).toISOString(),forecastAvailable:true,reconstructed:record.provenance!=='issued-archive',forecastSource:record.provenance,issuedAt:record.issuedAt,model:{name,unit,source:'history-window',provenance:record.provenance,points:record.values.map((predicted,i)=>({time:new Date(record.origin+(i+1)*600000).toISOString(),actual:null,predicted}))}};}

export function manualForecastWindow(origin:number){const to=Math.floor(origin/600000)*600000;return {from:Math.max(HISTORY_START,to-719*600000),to};}

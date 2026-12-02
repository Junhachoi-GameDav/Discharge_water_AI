import {runtimeConfig} from './runtime-config';
import {readFile,readdir,stat} from 'node:fs/promises';
import path from 'node:path';
export type ObservationRow=[number,number|null,number|null,number|null];
// A small RFC4180 reader: escaped quotes, commas and embedded newlines are preserved.
export function parseCsv(text:string):string[][]{
 const rows:string[][]=[];let row:string[]=[],cell='',quoted=false;
 for(let i=0;i<text.length;i++){
  const c=text[i];
  if(c==='"'){if(quoted&&text[i+1]==='"'){cell+='"';i++;}else quoted=!quoted;}
  else if(c===','&&!quoted){row.push(cell);cell='';}
  else if((c==='\n'||c==='\r')&&!quoted){if(c==='\r'&&text[i+1]==='\n')i++;row.push(cell);if(row.some(Boolean))rows.push(row);row=[];cell='';}
  else cell+=c;
 }
 if(quoted)throw new Error('Incomplete CSV');
 if(cell||row.length){row.push(cell);rows.push(row);}
 if(rows[0]?.[0])rows[0][0]=rows[0][0].replace(/^\ufeff/,'');
 return rows;
}
const numeric=(value:string|undefined)=>value==null||value.trim()===''?null:Number.isFinite(Number(value))?Number(value):null;
export function observationRows(csv:string, rawRelease=false):ObservationRow[]{
 const [header,...rows]=parseCsv(csv);if(!header)return [];
 const indices=['관측일시','저수위(EL.m)','유역대표강우_근사_10분(mm)','여수토(수문) 방류량(m3)'].map(key=>header.indexOf(key));
 if(indices[0]<0)throw new Error('Observation timestamp missing');
 const unique=new Map<number,ObservationRow>();
 for(const row of rows){const timestamp=Date.parse((row[indices[0]]??'').replace(' ','T')+'+09:00');if(!Number.isFinite(timestamp))continue;const release=numeric(row[indices[3]]);unique.set(timestamp,[timestamp,numeric(row[indices[1]]),numeric(row[indices[2]]),release===null||release<0?null:rawRelease?release:Number(release>0)]);}
 return [...unique.values()].sort((a,b)=>a[0]-b[0]);
}
const cache=new Map<string,{version:string;rows:ObservationRow[]}>();
const pending=new Map<string,Promise<ObservationRow[]>>();
async function monthly(file:string,rawRelease:boolean){
 const cacheKey=JSON.stringify([file,rawRelease]);const info=await stat(file);const version=`${info.mtimeMs}:${info.size}`;const saved=cache.get(cacheKey);
 if(saved?.version===version){cache.delete(cacheKey);cache.set(cacheKey,saved);return saved.rows;}
 let task=pending.get(cacheKey);if(!task){task=(async()=>{const rows=observationRows(await readFile(file,'utf8'),rawRelease);cache.set(cacheKey,{version,rows});while(cache.size>16)cache.delete(cache.keys().next().value!);return rows;})();pending.set(cacheKey,task);}
 try{return await task;}finally{pending.delete(cacheKey);}
}
export async function readObservations(from:number,to:number,root:string,rawRelease=false){
 const directory=runtimeConfig(root).training;
 const start=new Date(from+9*3600000).toISOString().slice(0,7).replace('-','_');
 const end=new Date(to+9*3600000).toISOString().slice(0,7).replace('-','_');
 const files=(await readdir(directory)).filter(name=>/^20\d{2}_\d{2}\.csv$/.test(name)&&name.slice(0,7)>=start&&name.slice(0,7)<=end).sort();
 const batches=await Promise.all(files.map(file=>monthly(path.join(directory,file),rawRelease)));
 return batches.flatMap(rows=>rows.filter(row=>row[0]>=from&&row[0]<=to));
}

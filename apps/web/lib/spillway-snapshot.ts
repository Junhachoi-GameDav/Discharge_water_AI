import {MODEL_NAMES,type DashboardData} from './data';
import {readObservations} from './observation-store';
import {runtimeConfig} from './runtime-config';

export async function normalizeSpillway(data: DashboardData) {
 const release = data.models.release;
 if (release.series === 'spillway-gate-v2') return data;
 const times = release.points.map(point => Date.parse(point.time)).filter(Number.isFinite);
 const rows = times.length
   ? await readObservations(Math.min(...times), Math.min(Date.now(), Math.max(...times)), runtimeConfig().root, true).catch(() => [])
   : [];
 const volumes = new Map(rows.map(row => [row[0], row[3]]));
 data.models.release = {
   name: MODEL_NAMES.release, series: 'spillway-gate-v2', unit: 'ON/OFF',
   status: 'forecast-unavailable', source: 'WRMS 여수토(수문)',
   description: '여수토 V2 추정 발행 대기',
   points: release.points.map(({time,horizonHours}) => ({
     time,horizonHours,observedVolume:volumes.get(Date.parse(time))??null,
     actual:volumes.get(Date.parse(time))==null?null:Number(volumes.get(Date.parse(time))!>0),predicted:null,
   })),
 };
 return data;
}

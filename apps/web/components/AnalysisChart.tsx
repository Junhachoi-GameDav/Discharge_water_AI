'use client';
import {useEffect,useMemo,useRef,useState} from 'react';
import {ArrowLeft,ArrowRight,Clock3,CloudRain,Info,LoaderCircle,Minus,Plus,RotateCcw,Waves} from 'lucide-react';
import {ResponsiveContainer,ComposedChart,Line,Bar,XAxis,YAxis,CartesianGrid,ReferenceLine} from 'recharts';
import {MODEL_NAMES,type DashboardData,type Model,type Point} from '@/lib/data';
import {aggregatePoints,displayPoints,snapOrigin,timeDomain,type IntervalKey,type ModelKey} from '@/lib/chart-utils';
import {useObservationWindow} from '@/lib/observation-cache';
import {useForecastWindow,cacheForecast,useManualForecastPreparation} from '@/lib/forecast-cache';
import {releaseZoom} from '@/lib/release-zoom';
import {lineSegments,type SeriesField} from '@/lib/chart-series';
import CursorTooltip from './CursorTooltip';
import CursorActivePoint from './CursorActivePoint';

type ForecastResponse={origin:string;model:Model;forecastAvailable:boolean;reconstructed?:boolean;canReconstruct?:boolean;forecastSource?:string;issuedAt?:string};
const cache=new Map<string,{value:ForecastResponse;at:number}>();
const names:Record<ModelKey,string>={waterLevel:'저수위',rainfall:'강우량',release:'여수토(수문)'};
const intervals:Array<[IntervalKey,string]>=[['10m','10분'],['30m','30분'],['1h','1시간']];
const ranges:Array<[number,string]>=[[6,'6시간'],[12,'12시간'],[24,'1일']];
const label=(n:number,full=false)=>new Date(n).toLocaleString('ko-KR',{timeZone:'Asia/Seoul',...(full?{year:'numeric' as const}:{}),month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
const firstOrigin=Date.parse('2019-01-01T00:00:00+09:00');
export default function AnalysisChart({data}:{data:DashboardData}){
 const now=Date.parse(data.now??new Date().toISOString());
 const latestOrigin=Date.parse(data.snapshotOrigin??'');
 const initialOrigin=Number.isFinite(latestOrigin)&&now-latestOrigin<=30*60000?latestOrigin:snapOrigin(now);
 const [modelKey,setModelKey]=useState<ModelKey>('waterLevel');
 const [showReleaseZoom,setShowReleaseZoom]=useState(true);
 const [interval,setInterval]=useState<IntervalKey>('10m');
 const [origin,setOrigin]=useState(initialOrigin),[pastHours,setPastHours]=useState(6);
 const [packet,setPacket]=useState<{key:string;value:ForecastResponse}|null>(null);
 const [loading,setLoading]=useState(false),[error,setError]=useState(''),[dragging,setDragging]=useState(false);
 const sequence=useRef(0),container=useRef<HTMLDivElement>(null),drag=useRef<{x:number;origin:number;lastX:number}|null>(null),frame=useRef<number|null>(null),controller=useRef<AbortController|null>(null);
 const selectedOrigin=snapOrigin(origin),requestKey=`${selectedOrigin}:${modelKey}`;
 const manual=useManualForecastPreparation();
 const computing=manual.busy&&manual.job?.to===selectedOrigin&&manual.job?.model===modelKey;
 const forecastWindow=useForecastWindow(origin,pastHours,modelKey,data,dragging);
 const history=forecastWindow.forecast??(packet?.key===requestKey?packet.value:null);
 const observations=useObservationWindow(origin,pastHours,data,[forecastWindow.observationRevision,manual.job?.observationRevision??''].sort().at(-1));
 const clamp=(value:number)=>Math.max(firstOrigin,Math.min(snapOrigin(now),value));
 useEffect(()=>{
  const seq=++sequence.current;controller.current?.abort();controller.current=new AbortController();const abort=controller.current;
  setError('');if(dragging){setLoading(false);return;}
  const saved=cache.get(requestKey);if(saved)setPacket({key:requestKey,value:saved.value});
  if(saved&&Date.now()-saved.at<30000){setLoading(false);return;}
  setLoading(true);
  const timer=setTimeout(async()=>{
   try{
    const query=new URLSearchParams({origin:new Date(selectedOrigin).toISOString(),model:modelKey,reconstruct:'0'});
    const res=await fetch('/api/history?'+query,{signal:abort.signal});const body=await res.json();
    if(!res.ok)throw new Error(body.error??'예측 기록을 불러오지 못했습니다.');
    if(Date.parse(body.origin)!==selectedOrigin)throw new Error('예측 기준 시점이 일치하지 않습니다.');
    cacheForecast(selectedOrigin,modelKey,body);cache.delete(requestKey);cache.set(requestKey,{value:body,at:Date.now()});while(cache.size>160)cache.delete(cache.keys().next().value!);
    if(seq===sequence.current){setPacket({key:requestKey,value:body});setLoading(false);}
   }catch(e){if(seq===sequence.current&&!abort.signal.aborted){setError(e instanceof Error?e.message:'예측 조회 실패');setLoading(false);}}
  },120);
  return()=>{clearTimeout(timer);abort.abort();};
 },[requestKey,dragging,data.observedThrough]);
 useEffect(()=>{
  const node=container.current;if(!node)return;
  const wheel=(event:WheelEvent)=>{event.preventDefault();setPastHours(h=>Math.max(2,Math.min(240,h*(event.deltaY>0?1.15:1/1.15))));};
  node.addEventListener('wheel',wheel,{passive:false});return()=>{node.removeEventListener('wheel',wheel);if(frame.current!==null)cancelAnimationFrame(frame.current);};
 },[]);
 const reconstruct=()=>manual.start(selectedOrigin,modelKey);
 const selected=history?.model??data.models[modelKey];
 const displayUnit=modelKey==='rainfall'?'mm':selected.unit;
 const rawPoints=useMemo(()=>{
  const index={waterLevel:1,rainfall:2,release:3}[modelKey];
  const values=new Map<number,Point>();
  for(const row of observations.rows)if(row[0]>=origin-pastHours*3600000&&row[0]<=origin+pastHours*3600000){values.set(row[0],{time:new Date(row[0]).toISOString(),actual:row[index],predicted:null});}
  if(history?.forecastAvailable)for(const point of history.model.points){const time=Date.parse(point.time);const observed=values.get(time);if(time>selectedOrigin&&point.predicted!=null)values.set(time,{time:point.time,actual:observed?.actual??null,predicted:point.predicted});}
  return displayPoints([...values.values()],origin,now,true,!!history?.forecastAvailable);
 },[observations.rows,origin,pastHours,now,interval,modelKey,history]);
 const points=useMemo(()=>aggregatePoints(rawPoints,interval,modelKey,origin),[rawPoints,interval,modelKey,origin]);
 const domain=timeDomain(origin,pastHours,pastHours);
 const series=useMemo(()=>Object.fromEntries((['actual','postActual','predicted'] as SeriesField[]).map(field=>[field,lineSegments(rawPoints,field,origin,now,interval,modelKey)])) as Record<SeriesField,typeof rawPoints[]>,[rawPoints,origin,now,interval,modelKey]);
 const zoom=useMemo(()=>releaseZoom(points,origin,pastHours,pastHours),[points,origin,pastHours]);
 const move=(direction:number)=>setOrigin(o=>clamp(snapOrigin(o)+direction*600000));
 const reset=()=>{setOrigin(Number.isFinite(latestOrigin)&&now-latestOrigin<=30*60000?latestOrigin:snapOrigin(now));setPastHours(6);};
 const analog=modelKey==='rainfall'&&(history?.forecastSource==='observation-analog'||history?.model.provenance==='observation-analog');
 const sourceLabel=analog?'관측 기반 강우 추정':computing?'5일 예측 복원 중':loading?'예측 기록 확인 중':history?.forecastAvailable?(history.reconstructed?'저장된 모델 재현':'당시 발행 예측'):'관측 이력 · 예측 기록 없음';
 const pointerOrigin=(clientX:number)=>drag.current?clamp(drag.current.origin-(clientX-drag.current.x)/Math.max(1,(container.current?.clientWidth??1000)-72)*pastHours*2*3600000):origin;
 return <section className="analysis-workspace"><div className="analysis-toolbar"><div className="model-tabs" role="group" aria-label="분석 모델">{(Object.keys(names) as ModelKey[]).map(key=><button key={key} className={key===modelKey?'active':''} onClick={()=>setModelKey(key)}>{key==='rainfall'?<CloudRain size={15}/>:<Waves size={15}/>} {names[key]}</button>)}</div><div className="period-control"><span className="view-unit-label">기간 =</span><div className="range-control period-tabs" role="group" aria-label="차트 표시 기간">{ranges.map(([hours,text])=><button key={hours} className={pastHours===hours?'active':''} onClick={()=>setPastHours(hours)}>{text}</button>)}</div></div><div className="view-unit-control"><span className="view-unit-label">보기 단위 =</span><div className="range-control interval-tabs" role="group" aria-label="차트 집계 간격">{intervals.map(([key,text])=><button key={key} className={key===interval?'active':''} onClick={()=>setInterval(key)}>{text}</button>)}</div></div><button className="current-button" onClick={reset}><RotateCcw size={13}/>현재로</button></div>
 <div className="analysis-meta"><div><span className="eyebrow">{names[modelKey]} · {displayUnit}</span><h2>{MODEL_NAMES[modelKey]}</h2></div><span className={`forecast-state ${history?.reconstructed?'reconstructed':''}`}>{(loading||computing)&&<LoaderCircle size={12} className="spin"/>}{sourceLabel}</span></div>
 <div className="analysis-origin-row"><span><Clock3 size={13}/>선택 기준 <output data-testid="selected-origin">{label(selectedOrigin,true)}</output></span><div className="origin-jump"><button className="saved-origin-button" onClick={reconstruct} disabled={manual.submitting||(manual.busy&&manual.job?.to===selectedOrigin&&manual.job.model===modelKey)} data-testid="restore-five-days">{manual.submitting?'5일 구간 요청 중':'이 시점 포함 5일 예측 복원'}</button><input aria-label="분석 기준 날짜와 시간" type="datetime-local" step="600" value={new Date(selectedOrigin+9*3600000).toISOString().slice(0,16)} onChange={e=>{const t=Date.parse(e.target.value+'+09:00');if(Number.isFinite(t))setOrigin(clamp(snapOrigin(t)));}}/>{data.snapshotOrigin&&<button className="saved-origin-button" onClick={()=>setOrigin(clamp(Date.parse(data.snapshotOrigin!)))}>최신 발행</button>}</div><div><button aria-label="이전 원점" onClick={()=>move(-1)}><ArrowLeft size={14}/></button><button aria-label="다음 원점" onClick={()=>move(1)} disabled={selectedOrigin>=snapOrigin(now)}><ArrowRight size={14}/></button><button aria-label="차트 확대" onClick={()=>setPastHours(h=>Math.max(2,h/1.5))}><Plus size={14}/></button><button aria-label="차트 축소" onClick={()=>setPastHours(h=>Math.min(240,h*1.5))}><Minus size={14}/></button></div></div>
 <div className="analysis-legends"><span><i className="actual"/>기준 이전 관측</span><span><i className="forecast"/>{modelKey==='release'?'V2 상태 추정 · 최대 12시간':analog?'관측 기반 강우 추정':'모델 예측 · 최대 12시간'}</span><span><i className="truth"/>사후 관측</span>{modelKey==='release'&&<label className="release-zoom-toggle"><input type="checkbox" checked={showReleaseZoom} onChange={e=>setShowReleaseZoom(e.target.checked)}/>여수토 상태 세부 보기창</label>}<small>{modelKey==='rainfall'?'구간 합계':'구간 마지막 관측값'} · {intervals.find(item=>item[0]===interval)?.[1]} 집계</small></div>
 <div ref={container} className={`analysis-canvas ${dragging?'dragging':''}`} role="application" aria-label="과거 예측 분석 차트. 오른쪽 드래그는 과거 탐색, 마우스 휠은 확대 축소, 좌우 방향키는 원점 이동" tabIndex={0} data-testid="analysis-chart" data-window-start={domain[0]} data-window-end={domain[1]} data-view-hours={pastHours} data-view-interval={interval} data-points={points.length} data-forecast-points={points.filter(p=>p.predicted!=null).length} data-forecast-records={forecastWindow.records} data-prefetched-tiles={observations.cachedTiles}
 onKeyDown={e=>{if(e.key==='ArrowLeft'){e.preventDefault();move(-1);}if(e.key==='ArrowRight'){e.preventDefault();move(1);}}}
 onPointerDown={e=>{if(e.button!==0)return;drag.current={x:e.clientX,lastX:e.clientX,origin};setDragging(true);e.currentTarget.setPointerCapture(e.pointerId);}}
 onPointerMove={e=>{if(!drag.current)return;drag.current.lastX=e.clientX;if(frame.current===null)frame.current=requestAnimationFrame(()=>{frame.current=null;if(drag.current)setOrigin(pointerOrigin(drag.current.lastX));});}}
 onPointerUp={e=>{if(!drag.current)return;const target=pointerOrigin(e.clientX);drag.current=null;if(frame.current!==null){cancelAnimationFrame(frame.current);frame.current=null;}setOrigin(snapOrigin(target));setDragging(false);if(e.currentTarget.hasPointerCapture(e.pointerId))e.currentTarget.releasePointerCapture(e.pointerId);}}
 onPointerCancel={()=>{drag.current=null;setOrigin(value=>snapOrigin(value));setDragging(false);}}>
 <ResponsiveContainer width="100%" height="100%"><ComposedChart data={points} margin={{top:20,right:20,left:0,bottom:8}}><CartesianGrid stroke="#eaf0f7" strokeDasharray="3 5"/><XAxis type="number" dataKey="timestamp" domain={domain} allowDataOverflow tickFormatter={v=>label(v)} tick={{fill:'#90a0b5',fontSize:10}} axisLine={{stroke:'#dde5f1'}} tickLine={false} minTickGap={55}/><YAxis ticks={modelKey==='release'?[0,1]:undefined} tickFormatter={v=>modelKey==='release'?(v?'ON':'OFF'):v} domain={modelKey==='release'?[0,1]:modelKey==='waterLevel'?['auto','auto']:[0,'auto']} width={52} tick={{fill:'#91a0b4',fontSize:10}} axisLine={false} tickLine={false}/><ReferenceLine x={origin} stroke="#4774cf" strokeWidth={1.5} strokeDasharray="5 4"/>{modelKey==='rainfall'?<><Bar dataKey="actual" fill="#437aeb" maxBarSize={16} isAnimationActive={false}/><Bar dataKey="postActual" fill="#b6c2d5" maxBarSize={16} isAnimationActive={false}/><Bar dataKey="predicted" fill="#22ae83" maxBarSize={16} isAnimationActive={false}/>{series.predicted.map((segment,index)=><Line key={`rain-predicted:${index}`} data={segment} dataKey="predicted" stroke="#159874" strokeWidth={2} strokeDasharray="5 4" type="linear" dot={segment.length===1?{r:2}:false} activeDot={false} connectNulls={false} isAnimationActive={false}/>)}</>:<>{(['actual','postActual','predicted'] as SeriesField[]).flatMap(field=>series[field].map((segment,index)=><Line key={`${field}:${index}`} data={segment} dataKey={field} name={field} type={modelKey==='release'?'stepAfter':'linear'} stroke={field==='actual'?'#3770e3':field==='postActual'?'#a8b8cd':'#1ca77f'} strokeWidth={field==='postActual'?1.8:2.2} strokeDasharray={field==='actual'?undefined:field==='predicted'?'6 4':'3 4'} dot={segment.length===1?{r:2}:false} activeDot={false} connectNulls={false} isAnimationActive={false}/>))}</>}<CursorActivePoint parentRef={container} colors={{actual:'#3770e3',postActual:'#a8b8cd',predicted:'#1ca77f'}}/></ComposedChart></ResponsiveContainer>
 {modelKey==='release'&&showReleaseZoom&&<div className="release-zoom-inset" data-testid="release-zoom" data-points={zoom.rows.length} data-window-start={zoom.time[0]} data-window-end={zoom.time[1]} data-view-interval={interval} aria-label="여수토 상태 세부 보기창"><strong>여수토 상태 세부 보기 <small>전후 {pastHours.toFixed(1)}시간 · {intervals.find(item=>item[0]===interval)?.[1]}</small></strong><ResponsiveContainer width="100%" height={145}><ComposedChart data={zoom.rows} margin={{top:12,right:8,left:0,bottom:0}}><CartesianGrid stroke="#edf1f6" strokeDasharray="3 3"/><XAxis dataKey="timestamp" type="number" domain={zoom.time} allowDataOverflow tickFormatter={v=>label(v)} tick={{fontSize:8,fill:'#8793a7'}} minTickGap={65}/><YAxis domain={zoom.domain} allowDataOverflow width={56} tick={{fontSize:9,fill:'#8793a7'}} tickFormatter={v=>Number(v).toLocaleString('ko-KR',{maximumFractionDigits:1})}/><ReferenceLine x={origin} stroke="#8395b0" strokeDasharray="3 3"/><Line dataKey="actual" type="stepAfter" stroke="#3770e3" dot={false} activeDot={false} isAnimationActive={false}/><Line dataKey="postActual" type="stepAfter" stroke="#a8b8cd" strokeDasharray="3 4" dot={false} activeDot={false} isAnimationActive={false}/><Line dataKey="predicted" type="stepAfter" stroke="#1ca77f" strokeWidth={2} strokeDasharray="6 4" dot={false} activeDot={false} isAnimationActive={false}/></ComposedChart></ResponsiveContainer></div>}
 <CursorTooltip parentRef={container} points={points} domain={domain} unit={displayUnit} margin={{left:52,right:20,top:20,bottom:38}} disabled={dragging}/><span className="origin-marker" data-testid="origin-reference" data-ratio="0.5"><b>예측 기준</b></span>
 {observations.loading&&points.length===0&&<div className="chart-empty"><LoaderCircle size={18} className="spin"/><span>관측 이력을 미리 불러오는 중입니다.</span></div>}
 {!observations.loading&&points.length===0&&<div className="chart-empty"><Info size={21}/><span>선택한 시점의 관측 자료가 없습니다.</span></div>}
 </div>
 <div className="analysis-bottom"><span>오른쪽 드래그로 과거 탐색 · 휠 확대(과거 최대 10일) · ← → 기준 이동</span><span>{observations.loading?'인접 관측 불러오는 중':`관측 ${observations.cachedTiles}개 구간 선로딩`} · 과거 {pastHours.toFixed(1)}시간</span></div>
 <div className="analysis-notice history-preparation" data-testid="history-preparation"><span>5일 단위 자동 로딩 · 저장된 시점별 예측 {forecastWindow.records.toLocaleString()}개</span><span>{forecastWindow.status==='complete'?`구간 준비 완료${forecastWindow.missing?` · 입력 부족 ${forecastWindow.missing}개 시점`:''}`:forecastWindow.status==='failed'?'구간 준비 실패 · 잠시 후 자동 재시도':`${forecastWindow.message??'인접 관측·예측 준비 중'}${forecastWindow.total?` (${forecastWindow.completed}/${forecastWindow.total})`:''}`}</span></div>
 {!dragging&&!loading&&!computing&&history&&!history.forecastAvailable&&<div className="analysis-notice"><Info size={13}/><span>이 원점의 보관 예측이 없어 자동 복원 대기 중입니다. 위 버튼으로 선택 시점까지의 5일 구간 전체를 복원할 수 있습니다.</span></div>}
 {manual.job&&<div className="analysis-notice" data-testid="manual-forecast-progress"><span>{names[manual.job.model]} · {label(manual.job.from)} ~ {label(manual.job.to)} · 5일 구간 예측 복원</span><span>{manual.job.status==='complete'?'준비 완료':manual.job.message??'전체 구간 준비 중'} · {manual.job.completed}/{manual.job.total}개 원점{manual.job.missing?` · 입력 부족 ${manual.job.missing}개`:''}</span></div>}
 {manual.error&&<div className="analysis-notice">{manual.error}</div>}
 {computing&&<div className="analysis-notice"><LoaderCircle size={13} className="spin"/>선택 시점까지 5일분의 예측을 준비합니다. 준비된 시점부터 표시하며 관측 차트는 계속 이동할 수 있습니다.</div>}
 {(error||observations.error||forecastWindow.error)&&<div className="analysis-notice"><Info size={13}/>{error||observations.error||forecastWindow.error}</div>}
 {history?.reconstructed&&!analog&&<div className="analysis-notice">저장된 모델 재현: 당시 이전 입력으로 계산한 결과이며, 실제 발행 예측과 구분합니다.</div>}
 {analog&&<div className="analysis-notice" data-testid="rainfall-analog-notice">과거 관측 강수량의 유사 사례로 계산한 12시간 참고 추정입니다. 당시 공식 예보 또는 이후 관측을 복사한 선이 아닙니다.</div>}
 {pastHours===6&&<div className="analysis-notice">6시간 미래 구간을 표시합니다. 모델 예측은 최대 12시간입니다.</div>}
 {pastHours>12&&<div className="analysis-notice">예측은 선택 기준 시점부터 12시간까지만 표시합니다. 기준 이후 관측은 현재까지 수집된 자료가 있을 때만 표시합니다.</div>}
 </section>;
}

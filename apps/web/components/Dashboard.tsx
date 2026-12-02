'use client';
import {useEffect,useRef,useState} from 'react';
import {Waves,LayoutDashboard,ChartNoAxesCombined,History,ChevronDown,MapPin,RefreshCw,Download,ArrowUpRight,CloudRain,Droplets,Database,Clock3,ArrowRight,ShieldCheck,Info,X,Check,Activity,BookOpen} from 'lucide-react';
import LiveChart from './LiveChart';
import AnalysisChart from './AnalysisChart';
import {emptyData,MODEL_NAMES,type DashboardData,type Model} from '@/lib/data';
const workerLabel=(value?:string)=>({'collection-failed':'수집 재시도 대기','inference-failed':'예측 생성 재시도 대기','collecting':'관측 수집 중','running':'수집·예측 확인 중','published':'새 자료 반영 완료','success':'새 자료 반영 완료','stale':'최신 자료 대기','idle':'다음 수집 대기','locked':'수집 작업 진행 중'}[value??'']??'수집 상태 확인 중');
const fmt=(n:number|null|undefined,d=2)=>n==null?'—':n.toLocaleString('ko-KR',{maximumFractionDigits:d,minimumFractionDigits:d});
const date=(v:string)=>new Date(v).toLocaleString('ko-KR',{timeZone:'Asia/Seoul',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
function latest(m:Model,origin?:string){return [...m.points].reverse().find(p=>p.actual!=null&&(!origin||Date.parse(p.time)<=Date.parse(origin)));}
export default function Dashboard(){
 const [data,setData]=useState<DashboardData>(emptyData),[hours,setHours]=useState(6),[view,setView]=useState('overview'),[refreshing,setRefreshing]=useState(false),[toast,setToast]=useState(''),[detail,setDetail]=useState(false),[loadError,setLoadError]=useState('');
 const [clockNow,setClockNow]=useState(0);
 useEffect(()=>{setClockNow(Date.now());const timer=setInterval(()=>setClockNow(Date.now()),60000);return()=>clearInterval(timer);},[]);
 const lastGoodRef=useRef(false);
 const snapshotRef=useRef('');
 const modalRef=useRef<HTMLElement>(null);
 const detailButtonRef=useRef<HTMLButtonElement>(null);
 useEffect(()=>{
  if(!detail)return;
  const modal=modalRef.current;
  const buttons=modal?.querySelectorAll<HTMLButtonElement>('button');
  buttons?.[0]?.focus();
  const onKeyDown=(event:KeyboardEvent)=>{
   if(event.key==='Escape'){event.preventDefault();setDetail(false);}
   if(event.key==='Tab'&&buttons?.length){
    const first=buttons[0],last=buttons[buttons.length-1];
    if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}
    else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}
   }
  };
  document.addEventListener('keydown',onKeyDown);
  return()=>{document.removeEventListener('keydown',onKeyDown);detailButtonRef.current?.focus();};
 },[detail]);
 const load=async(reason:'initial'|'manual'|'background'='manual')=>{
  if(reason!=='background')setRefreshing(true);
  try{
   const res=await fetch(`/api/dashboard?t=${Date.now()}`,{cache:'no-store'});
   if(!res.ok)throw new Error();
   const json=await res.json();
   for(const key of ['waterLevel','rainfall','release'] as const){if(json.models?.[key])json.models[key].name=MODEL_NAMES[key];}
   if(!['waterLevel','rainfall','release'].every(key=>Array.isArray(json.models?.[key]?.points)))throw new Error();
   const signature=JSON.stringify({mode:json.mode,origin:json.origin,observedThrough:json.observedThrough,stale:json.stale,sourceStatus:json.sourceStatus,workerStatus:json.workerStatus,reservoir:json.reservoir,models:json.models});
   if(snapshotRef.current!==signature){snapshotRef.current=signature;setData(json);}
   lastGoodRef.current=true;
   setLoadError('');
   return true;
  }catch{
   const message=lastGoodRef.current?'데이터를 갱신하지 못해 마지막 정상 자료를 유지합니다.':'관측 자료를 불러오지 못했습니다. 다시 시도해 주세요.';
   if(!lastGoodRef.current)setData(emptyData);
   setLoadError(message);
   if(reason!=='background')setToast(message);
   return false;
  }finally{if(reason!=='background')setRefreshing(false);}
 };
 useEffect(()=>{load('initial');const timer=setInterval(()=>{load('background');},60000);return()=>clearInterval(timer);},[]);useEffect(()=>{if(toast){const id=setTimeout(()=>setToast(''),3500);return()=>clearTimeout(id);}},[toast]);
 const current=data;const replay=true;const now=clockNow;const observedThrough=current.observedThrough??current.snapshotOrigin??current.origin??current.generatedAt;const stale=replay&&(current.stale===true||now-Date.parse(observedThrough)>30*60000);const r=current.reservoir,models=current.models;const cutoff=new Date(Math.min(now,Date.parse(observedThrough))).toISOString();const water=latest(models.waterLevel,cutoff),rain=latest(models.rainfall,cutoff),release=latest(models.release,cutoff);const updated=water?.time??observedThrough;
 const exportCsv=()=>{const a=document.createElement('a');a.href='/api/export?mode=source';a.download='reservoir-model-source.csv';document.body.appendChild(a);a.click();a.remove();};
 if(data.mode==='unavailable')return <div className="initial-state"><img src="/brand/original-logo.png" alt=""/><h1>방류량 모니터링 시스템</h1><p role="status">{loadError||'관측 자료를 연결하고 있습니다.'}</p>{loadError&&<button className="secondary-button" onClick={()=>load('manual')}>다시 불러오기</button>}</div>;
 return <div className="app-shell"><aside className="sidebar"><a className="brand" href="/" aria-label="방류량 모니터링 시스템 홈"><span className="brand-logo"><img src="/brand/original-logo.png" alt=""/></span><div className="brand-title"><strong>방류량 모니터링<br/>시스템</strong><p>저수지 통합 관제</p></div></a><div className="workspace"><span className="avatar">관</span><div><b>수자원 관리센터</b><small>통합 관제 워크스페이스</small></div><ChevronDown size={14}/></div><div className="nav-label">WORKSPACE</div><nav>{[{id:'overview',icon:LayoutDashboard,label:'종합현황'},{id:'analysis',icon:ChartNoAxesCombined,label:'데이터 분석'},{id:'history',icon:History,label:'이력 관리'}].map(({id,icon:Icon,label})=><button key={id} className={view===id?'nav-item selected':'nav-item'} onClick={()=>setView(id)}><Icon size={20}/>{label}{view===id&&<span className="nav-dot"/>}</button>)}</nav><div className="nav-label reservoir-label">모니터링 저수지 <span>01</span></div><button className="reservoir-item" onClick={()=>{setView('overview');}}><span className="reservoir-dot"/><div><b>{data.reservoir.name}</b><small>{data.reservoir.location}</small></div><ChevronDown size={13}/></button><div className="sidebar-bottom"><div className="connection"><span/><b>{stale?'최신 수집 대기':'실시간 관측 모니터링'}</b><small>현재 화면과 과거 분석을 구분합니다.</small></div><div className="sidebar-foot"><ShieldCheck size={16}/>수자원 예측 플랫폼<span>v1.0</span></div></div></aside><main><header><div><div className="breadcrumb">모니터링 <span>/</span> {view==='analysis'?'데이터 분석':view==='history'?'이력 관리':'종합현황'}</div><div className="page-heading"><h1>{r.name}</h1><span className="location"><MapPin size={13}/>{r.location}</span><span className="status-badge"><span/>{stale?'최신 수집 대기':'실시간 관측'}</span></div><p className="page-description">저수지의 흐름을 한눈에, 더 나은 수자원 관리를 위한 예측</p></div><div className="header-tools"><div className="updated"><Clock3 size={13}/>데이터 기준 <b>{new Date(updated).toLocaleString('ko-KR',{timeZone:'Asia/Seoul',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false})}</b></div><div className="actions"><button className="icon-button" aria-label="데이터 새로고침" onClick={async()=>{const loaded=await load();if(loaded)setToast('관측과 예측을 새로 불러왔습니다.');}}><RefreshCw size={16} className={refreshing?'spin':''}/></button><button className="secondary-button" onClick={exportCsv}><Download size={15}/>데이터 내보내기</button></div></div></header><div className="context-bar"><div><Activity size={15}/><b>{stale?'WAITING FOR DATA':'LIVE CLOCK'}</b><span>{stale?'최신 관측이 도착하지 않았습니다. 과거 자료를 현재값으로 표시하지 않습니다.':'현재 시계 기준으로 수집된 관측과 현재 원점 예측만 표시합니다.'}</span></div></div>{stale&&<div className="collection-warning"><Info size={14}/><div><b>최신 수집 대기</b><span>현재 시각 {new Date(now).toLocaleString('ko-KR',{timeZone:'Asia/Seoul',hour12:false})} · 마지막 수집 {new Date(observedThrough).toLocaleString('ko-KR',{timeZone:'Asia/Seoul',hour12:false})}</span></div><button onClick={()=>setView('analysis')}>과거 데이터 분석 <ArrowRight size={13}/></button></div>}{current.workerStatus&&<div className="worker-status"><Activity size={12}/><span>수집 작업 · {workerLabel(current.workerStatus.status)}</span>{current.workerStatus.attemptedAt&&<span>최근 시도 {date(current.workerStatus.attemptedAt)}</span>}{current.workerStatus.nextAttemptAt&&<span>다음 확인 {date(current.workerStatus.nextAttemptAt)}</span>}</div>}{loadError&&<div className="data-warning" role="status"><Info size={13}/>{loadError}</div>}
 {view==='overview'&&<><div className="section-heading"><h2>저수지 현황</h2><span><span className="tiny-dot"/>모델별 관측 시점 기준</span></div><section className="overview-grid"><div className="metrics-grid"><Metric title="저수위" icon={<Waves size={19}/>} value={fmt(water?.actual)} unit={models.waterLevel.unit} note="최근 관측 수위" detail={water?date(water.time):'관측값 없음'} color="blue"/><Metric title="저수율" icon={<Droplets size={19}/>} value={fmt(r.storageRate,1)} unit="%" note={r.storageRate!=null?'기준 시점 관측 저수율':'제원 데이터 연결 대기'} detail={r.storageRate!=null?date(updated):'수위·용량 환산식 필요'} color="blue"/><Metric title="저수량" icon={<Database size={19}/>} value={r.storage!=null?fmt(r.storage/1000,1):'—'} unit="천 m³" note={r.storage!=null?'기준 시점 관측 저수량':'제원 데이터 연결 대기'} detail={r.storage!=null?date(updated):'저수량 원자료 필요'} color="blue"/><Metric title="강우량" icon={<CloudRain size={19}/>} value={fmt(rain?.actual,1)} unit={models.rainfall.unit} note="최근 관측 강우량" detail={rain?date(rain.time):'관측값 없음'} color="green"/></div><div className="summary-stack"><section className="release-panel"><div className="panel-top"><h3><Waves size={18}/>여수토 방류 현황</h3><span className="orange-chip">최근 수집값</span></div><div className="release-content"><div><span className="eyebrow">여수토(수문) 원자료</span><div className="release-value">{fmt(release?.observedVolume,1)}<small>m³ (원자료)</small></div><span className="release-time"><Clock3 size={12}/>{release?date(release.time)+' · '+(release.actual===1?'ON 기록':'OFF 기록'):'관측값 없음'}</span></div><div className="release-stat"><span>예측 모델</span><b>{models.release.name}</b><small>V2 물수지 시나리오</small><span className="source-hint">ON/OFF는 양수 기록·추정 상태이며 실제 개폐 로그와 다를 수 있습니다.</span></div></div></section></div></section>
 <section className="charts-section"><div className="section-heading"><div><h2>관측과 예측의 흐름</h2><p>현재 시계 기준 전후 {hours}시간 · 과거 시점 비교는 데이터 분석에서 확인하세요.</p></div><div className="range-control">{[6,12,24].map(h=><button key={h} className={hours===h?'active':''} onClick={()=>setHours(h)}>{h===24?'1일':`${h}시간`}</button>)}</div></div><div className="charts-grid"><LiveChart now={now} observedThrough={observedThrough}  model={models.waterLevel} title="저수위" color="#3065ef" hours={hours}/><LiveChart now={now} observedThrough={observedThrough}  model={models.rainfall} title="강우량" color="#477af1" hours={hours}/><LiveChart now={now} observedThrough={observedThrough}  model={models.release} title="여수토(수문)" color="#7960d8" hours={hours}/></div></section></>}
 {view==='analysis'&&<AnalysisChart data={current}/>}
 <section className="history-section"><div className="section-heading"><div><h2>알림 이력 <span className="count">1</span></h2><p>데이터 상태와 운영 알림을 확인하세요.</p></div><button className="text-button" onClick={()=>setView(view==='history'?'overview':'history')}>{view==='history'?'종합현황으로':'전체 이력 보기'}<ArrowRight size={14}/></button></div><div className="table-wrap"><table><thead><tr><th>발생 시각</th><th>저수지</th><th>구분</th><th>알림 내용</th><th/></tr></thead><tbody><tr><td>{date(current.generatedAt)}</td><td>{r.name}</td><td><span className="info-badge">안내</span></td><td>{'현재 관측과 모델 예측을 갱신했습니다.'}</td><td><button ref={detailButtonRef} className="text-button" onClick={()=>setDetail(true)}>상세<ArrowUpRight size={14}/></button></td></tr></tbody></table></div></section><footer><span>방류량 모니터링 시스템</span><span><Info size={12}/>모델별 날짜와 관측 단위가 다를 수 있습니다. 예측값은 운영 판단의 참고 자료입니다.</span></footer></main>{toast&&<div className="toast" role="status"><Check size={17}/>{toast}</div>}{detail&&<div className="modal-backdrop" onClick={()=>setDetail(false)}><section ref={modalRef} className="modal" role="dialog" aria-modal="true" aria-label="알림 상세" onClick={e=>e.stopPropagation()}><button className="modal-close icon-button" aria-label="닫기" onClick={()=>setDetail(false)}><X size={20}/></button><span className="modal-icon"><BookOpen size={25}/></span><h2>모델 데이터 연결 안내</h2><p>{'현재 관측과 12시간 미래 예측을 표시합니다. 과거 시점 비교는 데이터 분석에서 확인할 수 있습니다.'}</p><div className="modal-sources">{Object.values(models).map((m,i)=><div key={i}><b>{m.name}</b><span>{m.source}</span></div>)}</div><p className="modal-note">10분 자동 수집과 모델 추론이 연결되어 있습니다. 화면은 60초마다 새 발행본을 확인합니다. 저수율과 저수량은 기준 시점의 원자료이며, 저수지 제원과 누적 방류량은 검증된 환산 자료가 필요합니다.</p><button className="primary-button" onClick={()=>setDetail(false)}>확인</button></section></div>}</div>;
}
function Metric({title,icon,value,unit,note,detail,color}:{title:string;icon:React.ReactNode;value:string;unit:string;note:string;detail:string;color:string}){return <article className={`metric-card ${color}`}><div className="metric-title"><span>{icon}</span>{title}<span className="metric-status"/></div><div className="metric-value">{value}<small>{unit}</small></div><div className="metric-bottom"><span>{note}</span><b>{detail}</b></div></article>;}

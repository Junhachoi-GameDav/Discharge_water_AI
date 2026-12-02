'use client';
import {useEffect,useRef} from 'react';
import {usePlotArea,useXAxisScale,useYAxisScale} from 'recharts';
import type {CursorPointDetail} from './CursorTooltip';
type Field=CursorPointDetail['field'];
type Props={parentRef:{current:HTMLDivElement|null};colors:Record<Field,string>};
export default function CursorActivePoint({parentRef,colors}:Props){
 const xScale=useXAxisScale(),yScale=useYAxisScale(),plot=usePlotArea(),circle=useRef<SVGCircleElement>(null),comparison=useRef<SVGCircleElement>(null);
 useEffect(()=>{const parent=parentRef.current,node=circle.current;if(!parent||!node)return;const hide=()=>{if(comparison.current)comparison.current.style.display='none';node.style.display='none';node.removeAttribute('data-field');node.removeAttribute('data-timestamp');};hide();
  const update=(event:Event)=>{const detail=(event as CustomEvent<CursorPointDetail|null>).detail;if(!detail||!xScale||!yScale||!plot){hide();return;}const x=xScale(detail.timestamp),y=yScale(detail.value);if(x==null||y==null||!Number.isFinite(x)||!Number.isFinite(y)||x<plot.x||x>plot.x+plot.width||y<plot.y||y>plot.y+plot.height){hide();return;}node.setAttribute('cx',String(x));node.setAttribute('cy',String(y));node.setAttribute('stroke',colors[detail.field]);node.setAttribute('fill',colors[detail.field]);node.setAttribute('data-field',detail.field);node.setAttribute('data-timestamp',String(detail.timestamp));node.style.display='block';const other=comparison.current;if(other){const comparisonY=detail.comparisonValue==null?undefined:yScale(detail.comparisonValue);if(comparisonY!=null&&Number.isFinite(comparisonY)&&comparisonY>=plot.y&&comparisonY<=plot.y+plot.height){other.setAttribute('cx',String(x));other.setAttribute('cy',String(comparisonY));other.setAttribute('stroke',colors.predicted);other.setAttribute('fill',colors.predicted);other.setAttribute('data-timestamp',String(detail.timestamp));other.style.display='block';}else other.style.display='none';}};
  parent.addEventListener('reservoir:cursor-point',update);return()=>{hide();parent.removeEventListener('reservoir:cursor-point',update);};
 },[parentRef,xScale,yScale,plot,colors]);
 return <><circle ref={circle} className="cursor-active-point" data-testid="cursor-active-point" r={5} fill="white" pointerEvents="none" style={{display:'none',transition:'none'}}/><circle ref={comparison} className="cursor-active-point" data-testid="cursor-comparison-point" data-field="predicted" r={5} fill="white" pointerEvents="none" style={{display:'none',transition:'none'}}/></>;
}

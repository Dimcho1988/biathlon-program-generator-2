"use client";
import Link from "next/link";
import type {SpeedModel} from "../lib/models";
import {clockTime, speedNumber} from "../lib/speed-tests";

type RegressionPoint = {
  id: string; day: string; name: string; activity: string;
  duration: number; speed: number; measuredDuration: number; measuredSpeed: number;
  reserve: number | undefined; shifted: boolean;
};
const positive = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value) && value > 0;

export function regressionPoints(model: Pick<SpeedModel, "candidate_activities" | "training_adjustment">): RegressionPoint[] {
  if (!model.training_adjustment) return [];
  return (model.candidate_activities ?? []).flatMap(group => group.points.flatMap(point => {
    if (point.status !== "CANDIDATE" || point.regression_rejected || point.training_representative !== true
        || !positive(point.duration_s) || !positive(point.speed_kmh)) return [];
    const shifted = positive(point.reserve_s) && positive(point.estimated_duration_s)
      && positive(point.estimated_speed_kmh);
    return [{
      id: [group.activity_ref, point.start_s, point.end_s, point.duration_s].join(":"),
      activity: group.activity_ref, day: group.day, name: group.name,
      duration: shifted ? point.estimated_duration_s! : point.duration_s,
      speed: shifted ? point.estimated_speed_kmh! : point.speed_kmh,
      measuredDuration: point.duration_s, measuredSpeed: point.speed_kmh,
      reserve: point.reserve_s, shifted,
    }];
  }));
}

const violet = "#8b5cf6";
const coords = (seconds: number, speed: number) => `${clockTime(seconds)} · ${speedNumber(speed)} км/ч`;
const title = (p: RegressionPoint) => `${p.day} · ${p.name} · ${coords(p.duration,p.speed)}${p.shifted ? " (с оценен резерв)" : ""}`;

export function RegressionMarkers({points,active,x,y,onSelect}: {
  points: RegressionPoint[]; active?: string; x: (n:number) => number; y: (n:number) => number;
  onSelect: (id:string) => void;
}) {
  return <g data-regression-markers>
    {points.map(p => <g key={p.id} transform={`translate(${x(p.duration)} ${y(p.speed)})`}
      style={{cursor:"pointer"}} onClick={() => onSelect(p.id)}>
      <title>{title(p)}</title>
      <circle r="8" fill="transparent" />
      {p.id === active && <circle r="8" fill="var(--surface)" stroke={violet} strokeWidth="1.5" />}
      {p.shifted ? <path d="M 0 -4.5 L 4.5 0 L 0 4.5 L -4.5 0 Z" fill="var(--surface)" stroke={violet} strokeWidth="2"/>
        : <circle r="3.4" fill={violet} stroke="var(--surface)" strokeWidth=".8" />}
    </g>)}
  </g>;
}

export function RegressionPointControls({points,active,sport,shown,onToggle,onSelect}: {
  points: RegressionPoint[]; active?: RegressionPoint; sport:string; shown:boolean;
  onToggle: (value:boolean) => void; onSelect: (id:string) => void;
}) {
  return <div className="speed-curve-readout" aria-label="Входни точки на регресията">
    <label style={{display:"flex",alignItems:"center"}}><input type="checkbox" style={{width:"auto"}} checked={shown} onChange={e=>onToggle(e.target.checked)}/>
      {" "}Точки от регресията ({points.length})
    </label>
    {shown && <>
      <small><span style={{color:violet}} aria-hidden="true">●</span> Измерена отсечка{points.some(p=>p.shifted)&&<>
        {" · "}<span style={{color:violet}} aria-hidden="true">◇</span> С оценен резерв</>}</small>
      <label>Избери отсечка <select style={{minWidth:0,maxWidth:"100%"}} value={active?.id ?? ""} onChange={e=>onSelect(e.target.value)}>
        <option value="">Докосни точка или избери от списъка</option>
        {points.map(p=><option key={p.id} value={p.id}>{title(p)}</option>)}
      </select></label>
      {active && <div aria-live="polite">
        <strong>{active.day} · {active.name}</strong>
        <div>Измерено: {coords(active.measuredDuration,active.measuredSpeed)}</div>
        {active.shifted && <div>В регресията: {coords(active.duration,active.speed)} (резерв {active.reserve} сек.)</div>}
        {active.reserve === 0 && <div>Отчетен резерв: 0 сек.</div>}
        <Link href={`/speed?${new URLSearchParams({sport,activity_ref:active.activity})}#candidate-${encodeURIComponent(active.activity)}`}>Към отсечките от активността</Link>
      </div>}
    </>}
  </div>;
}

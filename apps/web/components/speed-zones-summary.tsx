"use client";
import {fetchPrepared} from "../lib/prepared-view";
import { isRawMovingSpeed, type SpeedRole } from "../lib/speed-basis";
import { speedRangeText, speedText, speedUnitLabel } from "../lib/speed-format";
import { useRunningSpeedUnit } from "./running-speed-unit";
import { durationHms } from "../lib/duration-format";
import {useEffect,useRef,useState} from "react";
import type {SpeedZoneProfile,StandardizedCS} from "../lib/models";
import {isRecord} from "../lib/training-status";
import {componentColor} from "../lib/training-visuals";

const n=(v:number)=>v.toLocaleString("bg-BG",{maximumFractionDigits:2});
export function StandardizedCriticalSpeed({value,speedRole}:{value?:StandardizedCS;speedRole?:SpeedRole}) {
  if(value?.speed_kmh==null||speedRole==="RAW_MOVING_SPEED")return null;
  return <div className="speed-curve-readout"><p><strong>CS по 3 и 12 мин: {n(value.speed_kmh)} км/ч</strong> · оценка от индивидуалната крива.</p>
    <p>{value.points.map(p=>`${durationHms(p.duration_s/60)}: ${n(p.speed_kmh)} км/ч`).join(" · ")}. {value.uses_extrapolation?"Използвана е и екстраполация извън реалните тестове.":"Стойностите са в диапазона на реалните тестове."}</p>
    <p>Реалните тестове остават опорите на кривата. Ограничението 5% описва продължението ѝ; не е оценка на грешката на CS.</p></div>;
}
export function SpeedZonesSummary({profile,sport,generation,revision,speedRole,hrSource,selectedSpeed}:{selectedSpeed?:number;hrSource?:"MANUAL"|"AUTOMATIC_HRMAX";profile?:SpeedZoneProfile;speedRole?:SpeedRole;sport:string;generation?:string|null;revision?:number|null}) {
  const unit = useRunningSpeedUnit();
  const rawSpeed=isRawMovingSpeed({speed_role:speedRole??profile?.speed_role});
  const [history,setHistory]=useState<Record<string,unknown>|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const request=useRef<AbortController|null>(null);
  useEffect(()=>()=>request.current?.abort(),[]);
  if(profile?.status!=="AVAILABLE")return null;
  const bounds=profile.hr_policy?.sport_zone_bounds_bpm;
  async function read() {
    request.current?.abort();
    const controller=new AbortController();request.current=controller;
    setBusy(true);setError("");
    try {
      const r=await fetchPrepared(`/api/athlete/models/speed-history?${new URLSearchParams({sport})}`,{signal:controller.signal});
      const data:unknown=await r.json();
      if(!r.ok||!isRecord(data)||data.status!=="AVAILABLE"||!Array.isArray(data.zones))throw new Error("Историята не е достъпна или моделът е обновен. Опитай отново.");
      if(data.source_generation_id!==generation||data.source_revision!==revision)throw new Error("Моделът е обновен. Презареди страницата, за да сравним историята с текущите зони.");
      setHistory(data);
    }catch(e){if(!controller.signal.aborted)setError(e instanceof Error?e.message:"Историята не е достъпна.");}
    finally{setBusy(false);}
  }
  const totals=Array.isArray(history?.zones)?history.zones.filter(isRecord):[];
  // Shared boundaries belong to the higher zone, as in speed-based load accounting.
  const selectedZone = selectedSpeed && profile.zones.length === 5
    ? (profile.zones.slice(0, 4).find(z => z.high_kmh != null && selectedSpeed < z.high_kmh) ?? profile.zones[4]).zone
    : undefined;
  return <section className="history-section"><h2>{bounds?"Зони по пулс и скорост":"Скоростни зони"}</h2>    <div className="activity-table-wrap"><table><thead><tr><th>Зона</th>{bounds&&<th>Пулс, уд./мин</th>}<th>{speedUnitLabel(unit, sport)}</th>{history&&<th>Време за 40 дни</th>}</tr></thead><tbody>{profile.zones.map((z,i)=>{const total=totals.find(r=>r.zone===z.zone);return <tr key={z.zone} aria-current={selectedZone===z.zone ? "true" : undefined}><th scope="row" style={{color:componentColor(z.zone)}}>{z.zone}</th>{bounds&&<td>{n(bounds[i])}–{n(bounds[i+1])}</td>}<td>{z.high_kmh==null?`${unit === "pace" && sport === "Run" ? "по-бързо от" : "над"} ${speedText(z.low_kmh, unit, sport)}`:speedRangeText([z.low_kmh,z.high_kmh], unit, sport)}</td>{history&&<td>{typeof total?.minutes==="number"?durationHms(total.minutes):"—"}</td>}</tr>;})}</tbody></table></div>
    {selectedZone && <p>Зона при избраната скорост за дозиране: <strong>{selectedZone}</strong>.</p>}
    <details className="speed-method-note"><summary>Как са определени зоните?</summary><p>{rawSpeed?"Начални моделни зони по скоростта в движение, без корекция за релефа. Прогнозният праг е временна V50 опора; останалите граници следват мащабираната нормативна форма. Надежден тест или валиден индивидуален индекс заменя тази оценка.":"Скорости, приравнени към равен терен. Пулсовите граници се преобразуват в скорост чрез нормативната таблица и работната критична скорост за спорта."}</p>
    {profile.cs_kmh!=null&&<p>Работната критична скорост е {speedText(profile.cs_kmh, unit, sport)}. 90% от референтния максимален пулс съответстват на 100% от CS. {hrSource==="MANUAL"?"Пулсовите граници са въведени в профила.":hrSource==="AUTOMATIC_HRMAX"?"Пулсовите граници са изчислени по максималния пулс.":""}</p>}
    <ul>{profile.zones.map(z=><li key={z.zone}>{z.zone} · {z.source==="NORMATIVE_HRMAX_CS"?"Нормативен % от CS":z.source==="V10_BOUNDARY"?"Скорост за 10 секунди":z.source==="INITIAL_HEURISTIC_V50_REFERENCE_SCALE"?"Начална оценка · V50 и нормативна форма":z.source==="PAIRED_INDEX"?"Индивидуален индекс":"Оценка от кривата"}</li>)}</ul></details>
    <button type="button" className="action-button secondary" disabled={busy} onClick={read}>{busy?"Зареждане…":history?"Обнови скоростната история":"Покажи времето по скоростни зони · 40 дни"}</button>
    <div role="status">{error&&<p>{error}</p>}{history&&<p>{rawSpeed?"Класифицирани по началните зони и скоростта в движение:":"Класифицирани по надеждна скорост:"} {durationHms(Number(history.classified_minutes))}. Това е отделен отчет за външната работа; не се добавя повторно към пулсовото натоварване.</p>}</div></section>;
}

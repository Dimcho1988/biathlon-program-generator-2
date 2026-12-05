"use client";
import {fetchPrepared} from "../lib/prepared-view";
import { useChartLayout } from "./chart-layout";
import Link from "next/link";
import {useEffect, useState, type FormEvent, type MouseEvent} from "react";
import {useRouter} from "next/navigation";
import {saveModel, type SpeedModel} from "../lib/models";
import {clockTime, parseClock, parseSpeedPreview, speedNumber as n, testActivities, testModeLabel, type SpeedPreview, type SpeedTestMode} from "../lib/speed-tests";

export function SpeedTestEditor({model, canEdit, activityRef, previewEnabled=true}:{model:SpeedModel;canEdit:boolean;activityRef?:string;previewEnabled?:boolean}) {
  const [search,setSearch]=useState("");
  const [selected,setSelected]=useState(model.activities.some(a=>a.activity_ref===activityRef&&a.sport===model.sport)?activityRef!:"");
  const options=testActivities(model.activities,model.sport,search);
  const chosen=model.activities.find(a=>a.activity_ref===selected);
  return <div className="speed-test-editor">
    <h3>1. Избери активност</h3>
    <p>Само {model.sport} · последните 90 дни · най-новите са първи. Можеш да започнеш и от страницата на конкретна активност.</p>
    <div className="model-controls"><label>Търси по име или дата<input type="search" value={search} onChange={e=>setSearch(e.target.value)} placeholder="Напр. 2026-09-10"/></label>
      <label className="speed-activity-choice">Активност<select value={selected} onChange={e=>setSelected(e.target.value)}>
        <option value="">Избери активност за преглед</option>
        {chosen&&!options.some(a=>a.activity_ref===selected)&&<option value={selected}>{chosen.day} · {chosen.name}</option>}
        {options.map(a=><option value={a.activity_ref} key={a.activity_ref}>{a.day} · {a.name}{a.elapsed_s?` · ${clockTime(a.elapsed_s)}`:""}</option>)}
      </select></label></div>
    {!options.length&&<p role="status">Няма активности, които съвпадат с търсенето за {model.sport}.</p>}
    {previewEnabled&&selected&&<SpeedSegmentEditor key={selected} activityRef={selected} model={model} canEdit={canEdit}/>}
  </div>;
}

function SpeedSegmentEditor({activityRef,model,canEdit}:{activityRef:string;model:SpeedModel;canEdit:boolean}) {
  const {ref,width,height,left,right,top,bottom,plotWidth,plotHeight,compact} = useChartLayout(52);
  const router=useRouter();
  const [preview,setPreview]=useState<SpeedPreview|null>(null);
  const [mode,setMode]=useState<SpeedTestMode>("STRICT");
  const exploratory=mode==="EXPLORATORY";
  const [request,setRequest]=useState<{start?:number;duration?:number;attempt:number;mode:SpeedTestMode}>({attempt:0,mode:"STRICT"});
  const [loading,setLoading]=useState(true),[error,setError]=useState("");
  const [startText,setStartText]=useState("0:00"),[endText,setEndText]=useState("");
  const [handle,setHandle]=useState<"start"|"end">("start");
  const [maximal,setMaximal]=useState(false),[comparable,setComparable]=useState(false),[useCS,setUseCS]=useState(false);
  const [saving,setSaving]=useState(false),[saveError,setSaveError]=useState("");
  const [saved,setSaved]=useState<{revision:number;start:number;duration:number}|null>(null);
  const arrived=saved&&model.tests.some(t=>t.payload.activity_ref===activityRef&&t.payload.start_s===saved.start&&t.payload.duration_s===saved.duration&&t.revision>=saved.revision);
  const waiting=Boolean(saved&&!arrived),busy=saving||waiting;
  const start=parseClock(startText),end=parseClock(endText),duration=start!==null&&end!==null?end-start:null;
  const valid=start!==null&&start<=172800&&end!==null&&duration!==null&&duration>=11&&duration<=43516&&Boolean(preview&&end<=preview.elapsed_s);
  const selection=preview?.selection;
  const fresh=Boolean(valid&&selection&&selection.start_s===start&&selection.duration_s===duration&&(selection.test_mode??"STRICT")===mode);
  const ready=fresh&&selection?.eligible&&!loading&&!error;

  useEffect(()=>{
    const controller=new AbortController();
    const params=new URLSearchParams({activity_ref:activityRef,test_mode:request.mode});
    if(request.start!==undefined&&request.duration!==undefined){params.set("start_s",String(request.start));params.set("duration_s",String(request.duration));}
    fetchPrepared(`/api/athlete/models/speed-preview?${params}`,{cache:"no-store",signal:controller.signal})
      .then(async response=>{const body=await response.json();if(!response.ok)throw new Error(body.error||"Прегледът не е достъпен.");return parseSpeedPreview(body);})
      .then(data=>{if(controller.signal.aborted)return;setPreview(data);setEndText(old=>old||clockTime(Math.min(720,data.elapsed_s)));})
      .catch(e=>{if(!controller.signal.aborted)setError(e instanceof Error?e.message:"Прегледът не е достъпен.");})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return ()=>controller.abort();
  },[activityRef,request]);

  function bounds(which:"start"|"end",text:string) {
    if(which==="start")setStartText(text);else setEndText(text);
    setMaximal(false);setComparable(false);setSaveError("");setSaved(null);
  }
  function check() {
    if(!valid||start===null||duration===null)return;
    setLoading(true);setError("");setSaveError("");setSaved(null);
    setRequest(old=>({start,duration,attempt:old.attempt+1,mode}));
  }
  function changeMode(next:SpeedTestMode) {
    setMode(next);setMaximal(false);setComparable(false);setUseCS(false);setSaved(null);setSaveError("");
    setLoading(true);setError("");
    setRequest(old=>({...(valid&&start!==null&&duration!==null?{start,duration}:{}),attempt:old.attempt+1,mode:next}));
  }
  async function save(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if(!ready||!preview?.source_run_key||start===null||duration===null||!maximal||!comparable)return;
    const form=new FormData(event.currentTarget);
    const previous=model.tests.find(t=>t.payload.activity_ref===activityRef&&t.payload.start_s===start&&t.payload.duration_s===duration);
    setSaving(true);setSaveError("");setSaved(null);
    try {
      const result=await saveModel("speed-test",{activity_ref:activityRef,start_s:start,duration_s:duration,test_mode:mode,maximal:!exploratory&&maximal,exploratory_confirmed:exploratory&&maximal,comparable,
        enabled:true,use_for_cs:!exploratory&&useCS&&duration>=120&&duration<=1200,conditions:String(form.get("conditions")).trim(),
        expected_revision:previous?.revision||0,expected_source_run_key:preview.source_run_key});
      setSaved({revision:result.revision,start,duration});router.refresh();
    } catch(e){setSaveError(e instanceof Error?e.message:"Записването не завърши.");}
    finally{setSaving(false);}
  }

  const vmax=Math.max(5,Math.ceil(Math.max(0,...(preview?.series.map(p=>p.speed_kmh||0)||[]))/5)*5);
  const x=(t:number)=>left+plotWidth*t/(preview?.elapsed_s||1),y=(v:number)=>bottom-plotHeight*v/vmax;
  const curve=preview?.series.map((p,i)=>p.speed_kmh===null?"":`${i&&preview.series[i-1].speed_kmh!==null?"L":"M"}${x(p.elapsed_s)},${y(p.speed_kmh)}`).join(" ");
  function pick(event:MouseEvent<SVGSVGElement>){
    if(!preview||busy)return;
    const box=event.currentTarget.getBoundingClientRect();
    const seconds=Math.round(Math.max(0,Math.min(1,((event.clientX-box.left)*width/box.width-left)/plotWidth))*preview.elapsed_s);
    bounds(handle,clockTime(seconds));
  }

  return <div className="speed-segment-editor" aria-busy={loading||busy}>
    <p><Link href={`/activities/${activityRef}`}>Отвори цялата активност</Link></p>
    {error&&<p role="alert">{error}</p>}
    {loading&&<p role="status">Проверяваме подробните данни за скоростта…</p>}
    {!preview&&error&&<button type="button" className="action-button secondary" onClick={()=>{setLoading(true);setError("");setRequest(r=>({...r,attempt:r.attempt+1}));}}>Опитай отново</button>}
    {preview&&<>
      <h3>2. Избери участък и режим</h3>
      <p>Запис: {clockTime(preview.elapsed_s)} · време от началото, включително паузите. Изключи загряването и разпускането.</p>
      <div className="model-controls"><label>Режим на теста<select value={mode} disabled={busy||loading} onChange={e=>changeMode(e.target.value as SpeedTestMode)}><option value="STRICT">{testModeLabel("STRICT")}</option><option value="EXPLORATORY">{testModeLabel("EXPLORATORY")}</option></select></label></div>
      {exploratory&&<div className="speed-onboarding"><strong>Наблюдение от комплексна тренировка</strong><p>Нужни са поне 70% подходящи скоростни данни. Запазваме пълната продължителност на участъка, включително паузите; средната Vflat скорост е само от включените проби. Записът остава наблюдение. Той не калибрира максималната крива и не участва в критичната скорост.</p></div>}
      {preview.status==="READY"&&preview.uses_legacy_samples&&<p>За този запис е наличен по-стар анализ. Ако покритието не достига, обнови анализите от <Link href="/">началния екран</Link> и провери отново.</p>}
      {preview.status==="ANALYSIS_REQUIRED"?<p role="alert">Липсват подробни данни за скоростта. Отвори <Link href="/">началния екран</Link> → „Обнови данните“ и обнови анализите на активностите.</p>:preview.status==="OUTSIDE_TEST_WINDOW"?<p role="alert">Тази активност е извън последните 90 дни. Избери по-скорошен тест.</p>:<>
        <div className="model-controls" role="group" aria-label="Избор върху графиката"><button type="button" className="action-button secondary" aria-pressed={handle==="start"} disabled={busy} onClick={()=>setHandle("start")}>Постави начало</button><button type="button" className="action-button secondary" aria-pressed={handle==="end"} disabled={busy} onClick={()=>setHandle("end")}>Постави край</button><span>Натисни върху графиката или използвай полетата и плъзгачите.</span></div>
        <figure className="history-chart speed-segment-chart"><div className="chart-frame" ref={ref}><svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Скорост на активността и избран тестов участък" onClick={pick}>
          {[0,.5,1].map(f=><g key={f}><line x1={left} x2={right} y1={y(vmax*f)} y2={y(vmax*f)} stroke="currentColor" opacity=".12"/><text x={left-8} y={y(vmax*f)+4} textAnchor="end" fill="currentColor" fontSize="12">{n(vmax*f)}</text></g>)}
          {preview.series.filter(p=>p.eligible_fraction<.98).map(p=><rect key={p.elapsed_s} x={Math.max(left,x(p.elapsed_s)-plotWidth/preview.series.length/2)} y={top} width={plotWidth/preview.series.length} height={plotHeight} fill="currentColor" opacity=".09"/>)}
          {start!==null&&end!==null&&end>start&&<rect x={x(Math.min(start,preview.elapsed_s))} y={top} width={Math.max(0,x(Math.min(end,preview.elapsed_s))-x(Math.min(start,preview.elapsed_s)))} height={plotHeight} fill="var(--accent)" opacity=".16"/>}
          <path d={curve} fill="none" stroke="var(--accent)" strokeWidth="2"/>
          {start!==null&&start<=preview.elapsed_s&&<line x1={x(start)} x2={x(start)} y1={top} y2={bottom} stroke="var(--accent)" strokeWidth="2"/>}
          {end!==null&&end<=preview.elapsed_s&&<line x1={x(end)} x2={x(end)} y1={top} y2={bottom} stroke="var(--accent)" strokeWidth="2"/>}
          {(compact ? [0,.5,1] : [0,.25,.5,.75,1]).map(f=><text key={f} x={x(preview.elapsed_s*f)} y={bottom+24} textAnchor={f===0?"start":f===1?"end":"middle"} fill="currentColor" fontSize="12">{clockTime(preview.elapsed_s*f)}</text>)}
          <text x={left} y="18" fill="currentColor" fontSize="12">Vflat · км/ч</text>
        </svg></div><figcaption>Оцветеният участък е твоят избор. Сивите ивици показват непълно покритие или изключени данни. Изчислението използва подробния запис.</figcaption></figure>
        <div className="model-controls"><label>Начало, ч:мм:сс<input value={startText} disabled={busy} onChange={e=>bounds("start",e.target.value)} placeholder="0:00:00" aria-describedby="speed-time-format"/></label><label>Край, ч:мм:сс<input value={endText} disabled={busy} onChange={e=>bounds("end",e.target.value)} placeholder="0:12:00" aria-describedby="speed-time-format"/></label><strong>Участък: {duration!==null&&duration>0?clockTime(duration):"—"}</strong></div>
        <p id="speed-time-format" className="muted-copy">Например 0:12:30 означава 12 минути и 30 секунди. Допуска се и мин:сек.</p>
        <div className="speed-range-controls"><label>Начало на участъка<input type="range" min="0" max={preview.elapsed_s} step="1" value={Math.min(start??0,preview.elapsed_s)} disabled={busy} onChange={e=>bounds("start",clockTime(Number(e.target.value)))}/></label><label>Край на участъка<input type="range" min="0" max={preview.elapsed_s} step="1" value={Math.min(end??0,preview.elapsed_s)} disabled={busy} onChange={e=>bounds("end",clockTime(Number(e.target.value)))}/></label></div>
        {!valid&&<p role="alert">Задай начало и край в рамките на записа. Продължителността трябва да е от 0:00:11 до 12:05:16.</p>}
        <button type="button" className="action-button secondary" disabled={!valid||loading||busy} onClick={check}>Провери участъка без запис</button>
        {selection&&!fresh&&<p role="status">Участъкът или режимът е променен. Нужна е нова проверка преди запис.</p>}
        {fresh&&selection&&<section className="speed-selection-result" aria-label="Проверка на избрания участък">
          <h3>3. Провери резултата</h3><dl className="model-prediction"><div><dt>Продължителност</dt><dd>{clockTime(selection.duration_s)}</dd></div><div><dt>Подходящи данни · праг {selection.minimum_coverage_percent??98}%</dt><dd>{n(selection.coverage_percent)}%</dd></div><div><dt>Средна Vflat скорост</dt><dd>{selection.speed_kmh===null?"—":`${n(selection.speed_kmh)} км/ч`}</dd></div><div><dt>{exploratory?"Дистанция за целия участък · оценка":"Еквивалентна дистанция"}</dt><dd>{selection.distance_m===null?"—":`${n(selection.distance_m/1000)} км`}</dd></div></dl>
          {selection.eligible?<p>{exploratory?"Покритието е достатъчно за запис като наблюдение. Това не го прави максимален тест.":"Покритието е достатъчно. Само ти можеш да потвърдиш дали това е било максимално усилие и при какви условия."}</p>:<p role="alert">{selection.status==="OUTSIDE_ACTIVITY"?"Краят е извън наличния скоростен запис. Измести го навътре в графиката.":`Не достигат необходимите ${selection.minimum_coverage_percent??98}% подходящи данни. Избери участък с по-добро покритие.`}</p>}
          {exploratory&&selection.measured_duration_s!==undefined&&<p>Използвано време: <strong>{clockTime(selection.measured_duration_s)}</strong> от {clockTime(selection.duration_s)} · Vflat дистанция по включените проби: <strong>{n((selection.measured_distance_m??0)/1000)} км</strong>. Оценката за целия участък пренася средната скорост и върху изключеното време.</p>}
          {(exploratory||!selection.eligible)&&<p>Спускане под −3%: {clockTime(selection.excluded_seconds.downhill)} · други изключени данни: {clockTime(selection.excluded_seconds.invalid)} · липсващ запис или паузи: {clockTime(selection.excluded_seconds.missing_or_paused)}.</p>}
          {!exploratory&&!selection.eligible&&selection.status==="INSUFFICIENT_COVERAGE"&&selection.coverage_percent>=70&&<button type="button" className="action-button secondary" disabled={loading||busy} onClick={()=>changeMode("EXPLORATORY")}>Пробвай с праг 70%</button>}
          <p className="muted-copy">Прегледът не записва тест и не променя индивидуалната крива.</p>
        </section>}
        {canEdit&&<form onSubmit={save} className="model-test-form"><fieldset disabled={!ready||busy}>
          <legend>{exploratory?"Потвърди наблюдението":"Потвърди максималния тест"}</legend>
          <label>Условия и съпоставимост<input name="conditions" minLength={3} maxLength={400} required placeholder="Напр. същите ролки и техника, сух асфалт, без спирания"/></label>
          <label><input type="checkbox" checked={maximal} onChange={e=>setMaximal(e.target.checked)} required/> {exploratory?"Запази този комплексен участък като наблюдение":"Това е максимално непрекъснато усилие"}</label>
          <label><input type="checkbox" checked={comparable} onChange={e=>setComparable(e.target.checked)} required/> Условията са съпоставими с другите тестове; при първи тест ги описах по-горе</label>
          <label><input type="checkbox" checked={!exploratory&&useCS&&Boolean(duration&&duration>=120&&duration<=1200)} disabled={exploratory||!duration||duration<120||duration>1200} onChange={e=>setUseCS(e.target.checked)}/> {exploratory?"Критична скорост · недостъпна за пробни записи":"Използвай и за критична скорост · само от 2 до 20 минути"}</label>
        </fieldset><button className="action-button" disabled={!ready||!maximal||!comparable||busy||!preview.source_run_key}>{saving?"Записваме…":waiting?"Обновяваме кривата…":exploratory?"Запази наблюдението":"Запази теста и обнови кривата"}</button></form>}
      </>}
    </>}
    {saveError&&<p role="alert">{saveError}</p>}
    {saved&&<p role="status">{arrived?"Тестът е запазен и моделът е обновен.":"Тестът е запазен. Изчакваме обновяването на модела."}</p>}
    {waiting&&<button className="action-button secondary" type="button" onClick={()=>router.refresh()}>Обнови модела</button>}
  </div>;
}

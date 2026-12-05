"use client";
import { isRawMovingSpeed, RAW_SPEED_NOTE } from "../lib/speed-basis";
import { PreferredSpeed } from "./running-speed-unit";
import { durationHms } from "../lib/duration-format";
import {SpeedZonesSummary,StandardizedCriticalSpeed} from "./speed-zones-summary";
import {SpeedLoadSummary} from "./speed-load-summary";
import Link from "next/link";
import {useEffect, useRef, useState} from "react";
import {useRouter} from "next/navigation";
import {saveModel,type SpeedModel,type SpeedTest,type Prediction,type AccountingPrediction,type InitialThresholdEstimate} from "../lib/models";
import {HrSpeedZones} from "./hr-speed-zones";
import {SpeedCandidateList} from "./speed-candidate-list";
import {RegressionMarkers, RegressionPointControls, regressionPoints} from "./speed-regression-points";
import {SpeedTestEditor} from "./speed-test-editor";
import {clockTime,manualClockTime,manualTestPayload} from "../lib/speed-tests";
import {ManualSpeedTestEditor} from "./manual-speed-test";
import { useChartLayout } from "./chart-layout";
import { chartTicks, spacedChartTicks } from "../lib/chart-geometry";
import {dosingAtDuration} from "../lib/dosing-at-duration";
import {AthleteFunctionalProfile} from "./athlete-functional-profile";
const n=(v:number)=>new Intl.NumberFormat("bg-BG",{maximumFractionDigits:2}).format(v);
const time=clockTime;
const evidenceLabels={TRAINING_ESTIMATE:"Оценка от тренировъчни отсечки",MEASURED:"Реален максимален тест",INTERPOLATED:"Оценка между реалните тестове",EXTRAPOLATED:"Прогноза извън реалните тестове",ESTIMATED:"Предварителна оценка",INITIAL_HEURISTIC_ESTIMATE:"Начална моделна оценка · без индивидуален тест"};
export function InitialThresholdPanel({value}:{value?:InitialThresholdEstimate}){
  if(!value||value.use_status==="SUPERSEDED")return null;
  const available=value.status==="AVAILABLE"&&value.v_threshold_estimated_kmh!==null&&value.inputs;
  return <section className="history-section" aria-label="Начална прагова оценка"><h2>Начална прагова оценка</h2>
    {available?<><p>Оценена прагова скорост: <strong>{n(value.v_threshold_estimated_kmh!)} км/ч</strong>.</p>
      <p>Средна скорост {n(value.inputs!.v)} км/ч · общ седмичен обем {n(value.inputs!.H)} ч · стаж {n(value.inputs!.S)} г. · {value.window?.days} пълни дни.</p>
      <p>{value.used_for_zones?"Начална моделна оценка по скоростта в движение, без корекция за релефа. Приемаме прага за временна V50 опора и мащабираме нормативната крива за началните скоростни зони. Коефициентите и това приближение предстои да бъдат валидирани.":"Моделна оценка по реалната скорост, без корекция за релефа. Засега служи като ориентир за прага; скоростните зони изискват допълнителни индивидуални опори."}</p></>:
      <p>{value.reason==="TRAINING_YEARS_REQUIRED"?"Добави тренировъчния стаж в профила за планиране, за да получиш начална оценка.":
        ["INSUFFICIENT_HISTORY","INCOMPLETE_HISTORY_COVERAGE"].includes(value.reason??"")?"Нужни са поне 7 последователни пълни дни заредена история, включително почивните.":
        "За началната оценка са нужни надеждни данни за продължителност, дистанция и време в движение за избрания спорт."}</p>}
    </section>;
}
function evidenceLabel(point:Prediction|AccountingPrediction,model:SpeedModel){
  if(model.status==="INITIAL_HEURISTIC")return "Начална моделна оценка · без индивидуален тест";
  if(point.evidence==="ACCOUNTING_PROFILE_ESTIMATE")return "Зонална оценка; времевият капацитет е извън обхвата на кривата.";
  if(point.evidence)return evidenceLabels[point.evidence];
  if(model.status==="PRELIMINARY")return evidenceLabels.ESTIMATED;
  const window=model.curve_metadata?.measured_window_s;
  return window?(point.duration_s<window[0]||point.duration_s>window[1]?evidenceLabels.EXTRAPOLATED:evidenceLabels.INTERPOLATED):null;
}

export function SpeedModelPanel({model,canEdit,canReport=false,activityRef,reserveNotice=false,predictionInput="minutes",predictionValue="3",cacheScope}:{model:SpeedModel;cacheScope?:string;canEdit:boolean;canReport?:boolean;activityRef?:string;reserveNotice?:boolean;predictionInput?:string;predictionValue?:string}){
  const router=useRouter();
  const rawSpeed=isRawMovingSpeed(model);
  const heuristic=model.status==="INITIAL_HEURISTIC";
  const staleBands=model.index_freshness?.excluded_bands??[];
  const lastExcludedIndexDate=staleBands.map(zone=>model.index_freshness?.bands[zone]?.last_activity_date).filter((day):day is string=>Boolean(day)).sort().at(-1);
  const exploratory=model.tests.some(t=>model.active_test_keys.includes(t.entry_key)&&t.payload.test_mode==="EXPLORATORY");
  const [testSource,setTestSource]=useState<"ACTIVITY"|"MANUAL">("ACTIVITY");
  const directTest = Boolean(activityRef && !reserveNotice && !model.candidate_activities?.some(g=>g.activity_ref===activityRef));
  const testsSection = useRef<HTMLDetailsElement>(null);
  const [testEditorOpened, setTestEditorOpened] = useState(directTest);
  useEffect(() => {
    const revealLinkedTests = () => {
      if (window.location.hash === "#speed-tests" && testsSection.current) {
        testsSection.current.open = true;
        setTestEditorOpened(true);
      }
    };
    revealLinkedTests();
    window.addEventListener("hashchange", revealLinkedTests);
    return () => window.removeEventListener("hashchange", revealLinkedTests);
  }, []);
  const [editing,setEditing]=useState<SpeedTest|undefined>();
  const {ref,width,height,left,right,top,bottom,plotWidth,plotHeight} = useChartLayout(52);
  const [manualKey,setManualKey]=useState(0);
  const [busy,setBusy]=useState(false),[message,setMessage]=useState("");
  const [input,setInput]=useState(predictionInput),[value,setValue]=useState(predictionValue);
  const [cursor,setCursor]=useState(60);
  const [showRegression,setShowRegression]=useState(true);
  const [regressionKey,setRegressionKey]=useState("");
  const [pending,setPending]=useState<{key:string;revision:number}|null>(null);
  const arrived=pending&&model.tests.some(t=>t.entry_key===pending.key&&t.revision>=pending.revision);
  const waiting=Boolean(pending&&!arrived);
  const points=model.curve_metadata?.absolute_speed_available===false||model.status==="UNAVAILABLE"||model.status==="CONFLICTING_TESTS"?[]:model.points;
  const sample=points[Math.min(cursor,points.length-1)];
  const first=points[0],last=points.at(-1);
  const hrUnavailable=input==="hr"&&!model.hr_model;
  const canPredict=points.length>1&&(model.status==="CALIBRATED"||model.status==="PRELIMINARY"||heuristic)&&!hrUnavailable;
  const limits=input==="hr"?(model.hr_model?.hr_range_bpm??[undefined,undefined]):!first||!last?[undefined,undefined]:input==="minutes"?[first.duration_s/60,last.duration_s/60]:input==="km"?[first.distance_m/1000,last.distance_m/1000]:[last.speed_kmh,first.speed_kmh];
  const measuredWindow=model.curve_metadata?.measured_window_s;
  const curveLabel=heuristic?"Начална моделна крива":exploratory?"Пробна крива":model.status==="CALIBRATED"?"Индивидуална крива":model.status==="PRELIMINARY"?"Предварителна индивидуална крива":model.status==="CONFLICTING_TESTS"?"Нужен е преглед на тестовете":model.status==="UNAVAILABLE"?"Все още няма индивидуална скоростна оценка":"Референтна крива";
  const lo=Math.log(model.points[0]?.duration_s||10.8),hi=Math.log(model.points.at(-1)?.duration_s||43516);
  const samples=sample?regressionPoints(model).filter(p=>Math.log(p.duration)>=lo&&Math.log(p.duration)<=hi):[];
  const activeRegression=samples.find(p=>p.id===regressionKey);
  const tails=model.training_adjustment?.extrapolation;
  const boundedShort=tails?.short === "BOUNDED_LOG_EXTRAPOLATION", boundedLong=tails?.long === "BOUNDED_LOG_EXTRAPOLATION";
  const dosingPoints = model.dosing_model?.status === "AVAILABLE" ? model.dosing_model.points : [];
  const dose = sample && dosingAtDuration(dosingPoints, sample.duration_s);
  const activeTests = model.tests.filter(test => model.active_test_keys.includes(test.entry_key));
  const highest = Math.max(1, ...points.map(p => p.speed_kmh), ...samples.map(p => p.speed),
    ...dosingPoints.map(p => p.speed_kmh), ...activeTests.map(t => t.payload.speed_kmh));
  const [showBase, setShowBase] = useState(false);
  const vmax=Math.ceil((samples.length ? highest + .25 : highest)/5)*5;
  const x=(t:number)=>left+plotWidth*(Math.log(t)-lo)/Math.max(.001,hi-lo),y=(v:number)=>bottom-plotHeight*v/vmax;
  async function toggle(t:SpeedTest){
    setBusy(true);setMessage("");setPending(null);
    const p=t.payload;
    try{const result=p.source==="MANUAL"?await saveModel("speed-test-manual",manualTestPayload(t,!p.enabled)):await saveModel("speed-test",{activity_ref:p.activity_ref,start_s:p.start_s,duration_s:p.duration_s,...(p.source==="CANDIDATE"?{candidate_end_s:p.candidate_end_s,expected_source_run_key:p.source_run_key}:{}),maximal:p.maximal,test_mode:p.test_mode??"STRICT",exploratory_confirmed:p.test_mode==="EXPLORATORY",comparable:true,enabled:!p.enabled,use_for_cs:p.use_for_cs,conditions:p.conditions,expected_revision:t.revision});setPending({key:t.entry_key,revision:result.revision});router.refresh();}
    catch(e){setMessage(e instanceof Error?e.message:"Неуспешен запис.");}finally{setBusy(false);}
  }
  return <>
    <section className="history-section"><form method="get" className="model-controls"><label>Спорт<select name="sport" defaultValue={model.sport}>{[...new Set([model.sport,...model.sports])].map(s=><option key={s}>{s}</option>)}</select></label><button className="action-button secondary">Покажи</button></form>
      <p className="speed-model-status"><strong>{curveLabel}</strong>{model.active_test_count===1?(exploratory?" · 1 активна контролна точка":" · 1 активен максимален тест"):model.active_test_count>0?` · ${model.active_test_count} активни ${exploratory?"контролни точки":"максимални теста"}`:""}</p>
      {!!model.sport_hr_policy?.offset_bpm&&<p>Зоните и целевият пулс за колело са със 7 уд./мин по-ниски. За индекса прибавяме 7 към измерения пулс, без да променяме записа. {rawSpeed?"Текущата начална оценка използва скоростта в движение без корекция за релефа.":"Използва се собствен модел за приравняване на скоростта към равен терен."}</p>}
      {(model.status==="REFERENCE_ONLY"||model.status==="UNAVAILABLE")&&<div className="speed-onboarding"><strong>За {model.sport} още няма достатъчна основа за индивидуална скорост.</strong><p>{model.status==="REFERENCE_ONLY"?"Кривата показва експертен пример. Индивидуалното изчисление се отключва след максимален тест или достатъчно валидни данни за връзката пулс–скорост.":"Историята и експертните времеви граници могат да насочват тренировъчната доза. За скоростта е нужен максимален тест или валидна връзка между пулса и скоростта."}</p><a className="action-button" href="#speed-tests">Добави тест за индивидуална крива</a></div>}
      {heuristic&&<div className="speed-onboarding"><strong>Начални зони от историята · предстои проверка с тест.</strong><p>{RAW_SPEED_NOTE} Нормативната форма е мащабирана към прогнозната V50; тя не доказва индивидуална форма или максимални възможности.</p><a href="#speed-tests">Добави максимален тест за по-надеждна оценка →</a></div>}
      {model.status==="PRELIMINARY"&&<div className="speed-onboarding"><strong>Ориентир, който предстои да проверим с тест.</strong><p>Кривата съчетава историята, експертните времеви граници и наличната връзка пулс–скорост. Тези оценки не са измерени максимални възможности.</p><a href="#speed-tests">Добави максимален тест за по-надеждна оценка →</a></div>}
      {exploratory&&<div className="speed-onboarding"><strong>Пробна калибрация</strong><p>В кривата участват записи от комплексни тренировки с по-ниско покритие. Прогнозата е за тестване на модела. Критичната скорост използва само стандартните максимални тестове.</p></div>}
      {(model.status==="CONFLICTING_TESTS"||model.warnings.includes("CONFLICTING_TESTS"))&&<p role="alert">Избраните тестове не позволяват съгласувана крива. {heuristic?"Показана е началната моделна оценка от историята, докато тестовете бъдат прегледани.":model.status==="PRELIMINARY"?"Използва се наличният валиден индивидуален индекс, докато тестовете бъдат прегледани.":"Индивидуалните прогнози са спрени."} <a href="#speed-tests">Провери времето, скоростта и условията на тестовете</a>; изключи несъпоставим запис или го коригирай.</p>}
      {model.warnings.includes("INCOMPARABLE_MODEL_VERSIONS")&&<p role="alert">Тестовете използват различни версии на Vflat. Изключете или преизчислете старите тестове, преди да ги сравнявате.</p>}
      {model.warnings.includes("INCOMPARABLE_INDEX_CONFIGURATION")&&<p role="status">Има несъпоставими резултати след промяна на настройките. Обновете активностите и при нужда запишете тестовете отново. Границите използват работната CS за спорта.</p>}
      {Boolean(model.index_admission?.refresh_required)&&<p role="status">Има активности за преизчисляване с актуалния модел. Отвори <Link href="/">началния екран</Link> → „Обнови данните“ и обнови анализите, за да участват техните индекси в предварителната крива.</p>}
      {staleBands.length>0&&<p role="status">Индексите за {staleBands.map(zone=>zone==="GENERAL"?"общата връзка":zone).join(", ")} са по-стари от {model.index_freshness!.max_age_days} дни и не участват в текущите граници.{lastExcludedIndexDate&&` Последно наблюдение за изключените индекси: ${lastExcludedIndexDate.split("-").reverse().join(".")}.`} За зоните се използва работната CS.</p>}
      {model.training_adjustment && <p>{samples.length} тренировъчни отсечки · {model.training_adjustment.days} тренировъчни дни през последните {model.training_adjustment.window_days} дни.</p>}
      {sample&&<figure className="history-chart"><div className="chart-frame" ref={ref}><svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={exploratory?"Пробна скорост според продължителността":"Средна максимална скорост според продължителността"}>
        {chartTicks(0,vmax,5).map(v=><g key={v}><line x1={left} x2={right} y1={y(v)} y2={y(v)} stroke="currentColor" opacity=".12"/><text x={left - 8} y={y(v)+4} textAnchor="end" fill="currentColor" fontSize="12">{n(v)}</text></g>)}
        {points.slice(1).map((p,i)=>{const previous=points[i];const estimated=p.evidence==="EXTRAPOLATED"||p.evidence==="ESTIMATED"||model.status==="PRELIMINARY"||heuristic||(measuredWindow&&(previous.duration_s<measuredWindow[0]||p.duration_s>measuredWindow[1]));return <line key={p.duration_s} x1={x(previous.duration_s)} y1={y(previous.speed_kmh)} x2={x(p.duration_s)} y2={y(p.speed_kmh)} stroke="var(--accent,#41b88c)" strokeWidth="3" strokeDasharray={estimated?"6 4":undefined}/>;})}
        {dosingPoints.length > 1 && <polyline data-curve="dosing" points={dosingPoints.filter(p => Math.log(p.duration_s) >= lo && Math.log(p.duration_s) <= hi).map(p => `${x(p.duration_s)},${y(p.speed_kmh)}`).join(" ")} fill="none" stroke="#a152d0" strokeWidth="3" strokeDasharray="9 3 2 3"/>}
        {showBase && model.training_adjustment&&<polyline points={points.filter(p=>p.base_speed_kmh!=null).map(p=>`${x(p.duration_s)},${y(p.base_speed_kmh!)}`).join(" ")} fill="none" stroke="currentColor" opacity=".65" strokeWidth="1.5" strokeDasharray="4 4"/>}
        {showRegression&&<RegressionMarkers points={samples} active={activeRegression?.id} x={x} y={y} onSelect={setRegressionKey}/>}
        {activeTests.map(t=><circle key={t.entry_key} cx={x(t.payload.duration_s)} cy={y(t.payload.speed_kmh)} r="5" fill="#ef9c45"><title>{`${t.payload.source==="MANUAL"?"Ръчен · ":t.payload.test_mode === "EXPLORATORY" ? "Пробен · " : ""}${t.payload.day} · ${manualClockTime(t.payload.duration_s)} · ${n(t.payload.speed_kmh)} км/ч`}</title></circle>)}
        {spacedChartTicks([60,180,720,3600,21600].filter(t=>Math.log(t)>=lo&&Math.log(t)<=hi),x,60).map(t=><text key={t} x={x(t)} y={bottom+24} textAnchor="middle" fill="currentColor" fontSize="12">{time(t)}</text>)}
        <line x1={x(sample.duration_s)} x2={x(sample.duration_s)} y1={top} y2={bottom} className="metric-cursor" />
        <circle cx={x(sample.duration_s)} cy={y(sample.speed_kmh)} r="4" fill="var(--surface)" stroke="var(--accent)" strokeWidth="2.5" />
        <text x={left} y="18" fill="currentColor" fontSize="12">{rawSpeed?"км/ч · скорост в движение":"км/ч · Vflat"}</text>
      </svg></div>
        <figcaption className="curve-legend">
          <span><b className="curve-key individual" aria-hidden="true"/> {model.training_adjustment ? "Регресионна крива" : curveLabel}</span>
          {dosingPoints.length > 1 && <span><b className="curve-key dosing" aria-hidden="true"/> За дозиране · 30/70</span>}
          {activeTests.length > 0 && <span><b className="test-key" aria-hidden="true"/> Тестова точка</span>}
        </figcaption>
        <div className="speed-curve-readout">
          <label>Продължителност · {time(sample.duration_s)}
            <input type="range" min="0" max={points.length-1} step="1" value={Math.min(cursor,points.length-1)} aria-valuetext={time(sample.duration_s)} onChange={e=>setCursor(Number(e.target.value))}/>
          </label>
          <strong>{model.training_adjustment ? "По регресията" : curveLabel} · <PreferredSpeed speed={sample.speed_kmh} sport={model.sport}/></strong>
          {dose ? <>
            <strong>За дозиране · <PreferredSpeed speed={dose.speed_kmh} sport={model.sport}/></strong>
            <span>30% от индекса ({n(dose.index_speed_kmh)} км/ч) + 70% от тестовата крива ({n(dose.test_speed_kmh)} км/ч). Разлика спрямо тестовата крива: {dose.speed_kmh >= dose.test_speed_kmh ? "+" : ""}{n(dose.speed_kmh - dose.test_speed_kmh)} км/ч.</span>
          </> : <span>{dosingPoints.length ? "Избраната продължителност е извън обхвата за дозиране 30/70." : "За дозиране 30/70 са нужни съпоставим индекс и максимален тест."}</span>}
        </div>
        {samples.length>0&&<RegressionPointControls points={samples} active={activeRegression} sport={model.sport} shown={showRegression} onToggle={setShowRegression} onSelect={setRegressionKey}/>}
      </figure>}
      <details className="speed-method-note"><summary>Основа на кривата и обхват на прогнозата</summary>
        {model.training_adjustment && <label><input type="checkbox" checked={showBase} onChange={e=>setShowBase(e.target.checked)}/> Покажи базовата крива преди регресията</label>}
        {sample?.base_speed_kmh != null && <p>Базова Vflat за {time(sample.duration_s)} · {n(sample.base_speed_kmh)} км/ч.</p>}
        {sample && <p>{evidenceLabel(sample, model)}{sample.capped && " · достигнато ограничение на допълнителното отклонение"}</p>}
        {heuristic && <p>Цялата прекъсната линия е начална моделна оценка.</p>}
      {(boundedShort||boundedLong)&&<p>{boundedShort&&boundedLong?"В двата края":boundedShort?"Под най-късата опора":"Над най-дългата опора"} продължаваме тренда по логаритъм на времето, до ±5% спрямо идеалната крива, мащабирана към максимален тест.</p>}
      {measuredWindow&&<p>Проверен с тестове диапазон: {time(measuredWindow[0])}{measuredWindow[1]!==measuredWindow[0]?` – ${time(measuredWindow[1])}`:""}. Стойностите между тестовете също са моделни оценки.</p>}
      {model.curve_metadata?.mode==="SINGLE_ANCHOR_SCALE"&&<p>{model.training_adjustment?"При един максимален тест мащабираме базовата крива към измерената скорост.":"При един максимален тест запазваме формата на нормативната крива и мащабираме скоростта, за да премине точно през резултата."}</p>}
      {model.curve_metadata?.cap_percent!=null&&<details className="speed-method-note"><summary>Как се ограничава прогнозата извън тестовете?</summary><p>Базовата крива преминава точно през всички реални тестове. Извън тях продължаваме формата на крайния измерен участък. Допълнителното отклонение от индивидуално мащабираната нормативна основа е до {n(model.curve_metadata.cap_percent)}%, с плавен преход и без обръщане на посоката на отклонението. Двата края се разглеждат независимо. Това е ограничение на модела, а не граница на възможностите или точност на прогнозата.</p></details>}

      </details>
    </section>
    <SpeedZonesSummary key={`${model.sport}:${model.source_generation_id}:${model.source_revision}`} selectedSpeed={dose?.speed_kmh} hrSource={model.hr_zone_source} profile={model.speed_zones} speedRole={model.speed_role} sport={model.sport} generation={model.source_generation_id} revision={model.source_revision}/>
    {model.hr_model && !model.speed_zones?.hr_policy && <HrSpeedZones model={model.hr_model} admission={model.index_admission} indexWindow={model.index_window} indexFreshness={model.index_freshness} zoneSource={model.hr_zone_source} speedRole={model.speed_role}/>}
    <SpeedCandidateList model={model} canEdit={canEdit} canReport={canReport} activityRef={activityRef}/>
    <details className="history-section" ref={testsSection} open={directTest || undefined} onToggle={e=>{if(e.currentTarget.open)setTestEditorOpened(true);}}><summary>Максимални тестове и контролни стартове</summary><div id="speed-tests">
      {canEdit&&<div className="model-controls" role="group" aria-label="Източник на теста">
        <button type="button" className="action-button secondary" aria-pressed={testSource==="ACTIVITY"} onClick={()=>setTestSource("ACTIVITY")}>От записана активност</button>
        <button type="button" className="action-button secondary" aria-pressed={testSource==="MANUAL"} onClick={()=>setTestSource("MANUAL")}>Ръчен тест</button>
      </div>}
      {canEdit&&testSource==="MANUAL"?<ManualSpeedTestEditor key={`${editing?.entry_key??"new"}:${manualKey}`} model={model} test={editing} onReset={()=>{setEditing(undefined);setManualKey(k=>k+1);}}/>:<SpeedTestEditor previewEnabled={testEditorOpened} model={model} canEdit={canEdit} activityRef={activityRef}/>}
      <h3>Записани тестове · {model.sport}</h3>
      {model.tests.some(t=>t.payload.sport!==model.sport)&&<p>Тестове за други спортове: {[...new Set(model.tests.filter(t=>t.payload.sport!==model.sport).map(t=>t.payload.sport))].sort().map(s=><Link key={s} href={`/speed?sport=${encodeURIComponent(s)}#speed-tests`} style={{marginRight:"1rem"}}>{s} ({model.tests.filter(t=>t.payload.sport===s).length})</Link>)}</p>}
      <p role="status">{message|| (pending?(arrived?"Изборът е запазен и моделът е обновен.":"Изборът е запазен. Обновяваме модела…"):"")}</p>
      {waiting&&<button type="button" onClick={()=>router.refresh()}>Обнови модела</button>}
      {!model.tests.some(t=>t.payload.sport===model.sport)?<p>Още няма записани тестове за този спорт.</p>:<div className="activity-table-wrap"><table>
        <thead><tr><th>Дата / тест</th><th>Време</th><th>Скорост</th><th>Роля в модела</th><th>Източник</th></tr></thead>
        <tbody>{model.tests.filter(t=>t.payload.sport===model.sport).map(t=><tr key={t.entry_key}>
          <td>{t.payload.day}{t.payload.source==="MANUAL"?<><br/>{t.payload.name}</>:<><br/>{time(t.payload.start_s)}–{time(t.payload.candidate_end_s??(t.payload.start_s+t.payload.duration_s))}</>}
            {t.payload.test_mode==="EXPLORATORY"&&<p><strong>Пробен · {n(t.payload.coverage_percent??0)}% покритие</strong></p>}
          </td>
          <td>{manualClockTime(t.payload.duration_s)}</td><td><PreferredSpeed speed={t.payload.speed_kmh} sport={t.payload.sport}/><br/><small>{t.payload.source==="MANUAL"?"Равен терен":"Vflat"}</small></td>
          <td><p>{model.boundary_test_keys?.includes(t.entry_key)?"V(10 сек) · опора Z5; не променя формата на кривата":t.payload.test_mode==="EXPLORATORY"||!t.payload.maximal?"Наблюдение · не е максимална опора":model.active_test_keys.includes(t.entry_key)?"Участва":!t.payload.enabled?"Изключен":"Не участва · провери датата или съпоставимостта"}</p>
            {t.payload.start_type && t.payload.start_type !== "UNKNOWN" && <p>{t.payload.start_type === "STANDING" ? "Старт от място" : "Летящ старт"}</p>}
            {canEdit&&t.payload.test_mode!=="EXPLORATORY"&&t.payload.maximal&&<button type="button" onClick={()=>toggle(t)} disabled={busy||waiting}>{t.payload.enabled?"Изключи от модела":"Включи в модела"}</button>}
          </td>
          <td>{t.payload.source==="MANUAL"?<><span>Ръчен тест</span>{canEdit&&<p><button type="button" disabled={busy||waiting} onClick={()=>{setEditing(t);setManualKey(k=>k+1);setTestSource("MANUAL");document.getElementById("speed-tests")?.scrollIntoView({behavior:"smooth"});}}>Редактирай</button></p>}</>:<Link href={`/activities/${t.payload.activity_ref}`}>Отвори активността</Link>}</td>
        </tr>)}</tbody></table></div>}
    </div></details>
    <details className="history-section" open={Boolean(model.prediction || model.prediction_error) || undefined}><summary>{exploratory ? "Пробна прогноза · " : ""}Изчисли по време, дистанция, скорост или пулс</summary><form method="get" className="model-controls"><input type="hidden" name="sport" value={model.sport}/><label>Известна величина<select name="input" value={input} onChange={e=>setInput(e.target.value)}><option value="minutes">Време, минути</option><option value="km">Дистанция, километри</option><option value="speed">Скорост, км/ч</option><option value="hr" disabled={!model.hr_model}>Пулс, уд./мин{!model.hr_model?" · няма връзка пулс–скорост":""}</option></select></label><label>Стойност<input name="value" type="number" min={limits[0]} max={limits[1]} step="any" value={value} onChange={e=>setValue(e.target.value)} required/></label><button className="action-button" disabled={!canPredict} aria-describedby="speed-prediction-help">Изчисли</button></form><p id="speed-prediction-help">{hrUnavailable?"За прогноза по пулс е нужна валидна връзка пулс–скорост. Избери време, дистанция или скорост.":!canPredict?<>Провери или <a href="#speed-tests">добави максимален тест</a> за {model.sport}, за да получиш индивидуална прогноза.</>:`Обхват: ${n(limits[0]!)}–${n(limits[1]!)} ${input==="minutes"?"минути":input==="km"?"км":input==="hr"?"уд./мин":"км/ч"}.`}</p>{["OUTSIDE_PREDICTION_RANGE","INVALID_PREDICTION_INPUT"].includes(model.prediction_error??"")&&<p role="alert">Стойността е извън допустимия обхват или е невалидна. Провери величината и стойността; формата и кривата остават достъпни.</p>}
      {canPredict&&model.prediction&&<dl className="model-prediction"><div><dt>Максимална продължителност</dt><dd>{model.prediction.duration_s === null ? "Извън обхвата на кривата" : time(model.prediction.duration_s)}</dd></div><div><dt>{rawSpeed?"Скорост в движение · оценка":"Скорост · Vflat"}</dt><dd>{n(model.prediction.speed_kmh)} км/ч</dd></div><div><dt>{rawSpeed?"Дистанция · без корекция за релефа":"Еквивалентна дистанция"}</dt><dd>{model.prediction.distance_m === null ? "—" : `${n(model.prediction.distance_m/1000)} км`}</dd></div><div><dt>Оценен пулс</dt><dd>{model.prediction.estimated_hr_bpm===null?"Извън наличната HR–скоростна база":`${n(model.prediction.estimated_hr_bpm)} уд/мин`}</dd></div></dl>}
      {canPredict&&model.prediction&&<p className="speed-prediction-evidence">{evidenceLabel(model.prediction,model)}{model.prediction.capped?" · достигнато ограничение на допълнителното отклонение":""}</p>}
      {canPredict&&model.prediction?.hr_prediction_source === "EXPERT_MIDPOINT" && <p role="status">Използван е ориентир по времевите граници за {model.prediction.zone}: индексът липсва или не съответства на допустимата продължителност.</p>}
      <p><strong>Максималната продължителност не е тренировъчна доза.</strong> Работата и интервалите се определят отделно според метода, приравнения обем Q, 7/40, Recovery и настройките.</p>
      {canPredict&&model.prediction&&["EXPERT_HISTORY","EXPERT_MINIMUM"].includes(model.prediction.hr_prediction_source??"")&&<p role="status">Връзката с пулса използва експертен времеви ориентир за зоната, защото няма подходящ измерен индекс.</p>}
      <p>{heuristic?"Пулсът и скоростта са начални моделни ориентири от прогнозната V50 и нормативната форма. ":"Пулсът и скоростта са моделни ориентири от ТИ и допустимите продължителности по зони. "} {model.curve_metadata?"Историята определя мястото във времевия диапазон; при липса на данни се използва експертният минимум.":"При липсващ или неподходящ индекс се използва средата на експертния диапазон."} При кратки максимални усилия тази оценка не служи за дозиране. {rawSpeed?"Дистанцията е по скоростта в движение, без корекция за релефа.":"Дистанцията е еквивалент за равен терен."}</p>
    </details>
    <details className="history-section"><summary>Натоварване по скорост за 40 дни</summary>
    <SpeedLoadSummary cacheScope={cacheScope} key={`load:${model.source_generation_id}:${model.source_revision}`} generation={model.source_generation_id} revision={model.source_revision}/>
    </details>
    <details className="history-section"><summary>Методика и тренировъчна история</summary>
    <InitialThresholdPanel value={model.initial_threshold}/>
    {Boolean(model.calibration_diagnostics?.residuals?.length)&&<section className="history-section"><details><summary>Как реалните тестове се сравняват с предварителната оценка?</summary><p>Реалните максимални тестове имат предимство и остават точни опори. Разликата показва какво е било оценено преди калибрацията. Общата крива за дозиране е отделна и запазва двете изходни криви.</p><div className="activity-table-wrap"><table><thead><tr><th>Време</th><th>Реален тест</th><th>Предварителна оценка</th><th>Разлика</th></tr></thead><tbody>{model.calibration_diagnostics!.residuals!.map((row,index)=><tr key={`${row.duration_s}-${index}`}><th>{manualClockTime(row.duration_s)}</th><td>{n(row.measured_speed_kmh)} км/ч</td><td>{n(row.prior_speed_kmh)} км/ч</td><td>{row.measured_vs_prior_percent>0?"+":""}{n(row.measured_vs_prior_percent)}%</td></tr>)}</tbody></table></div></details></section>}
    {!heuristic && model.active_test_count > 1 && model.functional_profile && <AthleteFunctionalProfile profile={model.functional_profile}/>}
    <section className="history-section"><h2>Критична скорост</h2><StandardizedCriticalSpeed value={model.critical_speed.standardized} speedRole={model.speed_role}/>{model.critical_speed.speed_kmh!==undefined?<p>CS директно от тестовете: <strong>{n(model.critical_speed.speed_kmh)} км/ч</strong> · D′ {n(model.critical_speed.d_prime_m||0)} м · {model.critical_speed.count} теста. {model.critical_speed.count===2?"Предварителна оценка: два теста не позволяват независима проверка на грешката.":`Средноквадратична грешка по дистанция: ${n(model.critical_speed.distance_rmse_m||0)} м.`}</p>:<p>Нужни са поне два избрани съпоставими теста между 2 и 20 минути с достатъчно различна продължителност. Препоръчително е да има и трети тест.</p>}<p>{heuristic?"Работната CS при начален профил е оценка от мащабираната крива. Директната тестова оценка изисква индивидуални максимални тестове.":"Оценка по Vflat или ръчно измерена скорост на равен терен и действителните тестови продължителности; референтните точки не участват."}</p></section>
    {model.curve_metadata&&<section className="history-section"><h2>Как историята насочва времевите граници</h2>
      <p>{model.volume_history_basis==="HR_MEASURED"?"Използваме измерения обем по зони, за да определим мястото в експертните времеви граници.":model.volume_history_basis==="HR_PARTIAL"?"Има частични зонови данни. Предварителните времеви ориентири използват общото записано време, докато имаме достатъчна зонова история.":"При липса на измерен обем по зони общото време служи за предварителна експертна оценка. То не показва действително разпределение по зони."} {model.total_weekly_minutes!=null?`Записано време, приведено към седмица: ${durationHms(model.total_weekly_minutes)}.`:""}</p>
      {model.preliminary_capacity&&<details><summary>Времеви ориентири по зони</summary><div className="activity-table-wrap"><table><thead><tr><th>Зона</th><th>Експертни граници</th><th>Предварителен ориентир</th><th>Основа на времето</th></tr></thead><tbody>{model.preliminary_capacity.anchors.map(anchor=><tr key={anchor.zone}><th>{anchor.zone}</th><td>{time(anchor.duration_min_s)} – {time(anchor.duration_max_s)}</td><td>{time(anchor.duration_s)}</td><td>{["TOTAL_VOLUME_EXPERT_POSITION","TOTAL_VOLUME_ESTIMATE"].includes(anchor.duration_source)?"Общ записан обем":anchor.duration_source==="EXPERT_MINIMUM"?"Експертен минимум":anchor.duration_source==="COACH_POSITION"?"Позиция от треньора":anchor.duration_source==="EXPERT_POSITION"?"Експертна позиция":"Обем по зони"}</td></tr>)}</tbody></table></div><p>Това са оценки за непрекъсната устойчивост, а не продължителности на тренировките. Реалните максимални тестове калибрират кривата и запазват точните си стойности.</p></details>}
    </section>}
    {!model.curve_metadata&&<section className="history-section"><h2>Донастройка чрез {model.volume_scope==="ALL_SPORTS"?"общия обем":"обема"} по зони</h2><p>Директно приравнено време {model.volume_scope==="ALL_SPORTS"?"от всички спортове":"от избрания спорт"} за {model.history_days} предходни календарни дни, приведено към седмица. Зоните се разполагат по експертната продължителност, независимо от ТИ. Корекцията се изглажда между зоните и изчезва в измерените тестови точки.</p><div className="activity-table-wrap"><table><thead><tr><th>Зона</th><th>Седмичен еквивалент</th><th>Заявена корекция на времето</th></tr></thead><tbody>{Object.entries(model.volume_weekly_min).map(([z,v])=><tr key={z}><th>{z}</th><td>{v===null?"Няма история":durationHms(v)}</td><td>{n(100*model.zone_corrections[z])}%</td></tr>)}</tbody></table></div><p>{model.correction_applied_fraction===0?"Корекцията не е приложена — нужен е тест, или корекциите са неутрални.":`Приложена сила на корекцията: ${n(100*model.correction_applied_fraction)}%. При ограничение тя се намалява, за да остане кривата монотонна.`}</p></section>}
<p className="muted-copy">{heuristic?"Началната оценка използва общия седмичен обем, средната скорост за спорта и тренировъчния стаж. Надежден тест или валиден индивидуален индекс заменя тази временна опора. ":""}Моделът използва експертната референтна таблица и потвърдените максимални тестове от последните 90 дни. Обикновените тренировки и пробните записи не са максимални опори. Приложимостта на еднаква форма към различните спортове предстои да се калибрира.</p>
    </details>
  </>;
}

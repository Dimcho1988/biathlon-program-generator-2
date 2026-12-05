import { Suspense } from "react";
import { ReservePromptNotice } from "../../components/reserve-prompt-notice";
import {currentAuthorizedAthlete} from "../../lib/account-access";
import {speedLoadCacheScope} from "../../lib/speed-load-scope";
import {getSpeedModel} from "../../lib/api";
import {PreparedViewRetry} from "../../components/prepared-view-retry";
import {ErrorState} from "../../components/error-state";
import {SpeedModelPanel} from "../../components/speed-model";
import "./speed.css";
export const dynamic="force-dynamic";
export default async function SpeedPage({searchParams}:{searchParams:Promise<{sport?:string;input?:string;value?:string;activity_ref?:string;notice?:string}>}){
  const access=await currentAuthorizedAthlete();
  if(!access)return <ErrorState message="Изберете достъпен профил на спортист." refreshAvailable={false}/>;
  if(!access.canViewRecovery)return <ErrorState message="Нямате достъп до физиологичните данни на този профил." refreshAvailable={false}/>;
  const q=await searchParams,query:Record<string,string>={};
  if(q.sport)query.sport=q.sport;
  const predictionInput=["minutes","km","speed","hr"].includes(q.input||"")?q.input!:"minutes";
  const value=Number(q.value);
  const invalid=q.value!==undefined&&(!Number.isFinite(value)||value<=0||q.input!==predictionInput);
  if(q.value&&!invalid)query[predictionInput==="minutes"?"duration_s":predictionInput==="km"?"distance_m":predictionInput==="hr"?"hr_bpm":"speed_kmh"]=String(value*(predictionInput==="minutes"?60:predictionInput==="km"?1000:1));
  let model;
  try{
    model=await getSpeedModel(access.athleteAlias,query);
    if(invalid)model={...model,prediction_error:"INVALID_PREDICTION_INPUT"};
  }catch(error){return <ErrorState message={error instanceof Error?error.message:"Скоростният модел временно не е достъпен."} retryAvailable retryHref="/speed"/>;}
  return <main className="activities-page speed-page"><h1>Скорост, пулс и продължителност</h1><p>{access.displayName}</p>{access.isOwner && access.actorUserId && !q.activity_ref &&
    <Suspense fallback={null}><ReservePromptNotice alias={access.athleteAlias} actor={access.actorUserId} sport={model.sport}/></Suspense>}
    {q.notice === "reserve" && q.activity_ref && !model.candidate_activities?.some(group => group.activity_ref === q.activity_ref && group.points.some(point => point.training_representative || point.regression_rejected)) &&
      <p role="status">Отсечките от тази покана вече не са налични за оценка.</p>}
    {model.preparation?.status === "UPDATING" && <aside className="card" aria-label="Обновяване на кривата">
      <p role="status">Кривата се обновява във фонов режим. Показваме последната готова версия.</p>
      <PreparedViewRetry compact />
    </aside>}
    <SpeedModelPanel cacheScope={speedLoadCacheScope(access)} key={`${access.athleteAlias}:${model.sport}:${q.activity_ref??""}:${q.notice??""}`} model={model} canEdit={access.canEditPlan && model.preparation?.status !== "UPDATING"} canReport={access.isOwner} activityRef={q.activity_ref} reserveNotice={q.notice==="reserve"} predictionInput={predictionInput} predictionValue={q.value??"3"}/></main>;
}

"use client";

import {SegmentReserve} from "./segment-reserve";
import Link from "next/link";
import {useRouter} from "next/navigation";
import {useState} from "react";
import {saveModel, type SpeedModel} from "../lib/models";
import {clockTime, speedNumber} from "../lib/speed-tests";

const cappedSports = new Set([
  "nordicski", "crosscountryski", "crosscountryskiing", "rollerski", "rollerskiing",
  "run", "running", "trailrun", "trailrunning", "virtualrun", "trackrun", "trackrunning",
  "roadrun", "roadrunning", "crosscountryrun", "crosscountryrunning", "treadmillrun",
  "treadmillrunning", "jogging",
]);

export function SpeedCandidateList({model, canEdit, canReport = false, activityRef}: {model: Pick<SpeedModel, "sport" | "tests" | "candidate_activities">; canEdit: boolean; canReport?: boolean; activityRef?: string}) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [confirmed, setConfirmed] = useState<string[]>([]);
  const capped = cappedSports.has(model.sport.toLowerCase().replace(/[^a-z0-9]/g, ""));
  const groups = (model.candidate_activities ?? []).map(group => ({
    ...group,
    points: group.points.filter(p => (!capped || p.training_representative === true || p.regression_rejected === true) && !model.tests.some(t => t.payload.activity_ref === group.activity_ref
      && t.payload.start_s === p.start_s && t.payload.duration_s === p.duration_s)),
  })).filter(group => group.points.length);
  if (!groups.length && !message) return null;

  async function accept(ref: string, runKey: string, start: number, end: number, duration: number, id: string) {
    setBusy(true);
    setMessage("");
    try {
      await saveModel("speed-test", {activity_ref: ref, start_s: start, candidate_end_s: end,
        duration_s: duration, expected_source_run_key: runKey, maximal: true, comparable: true,
        conditions: "Потвърдено максимално усилие при съпоставими условия.", expected_revision: 0});
      setConfirmed(old => [...old, id]);
      setMessage("Тестът е записан.");
      router.refresh();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Записването не завърши.");
    } finally {
      setBusy(false);
    }
  }

  return <details className="history-section speed-proposals" open={groups.some(g => g.activity_ref === activityRef) || undefined}>
    <summary>Предложения от тренировки · {groups.length} {groups.length === 1 ? "активност" : "активности"}</summary>
    {capped && <p>За всяка активност се включват до 3 отсечки. Отсечките за деня си поделят общо тегло 1. Ако потвърдиш отсечка, потвърдените за деня си поделят още 2.</p>}
    {groups.map(group => <details key={group.activity_ref} id={`candidate-${group.activity_ref}`} open={group.activity_ref === activityRef || undefined}>
      <summary>{group.day} · {group.name} · {group.points.filter(p=>!p.regression_rejected).length} {group.points.filter(p=>!p.regression_rejected).length === 1 ? "отсечка" : "отсечки"}{group.points.some(p=>p.regression_rejected) && ` · изключени: ${group.points.filter(p=>p.regression_rejected).length}`}</summary>
      <p><Link href={`/activities/${group.activity_ref}`}>Отвори активността</Link></p>
      {group.points.map(p => {
        const id = [group.activity_ref, group.source_run_key, p.start_s, p.end_s, p.duration_s].join("-");
        return <div key={id} className="speed-proposal">
          <p><strong>{clockTime(p.duration_s)} · {speedNumber(p.speed_kmh)} км/ч Vflat</strong><br/>
            {clockTime(p.start_s)}–{clockTime(p.end_s)} от началото · {speedNumber(p.coverage_percent)}% покритие<br/>
            {p.difference_percent >= 0 ? "+" : ""}{speedNumber(p.difference_percent)}% спрямо кривата ({speedNumber(p.reference_kmh)} км/ч)</p>
          {p.status === "OBSERVATION" ? <p>Наблюдение · единично кратко усилие без потвърдено повторение.</p> : <>
            {p.duration_s <= 30 && p.repeat && <p>Второ усилие от {clockTime(p.repeat.start_s)} · {speedNumber(p.repeat.speed_kmh)} км/ч.</p>}
            {(p.training_representative || p.regression_rejected) &&
              <SegmentReserve key={p.reserve_revision ?? 0} point={p} activity={group.activity_ref} source={group.source_run_key} canReport={canReport} sport={model.sport} />}
            {canEdit && !p.regression_rejected && <button type="button" className="action-button secondary" disabled={busy || confirmed.includes(id)}
              onClick={() => accept(group.activity_ref, group.source_run_key, p.start_s, p.end_s, p.duration_s, id)}>
              {confirmed.includes(id) ? "Записан тест" : "Запиши като максимален тест при съпоставими условия"}
            </button>}
          </>}
        </div>;
      })}
    </details>)}
    {message && <p role="status">{message}</p>}
  </details>;
}

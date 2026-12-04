"use client";

import {useRouter} from "next/navigation";
import {startTransition, useState} from "react";
import {saveModel, type SpeedCandidate} from "../lib/models";
import {clockTime, speedNumber} from "../lib/speed-tests";

export function SegmentReserve({point, activity, source, canReport, sport = "NordicSki"}: {
  point: SpeedCandidate; activity: string; source: string; canReport: boolean; sport?: string;
}) {
  const router = useRouter();
  const [seconds, setSeconds] = useState(point.reserve_s?.toString() ?? "");
  const [saved, setSaved] = useState(point.reserve_s ?? null);
  const [revision, setRevision] = useState(point.reserve_revision ?? 0);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const estimate = saved === null ? null : point.duration_s - saved;
  const value = seconds.trim() === "" ? null : Number(seconds);
  const valid = value === null || (Number.isInteger(value) && value >= 0 && point.duration_s - value >= 10);
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!valid || busy || value === saved) return;
    setBusy(true);
    setMessage("");
    try {
      const result = await saveModel("segment-reserve", {sport, activity_ref: activity, start_s: point.start_s,
        end_s: point.end_s, duration_s: point.duration_s, expected_source_run_key: source,
        expected_revision: revision, reserve_s: value});
      setRevision(result.revision);
      setSaved(value);
      setMessage(value === null ? "Оценката е премахната." : "Оценката е записана.");
      startTransition(() => router.refresh());
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Записването не завърши.");
    } finally {
      setBusy(false);
    }
  }
  return <>
    {estimate !== null && <p>Оценка на състезателя при максимално усилие · {clockTime(estimate)} · {speedNumber(point.speed_kmh * point.duration_s / estimate)} км/ч Vflat · резерв {saved} сек.</p>}
    {canReport && <form className="model-controls" onSubmit={submit}>
      <label>С колко секунди по-бързо можеш да изминеш същата отсечка днес при максимално усилие и същите условия?
        <input type="number" min={0} max={point.duration_s - 10} step={1} value={seconds}
          onChange={event => setSeconds(event.target.value)} placeholder="Секунди" />
      </label>
      <p>{/(ski|roller)/i.test(sport) && "Оцени времето без изключените спускания. "}Въведи 0 при максимално усилие или остави полето празно, ако не можеш да прецениш.</p>
      <button type="submit" className="action-button secondary" disabled={busy || !valid || value === saved}>
        {busy ? "Записва се…" : value === null && saved !== null ? "Премахни оценката" : "Запази оценката"}
      </button>
      {message && <p role="status">{message}</p>}
    </form>}
  </>;
}

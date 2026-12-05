"use client";

import Link from "next/link";
import {useRouter} from "next/navigation";
import {useState} from "react";
import {saveModel} from "../lib/models";

export type ReservePrompt = {
  activity_ref: string;
  source_run_key: string;
  day: string;
  name: string;
  sport: string;
  points: {start_s: number; end_s: number; duration_s: number}[];
};

export function ReservePromptCards({prompts}: {prompts: ReservePrompt[]}) {
  const router = useRouter();
  const [hidden, setHidden] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const card = prompts.find(p => p.points.length && !hidden.includes(p.activity_ref));
  if (!card) return null;
  const n = card.points.length;
  const href = `/speed?${new URLSearchParams({sport: card.sport, activity_ref: card.activity_ref, notice: "reserve"})}#candidate-${encodeURIComponent(card.activity_ref)}`;
  async function skip(card: ReservePrompt) {
    setBusy(true);
    setMessage("");
    try {
      await saveModel("segment-reserve", {
        sport: card.sport, activity_ref: card.activity_ref, expected_source_run_key: card.source_run_key,
        start_s: card.points[0].start_s, end_s: card.points[0].end_s, duration_s: card.points[0].duration_s,
        expected_revision: 0, reserve_s: null, skip_activity: true,
      });
      setHidden(previous => [...previous, card.activity_ref]);
      router.refresh();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Пропускането не завърши.");
    } finally { setBusy(false); }
  }
  return <aside aria-label="Известие за резерв" className="card">
    <strong>{n === 1 ? "Остава една отсечка за оценка" : `Остават ${n} отсечки за оценка`}</strong>
    <p>{card.day} · {card.name}. Провери отсечките и оцени резерва си в секунди.</p>
    <Link href={href} className="action-button secondary">Оцени {n === 1 ? "отсечката" : "отсечките"}</Link>{" "}
    <button type="button" className="action-button secondary" disabled={busy} onClick={() => void skip(card)}>
      Пропусни известието
    </button>
    {message && <p role="status">{message}</p>}
    <p><Link href="/notifications">Всички известия</Link></p>
  </aside>;
}

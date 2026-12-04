"use client";

import Link from "next/link";
import {useRouter} from "next/navigation";
import {useState} from "react";
import {saveModel} from "../lib/models";
import type {ReservePrompt} from "./reserve-prompt-cards";

export type NotificationItem = ReservePrompt & {
  editable: boolean;
  status: "pending" | "skipped" | "answered" | "closed";
  answered_count: number;
};

const labels = {
  pending: "Чака оценка",
  skipped: "Пропуснато",
  answered: "Оценено",
  closed: "Вече не е активно",
};

export function NotificationSections({items}: {items: NotificationItem[]}) {
  const [skipped, setSkipped] = useState<string[]>([]);
  const [busy, setBusy] = useState<string>();
  const [error, setError] = useState<string>();
  const router = useRouter();
  const visible = items.map(item => skipped.includes(item.activity_ref) && item.status === "pending"
    ? {...item, status: "skipped" as const} : item);
  const pending = visible.filter(item => item.status === "pending");
  const history = visible.filter(item => item.status !== "pending");

  async function skip(item: NotificationItem) {
    setBusy(item.activity_ref);
    setError(undefined);
    const point = item.points[0];
    try {
      await saveModel("segment-reserve", {sport: item.sport, activity_ref: item.activity_ref,
        expected_source_run_key: item.source_run_key, start_s: point.start_s, end_s: point.end_s,
        duration_s: point.duration_s, expected_revision: 0, reserve_s: null, skip_activity: true});
      setSkipped(previous => [...previous, item.activity_ref]);
      router.refresh();
    } catch {
      setError("Не успяхме да отложим оценката. Опитай отново.");
    } finally {
      setBusy(undefined);
    }
  }

  function row(item: NotificationItem) {
    const query = new URLSearchParams({sport: item.sport, activity_ref: item.activity_ref, notice: "reserve"});
    const href = `/speed?${query}#candidate-${encodeURIComponent(item.activity_ref)}`;
    return <li className="notifications-item" key={item.activity_ref}>
      <strong>{item.name}</strong>
      <p><time dateTime={item.day}>{item.day}</time> · {labels[item.status]} · {item.answered_count} от {item.points.length} оценки</p>
      {!item.editable && item.status !== "closed" && <p>Отсечките вече не са активни за оценка.</p>}
      {item.editable && <div className="notifications-item-actions">
        <Link href={href} className="action-button secondary">{item.status === "pending" ? "Оцени" : "Отвори оценките"}</Link>
        {item.status === "pending" && <button type="button" className="action-button secondary" disabled={busy !== undefined}
          onClick={() => void skip(item)}>{busy === item.activity_ref ? "Записваме…" : "Пропусни засега"}</button>}
      </div>}
    </li>;
  }

  return <>
    <section aria-labelledby="pending-notifications"><h2 id="pending-notifications">За оценка ({pending.length})</h2>
      {error && <p role="alert">{error}</p>}
      {pending.length ? <ul className="notifications-list">{pending.map(row)}</ul> : <p>Няма покани за оценка.</p>}
    </section>
    <section aria-labelledby="previous-notifications"><h2 id="previous-notifications">История</h2>
      {history.length ? <ul className="notifications-list">{history.map(row)}</ul> : <p>Няма предишни известия.</p>}
    </section>
  </>;
}

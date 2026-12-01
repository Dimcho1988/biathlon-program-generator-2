import type { AccessibleAthlete } from "../lib/account-access";
import styles from "./athlete-roster.module.css";

type RosterNotice = { message: string; error?: boolean };

export function AthleteRoster({ athletes, activeAlias, notice }: {
  athletes: AccessibleAthlete[];
  activeAlias?: string | null;
  notice?: RosterNotice;
}) {
  const visible = athletes.filter(athlete => !athlete.hidden);
  const hidden = athletes.filter(athlete => athlete.hidden);
  const nameCounts = new Map<string, number>();
  const nameKey = (name: string) => name.trim().toLocaleLowerCase("bg");
  for (const athlete of athletes) {
    const key = nameKey(athlete.displayName);
    nameCounts.set(key, (nameCounts.get(key) ?? 0) + 1);
  }

  function row(athlete: AccessibleAthlete) {
    const identifier = athlete.providerId ? `Intervals.icu · ${athlete.providerId}`
      : (nameCounts.get(nameKey(athlete.displayName)) ?? 0) > 1 ? `onFlows · ${athlete.athleteAlias}` : "";
    const label = [athlete.displayName, identifier].filter(Boolean).join(" · ");
    const aliasInput = <input type="hidden" name="athlete_alias" value={athlete.athleteAlias} />;
    return <article key={athlete.athleteAlias} className={styles.card}>
      <div className={styles.heading}>
        <strong>{athlete.displayName}</strong>
        {!athlete.isOwner && !athlete.hidden && <details className={styles.actions}>
          <summary aria-label={`Действия за ${label}`}>⋮</summary>
          <div className={styles.menu}>
            <form method="post" action="/api/account/athletes/roster">
              {aliasInput}
              <button name="action" value="hide">Скрий от моя списък</button>
            </form>
            <details className={styles.confirm}>
              <summary>Прекрати треньорския достъп</summary>
              <p>Да прекратиш ли достъпа си до {label}? За повторен достъп е необходимо ново разрешение.</p>
              <form method="post" action="/api/account/athletes/roster">
                {aliasInput}
                <input type="hidden" name="confirm_end" value="yes" />
                <button name="action" value="end">Потвърди прекратяването</button>
              </form>
            </details>
          </div>
        </details>}
      </div>
      {identifier && <small>{identifier}</small>}
      <small>{athlete.isOwner ? "Личен профил" : athlete.canEditPlan ? "Възложен с право за промяна на плана" : "Достъп само за преглед"}</small>
      {athlete.hidden
        ? <form method="post" action="/api/account/athletes/roster">{aliasInput}
            <button className="action-button compact" name="action" value="restore">Върни в моя списък</button>
          </form>
        : activeAlias === athlete.athleteAlias ? <span className="active-profile">Активен</span>
        : <form method="post" action="/api/account/athletes/select">{aliasInput}
            <button className="action-button compact">Отвори</button>
          </form>}
    </article>;
  }

  return <section className="role-section" aria-labelledby="athletes-title">
    <div><p className="section-kicker">Спортисти</p><h2 id="athletes-title">Достъпни профили</h2></div>
    {notice && <p role={notice.error ? "alert" : "status"} className={notice.error ? "form-error" : "form-success"}>{notice.message}</p>}
    {visible.length ? <div className="role-stack">{visible.map(row)}</div>
      : <p className="role-empty">{hidden.length ? "Всички профили са скрити от списъка." : "Още няма свързан или възложен профил на спортист."}</p>}
    {hidden.length > 0 && <details className={styles.hidden}>
      <summary>Скрити профили ({hidden.length})</summary>
      <div className="role-stack">{hidden.map(row)}</div>
    </details>}
  </section>;
}

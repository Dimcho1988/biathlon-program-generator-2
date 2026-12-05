"use client";

import { useRef, useState, useSyncExternalStore } from "react";
import type { AccountInvite } from "../lib/account-access";
import styles from "./athlete-invitations.module.css";

type Team = { id: string; name: string; coaches: { id: string; name: string }[] };
const errors: Record<string, string> = {
  invalid: "Провери отбора, треньора и имейла.",
  conflict: "За този имейл има чакаща покана с друга роля.",
  unavailable: "Поканата не беше създадена. Провери дали треньорът още е в отбора и опитай отново.",
};

const subscribeToBrowser = () => () => {};

export function InviteLink({ id }: { id: string }) {
  const inBrowser = useSyncExternalStore(subscribeToBrowser, () => true, () => false);
  const url = inBrowser ? new URL(`/join/${id}`, window.location.origin).href : "";
  const canShare = inBrowser && typeof navigator.share === "function";
  const [feedback, setFeedback] = useState("");
  const field = useRef<HTMLInputElement>(null);
  async function copy() {
    try {
      await navigator.clipboard.writeText(url);
      setFeedback("Връзката е копирана.");
    } catch {
      field.current?.focus(); field.current?.select();
      setFeedback("Избери „Копирай“ от менюто на устройството.");
    }
  }
  async function share() {
    try { await navigator.share({ title: "Покана за onFlows", url }); }
    catch (error) {
      if (!(error instanceof DOMException && error.name === "AbortError")) setFeedback("Можеш да копираш връзката по-долу.");
    }
  }
  return <div className={styles.link}>
    {!inBrowser && <a href={`/join/${id}`}>Връзка за спортиста</a>}
    <input aria-label="Персонална връзка" ref={field} readOnly value={url} onFocus={e => e.currentTarget.select()} />
    <div><button type="button" disabled={!url} onClick={copy}>Копирай</button>
      {canShare && <button type="button" onClick={share}>Сподели</button>}</div>
    {feedback && <small role="status">{feedback}</small>}
  </div>;
}

export function AthleteInvitations({ teams, userId, invitations, createdId, error }: {
  teams: Team[]; userId: string; invitations: AccountInvite[]; createdId?: string; error?: string;
}) {
  const firstTeam = teams.find(t => t.coaches.some(c => c.id === userId)) ?? teams.find(t => t.coaches.length) ?? teams[0];
  const [teamId, setTeamId] = useState(firstTeam.id);
  const team = teams.find(t => t.id === teamId) ?? firstTeam;
  const created = invitations.find(i => i.id === createdId && !i.accepted);
  return <section id="invite-athlete" className={styles.panel} aria-label="Покани за спортисти">
    <details open={error ? true : undefined}><summary className="action-button compact">Покани спортист</summary>
      <form className="account-form" method="post" action="/api/account/athlete-invites">
        <label><span>Отбор</span><select name="team" value={team.id} onChange={e => setTeamId(e.target.value)}>
          {teams.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}</select></label>
        <label><span>Отговорен треньор</span><select key={team.id} name="coach" required
          defaultValue={team.coaches.find(c => c.id === userId)?.id ?? team.coaches[0]?.id}>
          {team.coaches.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
        <label><span>Имейл на спортиста</span><input type="email" name="email" maxLength={254} required /></label>
        {team.coaches.length === 0 && <small>Първо добави треньор в този отбор.</small>}
        {error && <p className="form-error" role="alert">{errors[error] ?? errors.unavailable}</p>}
        <button className="action-button" type="submit" disabled={!team.coaches.length}>Създай връзка за покана</button>
      </form>
    </details>
    {created && <div className={styles.entry}><strong>Изпрати връзката на {created.inviteeEmail}</strong>
      <span>{created.organizationName} · валидна до {expiry(created.expiresAt)}</span><InviteLink id={created.id} /></div>}
    {invitations.length > 0 && <details><summary>Моите покани за спортисти</summary>
      {invitations.map(i => <article key={i.id} className={styles.entry}>
        <strong>{i.inviteeEmail}</strong><span>{i.organizationName} · {teams.find(t => t.id === i.organizationId)?.coaches.find(c => c.id === i.coachId)?.name ?? "Треньор"}</span>
        {i.accepted ? <><span>Поканата е приета</span><span>{i.intervalsConnected ? "Intervals.icu е свързан" : "Няма видима връзка с Intervals.icu"}</span></>
          : <><span>Очаква приемане · до {expiry(i.expiresAt)}</span>{i.id !== createdId && <InviteLink id={i.id} />}</>}
      </article>)}
    </details>}
  </section>;
}

function expiry(value: string) {
  return new Intl.DateTimeFormat("bg-BG", { dateStyle: "medium", timeZone: "UTC" }).format(new Date(value));
}

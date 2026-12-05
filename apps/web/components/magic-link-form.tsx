"use client";

import { FormEvent, useState } from "react";

const REQUEST_TIMEOUT_MS = 15_000;
type MagicLinkState = "idle" | "sending" | "sent" | "rate-limited" | "error";

export function magicLinkResponseState(response: Pick<Response, "ok" | "status">): MagicLinkState {
  if (response.ok) return "sent";
  return response.status === 429 ? "rate-limited" : "error";
}

export function MagicLinkForm({ callbackError = false, inviteId, mailStatus, reauthenticate, resumeConsent }: {
  callbackError?: boolean; inviteId?: string; mailStatus?: string; reauthenticate?: boolean; resumeConsent?: boolean;
}) {
  const [state, setState] = useState<MagicLinkState>(mailStatus === "sent" ? "sent"
    : mailStatus === "limited" ? "rate-limited" : mailStatus === "error" ? "error" : "idle");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setState("sending");
    const form = new FormData(event.currentTarget);
    const email = String(form.get("email") ?? "").trim();

    try {
      const response = await fetch("/api/auth/magic-link", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, inviteId }),
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
      });
      setState(magicLinkResponseState(response));
    } catch {
      setState("error");
    }
  }

  return <form className="account-form" method="post" action="/api/auth/form" onSubmit={submit}>
    <input type="hidden" name="method" value="email" />
    {inviteId && <input type="hidden" name="inviteId" value={inviteId} />}
    {reauthenticate && <input type="hidden" name="reauth" value="1" />}
    {resumeConsent && <input type="hidden" name="resumeConsent" value="1" />}
    <label><span>Email</span><input name="email" type="email" autoComplete="email" required /></label>
    <button className="action-button" type="submit" disabled={state === "sending" || state === "sent"}>
      {state === "sending" ? "Изпращане…" : state === "sent" ? "Линкът е изпратен" : "Изпрати защитен линк"}
    </button>
    {state === "sent" && <p className="form-success" role="status">Провери email-а си и отвори линка в същия браузър, от който го поиска. Ако email приложението отваря друг браузър, копирай линка в този браузър.</p>}
    {state === "rate-limited" && <p className="form-error" role="alert">Достигнат е временният лимит за email съобщения. Изчакай до един час и опитай отново.</p>}
    {state === "error" && <p className="form-error" role="alert">Линкът не беше изпратен. Провери връзката и опитай отново.</p>}
    {state === "idle" && callbackError && <p className="form-error" role="alert">Линкът е невалиден или е изтекъл. Изпрати си нов линк.</p>}
  </form>;
}

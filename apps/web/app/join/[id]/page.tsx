import type { Metadata } from "next";
import Link from "next/link";
import { LoginMethods } from "../../../components/login-methods";
import { invitePath } from "../../../lib/invite-path";
import { createClient } from "../../../lib/supabase/server";

export const metadata: Metadata = { title: "Покана за спортист · onFlows", robots: { index: false, follow: false }, referrer: "no-referrer" };

type Invitation = {
  team: string; inviter: string; coach: string; status: "PENDING" | "ACCEPTED";
  matches: boolean; has_name: boolean; connected: boolean;
};

export default async function JoinTeam({ params, searchParams }: {
  params: Promise<{ id: string }>; searchParams: Promise<{ error?: string; mail?: string; password_status?: string }>;
}) {
  const { id } = await params;
  if (!invitePath(id)) return <Unavailable />;
  const supabase = await createClient({ requestTimeoutMs: 10_000 });
  const [claims, preview, query] = await Promise.all([
    supabase.auth.getClaims(), supabase.rpc("inspect_onflows_athlete_invite", { p_invite: id }), searchParams,
  ]);
  if (preview.error) return <main className="account-page"><section className="account-card">
    <h1>Поканата временно не се зарежда</h1><p>Опитай да отвориш връзката отново.</p>
  </section></main>;
  const invite: Invitation | null = preview.data;
  if (!invite) return <Unavailable />;
  const signedIn = Boolean(claims.data?.claims?.sub);
  if (invite.status === "ACCEPTED") return <main className="account-page"><section className="account-card">
    <h1>Поканата е приета</h1><p>Отбор: <strong>{invite.team}</strong><br />Треньор: <strong>{invite.coach}</strong></p>
    {invite.connected ? <><p>Intervals.icu е свързан.</p><Link className="action-button" href="/account#athletes-title">Към моите профили</Link></>
      : <><p>Свържи своя профил в Intervals.icu, за да заредиш тренировките си.</p>
        <a className="action-button" href="/api/integrations/intervals/connect">Свържи Intervals.icu</a>
        <Link href="/account">Към моя акаунт</Link></>}
  </section></main>;

  return <main className="account-page"><section className="account-card">
    <h1>Покана за отбор „{invite.team}“</h1>
    <p>{invite.inviter} те кани като спортист. Твой треньор е <strong>{invite.coach}</strong>.</p>
    <p>След приемане треньорът може да преглежда тренировките и данните за възстановяване и да редактира плана ти. Главният треньор и администраторът на отбора също имат достъп.</p>
    {query.error === "accept" && <p className="form-error" role="alert">Поканата не беше приета. Провери името и акаунта си. Ако проблемът остане, поискай нова покана.</p>}
    {signedIn && invite.matches ? <form className="account-form" method="post" action="/api/account/athlete-invites/accept">
      <input type="hidden" name="invite_id" value={id} />
      {!invite.has_name && <label><span>Твоето име</span><input name="display_name" autoComplete="name" minLength={1} maxLength={100} required /></label>}
      <button className="action-button" type="submit">Приеми поканата</button>
    </form> : <>
      <p>{signedIn ? "Текущият акаунт е с друг или непотвърден имейл. Влез с имейла, на който си поканен." : "Влез с имейла, на който си поканен. При първо влизане избери „С email линк“."}</p>
      <LoginMethods inviteId={id} callbackError={query.error === "callback"} mailStatus={query.mail} passwordStatus={query.password_status} />
    </>}
  </section></main>;
}

function Unavailable() {
  return <main className="account-page"><section className="account-card">
    <h1>Поканата не е достъпна</h1><p>Ако очакваш да се присъединиш към отбора, поискай актуална връзка от треньора.</p>
    <Link href="/account">Към моя акаунт</Link>
  </section></main>;
}

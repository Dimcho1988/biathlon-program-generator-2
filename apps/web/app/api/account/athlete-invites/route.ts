import { accountRedirect, EMAIL_PATTERN, UUID_PATTERN, verifiedAccount } from "../../../../lib/account-route";
import { invitePath } from "../../../../lib/invite-path";

export async function POST(request: Request) {
  const account = await verifiedAccount(request);
  if (!account.ok) return account.response;
  const form = await request.formData();
  const team = String(form.get("team") ?? "");
  const coach = String(form.get("coach") ?? "");
  const email = String(form.get("email") ?? "").trim().toLowerCase();
  if (![team, coach].every(id => UUID_PATTERN.test(id)) || !EMAIL_PATTERN.test(email) || email.length > 254)
    return accountRedirect(request, "/account?invite_error=invalid#invite-athlete");
  const { data, error } = await account.supabase.rpc("create_onflows_athlete_invite", {
    p_team: team, p_coach: coach, p_email: email,
  });
  if (error || !invitePath(data)) {
    const reason = error?.code === "23505" ? "conflict" : "unavailable";
    return accountRedirect(request, `/account?invite_error=${reason}#invite-athlete`);
  }
  return accountRedirect(request, `/account?athlete_invite=${data}#invite-athlete`);
}

import { accountRedirect, verifiedAccount } from "../../../../../lib/account-route";
import { invitePath } from "../../../../../lib/invite-path";

export async function POST(request: Request) {
  const account = await verifiedAccount(request);
  const form = await request.formData();
  const id = String(form.get("invite_id") ?? "");
  const path = invitePath(id);
  if (!account.ok) {
    if (path && account.response.status === 303) return accountRedirect(request, path);
    return account.response;
  }
  if (!path) return accountRedirect(request, "/account?error=invalid");
  const { error } = await account.supabase.rpc("accept_onflows_athlete_invite", {
    p_invite: id, p_name: String(form.get("display_name") ?? "").trim(),
  });
  return accountRedirect(request, error ? `${path}?error=accept` : path);
}

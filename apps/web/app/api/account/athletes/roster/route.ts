import { accountRedirect, ATHLETE_ALIAS_PATTERN, verifiedAccount } from "../../../../../lib/account-route";
import { ATHLETE_SESSION_COOKIE, currentAthleteAlias } from "../../../../../lib/athlete-session";

export async function POST(request: Request) {
  const account = await verifiedAccount(request);
  if (!account.ok) return account.response;
  const form = await request.formData();
  const alias = String(form.get("athlete_alias") ?? "");
  const action = String(form.get("action") ?? "");
  const failure = () => accountRedirect(request, "/account?error=roster#athletes-title");
  if (!ATHLETE_ALIAS_PATTERN.test(alias) || !["hide", "restore", "end"].includes(action)) return failure();
  if (action === "end" && form.get("confirm_end") !== "yes") return failure();
  const { data, error } = await account.supabase.rpc("change_onflows_roster", { p_alias: alias, p_action: action });
  if (error || data !== true) return failure();

  const response = accountRedirect(request, `/account?saved=${action}#athletes-title`);
  if (action !== "restore" && await currentAthleteAlias() === alias) {
    response.cookies.set({ name: ATHLETE_SESSION_COOKIE, value: "", httpOnly: true, secure: true,
      sameSite: "lax", path: "/", maxAge: 0 });
  }
  return response;
}

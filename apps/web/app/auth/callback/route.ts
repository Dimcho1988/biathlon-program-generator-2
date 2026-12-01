import { createServerClient } from "@supabase/ssr";
import { NextResponse, type NextRequest } from "next/server";
import { publicOrigin } from "../../../lib/public-origin";
import { supabasePublicConfig } from "../../../lib/supabase/config";

import { INVITE_RETURN_COOKIE, invitePath } from "../../../lib/invite-path";

export async function GET(request: NextRequest) {
  const code = request.nextUrl.searchParams.get("code");
  const appOrigin = publicOrigin(request);
  const invitation = invitePath(request.cookies.get(INVITE_RETURN_COOKIE)?.value);
  const failed = invitation ? `${invitation}?error=callback` : "/login?error=callback";
  const target = new URL(code ? (invitation ?? "/account") : failed, appOrigin);
  const response = NextResponse.redirect(target, 303);
  if (invitation) response.cookies.set(INVITE_RETURN_COOKIE, "", { path: "/auth/callback", maxAge: 0 });
  if (!code) return response;
  const { url, publishableKey } = supabasePublicConfig();
  const supabase = createServerClient(url, publishableKey, {
    cookies: {
      getAll: () => request.cookies.getAll(),
      setAll(cookiesToSet, headers) {
        cookiesToSet.forEach(({ name, value, options }) => response.cookies.set(name, value, options));
        for (const [name, value] of Object.entries(headers)) response.headers.set(name, value);
      },
    },
  });
  const { error } = await supabase.auth.exchangeCodeForSession(code);
  if (error) return NextResponse.redirect(new URL(failed, appOrigin), 303);
  return response;
}

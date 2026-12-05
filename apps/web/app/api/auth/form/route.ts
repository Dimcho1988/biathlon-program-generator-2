import { NextResponse } from "next/server";
import { publicOrigin } from "../../../../lib/public-origin";
import { invitePath } from "../../../../lib/invite-path";
import { POST as passwordLogin } from "../password/route";
import { POST as sendMagicLink } from "../magic-link/route";

// Native form submission also works before React hydrates on a slow connection.
export async function POST(request: Request) {
  const origin = publicOrigin(request);
  if (request.headers.get("origin") !== origin) return new NextResponse(null, { status: 403 });
  const form = await request.formData();
  const kind = form.get("method");
  if (kind !== "email" && kind !== "password") return new NextResponse(null, { status: 400 });
  const inviteId = form.get("inviteId");
  const invitation = invitePath(inviteId);
  let destination = new URL(invitation ?? "/login", origin);
  if (!invitation && form.get("resumeConsent") === "1") {
    const source = URL.parse(request.headers.get("referer") ?? "");
    if (source?.origin === origin && source.pathname === "/connect/chatgpt") destination = source;
  }
  if (!invitation && form.get("reauth") === "1") destination.searchParams.set("reauth", "1");
  const headers = new Headers(request.headers);
  headers.delete("content-length");
  headers.set("Content-Type", "application/json");
  const body = JSON.stringify({ email: form.get("email"), password: form.get("password"), inviteId });
  const forwarded = new Request(request.url, { method: "POST", headers, body });
  const result = kind === "email" ? await sendMagicLink(forwarded) : await passwordLogin(forwarded);
  if (kind === "password" && result.ok) {
    if (destination.pathname === "/login") destination = new URL("/account", origin);
  } else {
    const state = result.ok ? "sent" : result.status === 429 ? "limited" : "error";
    destination.searchParams.set(kind === "email" ? "mail" : "password_status", state);
  }
  const redirect = NextResponse.redirect(destination, 303);
  for (const cookie of result.cookies.getAll()) redirect.cookies.set(cookie);
  redirect.headers.set("Cache-Control", "private, no-store");
  return redirect;
}

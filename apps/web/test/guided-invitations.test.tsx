import { afterEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { NextRequest } from "next/server";
import { createClient } from "../lib/supabase/server";
import { INVITE_RETURN_COOKIE, invitePath } from "../lib/invite-path";
import { POST as createInvite } from "../app/api/account/athlete-invites/route";
import { POST as accept } from "../app/api/account/athlete-invites/accept/route";
import { POST as sendMail } from "../app/api/auth/magic-link/route";
import { GET as resume } from "../app/auth/callback/route";
import { POST as nativeLogin } from "../app/api/auth/form/route";
import { LoginMethods } from "../components/login-methods";
import { PasswordSettings } from "../components/password-settings";
import { POST as setPassword } from "../app/api/account/password/route";
import Join from "../app/join/[id]/page";
import { AthleteInvitations } from "../components/athlete-invitations";
import { createServerClient } from "@supabase/ssr";

vi.mock("../lib/supabase/server", () => ({ createClient: vi.fn() }));
vi.mock("@supabase/ssr", () => ({ createServerClient: vi.fn() }));

const id = "40cdf38f-2988-48a5-b250-937092dc39cd";
const coach = "a6578bc1-c8ff-42fa-8c31-153769156808";
const base = "https://stage.example.test";
const request = (path: string, values: Record<string,string>) => {
  const body = new FormData();
  for (const [k,v] of Object.entries(values)) body.set(k,v);
  return new Request(base+path,{ method:"POST", headers:{ Origin:base }, body });
};
const auth = (signedIn: boolean) => ({ getClaims: vi.fn().mockResolvedValue({data:{claims:signedIn?{sub:coach}:null}}) });
afterEach(() => { vi.clearAllMocks(); vi.unstubAllEnvs(); });

describe("guided invitations", () => {
  it("creates a link for the selected coach and accepts by verified account", async () => {
    const rpc = vi.fn().mockResolvedValue({data:id,error:null});
    vi.mocked(createClient).mockResolvedValue({auth:auth(true),rpc} as never);
    expect((await createInvite(request("/api/account/athlete-invites",{team:id,coach,email:" A@Example.Test "}))).headers.get("location"))
      .toBe(base+"/account?athlete_invite="+id+"#invite-athlete");
    expect(rpc).toHaveBeenCalledWith("create_onflows_athlete_invite",{p_team:id,p_coach:coach,p_email:"a@example.test"});
    expect((await accept(request("/api/account/athlete-invites/accept",{invite_id:id,display_name:" Runner "}))).headers.get("location"))
      .toBe(base+"/join/"+id);
    expect(rpc).toHaveBeenCalledWith("accept_onflows_athlete_invite",{p_invite:id,p_name:"Runner"});
  });

  it("returns email sign-in to the invitation and rejects arbitrary return targets", async () => {
    const signInWithOtp = vi.fn().mockResolvedValue({error:null});
    vi.mocked(createClient).mockResolvedValue({auth:{signInWithOtp}} as never);
    const sent = await sendMail(new Request(base+"/api/auth/magic-link",{method:"POST",headers:{Origin:base,"Content-Type":"application/json"},
      body:JSON.stringify({ email:"runner@example.test", inviteId:id })}));
    expect(sent.cookies.get(INVITE_RETURN_COOKIE)?.value).toBe(id);
    vi.stubEnv("NEXT_PUBLIC_SUPABASE_URL","https://project.supabase.co");
    vi.stubEnv("NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY","test-key");
    vi.mocked(createServerClient).mockReturnValue({auth:{exchangeCodeForSession:vi.fn().mockResolvedValue({error:null})}} as never);
    const cb = new NextRequest(base+"/auth/callback?code=example",{headers:{cookie:`${INVITE_RETURN_COOKIE}=${id}`}});
    expect((await resume(cb)).headers.get("location")).toBe(base+"/join/"+id);
    expect(invitePath("//other.example")).toBeNull();
    expect((await resume(new NextRequest(base+"/auth/callback?code=example"))).headers.get("location")).toBe(base+"/account");
  });

  it("uses POST before hydration and preserves invitation context through native password and email forms", async () => {
    for (const inviteId of [undefined, id]) {
      const html = renderToStaticMarkup(<LoginMethods inviteId={inviteId} />);
      expect(html).toContain('action="/api/auth/form"');
      expect(html).toContain('method="post"');
    }
    const signInWithPassword = vi.fn().mockResolvedValue({ error: null });
    const signInWithOtp = vi.fn().mockResolvedValue({ error: null });
    vi.mocked(createClient).mockResolvedValue({ auth: { signInWithPassword, signInWithOtp } } as never);
    const credentials = { email:"a@example.test", password:"test fixture", inviteId:id };
    const loggedIn = await nativeLogin(request("/api/auth/form",{ ...credentials, method:"password" }));
    expect(loggedIn.headers.get("location")).toBe(base+"/join/"+id);
    const mailed = await nativeLogin(request("/api/auth/form",{ email:credentials.email, inviteId:id, method:"email" }));
    expect(mailed.headers.get("location")).toBe(base+"/join/"+id+"?mail=sent");
    expect(mailed.cookies.get(INVITE_RETURN_COOKIE)?.value).toBe(id);
  });

  it("keeps first-time password setup in the POST body and checks confirmation without JavaScript", async () => {
    const html = renderToStaticMarkup(<PasswordSettings />);
    expect(html).toContain('method="post"');
    expect(html).toContain('action="/api/account/password"');
    const result = await setPassword(request("/api/account/password", {password:"test fixture", confirmation:"different"}));
    expect(result.headers.get("location")).toBe(base+"/account?password_result=mismatch#password-settings");
    expect(createClient).not.toHaveBeenCalled();
  });

  it("keeps a copied link available and distinguishes acceptance from Intervals", () => {
    const html = renderToStaticMarkup(<AthleteInvitations teams={[{id,name:"Team",coaches:[{id:coach,name:"Coach"}]}]} userId={coach}
      invitations={[{id,inviterUserId:coach,inviteeEmail:"a@example.test",organizationId:id,organizationName:"Team",
        role:"ATHLETE",expiresAt:"2026-12-10T12:00:00Z",incoming:false,coachId:coach,accepted:true,intervalsConnected:false}]} />);
    expect(html).toContain("Покани спортист");
    expect(html).toContain("Поканата е приета");
    expect(html).toContain("Няма видима връзка с Intervals.icu");
  });

  it.each([
    [false,false,false,"PENDING",false,"Изпрати защитен линк",false],
    [true,false,true,"PENDING",false,"Текущият акаунт",false],
    [true,true,false,"PENDING",false,"Твоето име",true],
    [true,true,true,"PENDING",false,"Приеми поканата",true],
    [true,true,true,"ACCEPTED",false,"Свържи Intervals.icu",false],
    [true,true,true,"ACCEPTED",true,"Intervals.icu е свързан",false],
  ])("renders sign-in or the correct next step (%s/%s/%s/%s/%s)", async (signed,matches,name,status,connected,expected,canAccept) => {
    const rpc = vi.fn().mockResolvedValue({data:{team:"Team",coach:"Coach",inviter:"Manager",matches,has_name:name,status,connected},error:null});
    vi.mocked(createClient).mockResolvedValue({auth:auth(Boolean(signed)),rpc} as never);
    const html=renderToStaticMarkup(await Join({params:Promise.resolve({id}),searchParams:Promise.resolve({})}));
    expect(html).toContain(expected);
    expect(html.includes('action="/api/account/athlete-invites/accept"')).toBe(canAccept);
  });
});

import "server-only";
import { ReservePromptCards, type ReservePrompt } from "./reserve-prompt-cards";

export async function ReservePromptNotice({alias, actor}: {alias: string; actor: string}) {
  const base = process.env.ONFLOWS_API_BASE_URL;
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!base || !token) return null;
  try {
    const response = await fetch(new URL("/api/v2/athlete/models/segment-reserve-prompts", base), {
      cache: "no-store",
      headers: {Authorization: `Bearer ${token}`, "X-OnFlows-Athlete-Alias": alias, "X-OnFlows-Actor-Id": actor},
      signal: AbortSignal.timeout(6000),
    });
    if (!response.ok) return null;
    const value = await response.json() as {prompts?: ReservePrompt[]};
    if (!Array.isArray(value.prompts) || !value.prompts.length) return null;
    return <ReservePromptCards key={alias} prompts={value.prompts}/>;
  } catch {
    return null;
  }
}

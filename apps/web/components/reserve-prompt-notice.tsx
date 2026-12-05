import "server-only";
import { ReservePromptCards, type ReservePrompt } from "./reserve-prompt-cards";

export async function ReservePromptNotice({alias, actor, sport}: {alias: string; actor: string; sport?: string}) {
  const base = process.env.ONFLOWS_API_BASE_URL;
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!base || !token) return null;
  try {
    const response = await fetch(new URL("/api/v2/athlete/models/segment-reserve-prompts", base), {
      cache: "no-store",
      headers: {Authorization: `Bearer ${token}`, "X-OnFlows-Athlete-Alias": alias, "X-OnFlows-Actor-Id": actor},
      signal: AbortSignal.timeout(15000),
    });
    if (!response.ok) return null;
    const value = await response.json() as {prompts?: ReservePrompt[]};
    if (!Array.isArray(value.prompts)) return null;
    const prompts = sport ? value.prompts.filter(prompt => prompt.sport === sport) : value.prompts;
    return prompts.length ? <ReservePromptCards key={`${alias}:${sport ?? "all"}`} prompts={prompts}/> : null;
  } catch {
    return null;
  }
}

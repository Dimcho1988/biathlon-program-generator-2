import { completedWorkFixture, loadHistoryFixture, recoveryHistoryFixture, trainingStatusFixture, volumeHistoryFixture } from "./fixture";
import { parseCompletedWork, type CompletedWork } from "./completed-work";
import { parseLoadHistory, type LoadHistory } from "./load-history";
import { parseTrainingStatus, type TrainingStatus } from "./training-status";
import { parseRecoveryHistory, type RecoveryHistory } from "./recovery-history";
import { parseVolumeHistory, type VolumeHistory } from "./volume-history";
import {
  parseMesocycleAccentPreferencesResponse,
  parsePlanningMethodology,
  parsePlanningProfileResponse,
  type MesocycleAccentPreferencesResponse,
  type PlanningMethodology,
  type PlanningProfileResponse,
} from "./planning-profile";
import {
  parsePlanningCalendarResponse,
  type PlanningCalendarResponse,
} from "./planning-calendar";
import { markApiUnavailable, waitForApi } from "./api-readiness";
import { API_RATE_LIMIT_MESSAGE } from "./api-wake";
import {
  activityCalendarFixture,
  activityDetailFixture,
  activitySeriesFixture,
  parseActivityCalendar,
  parseActivityDetail,
  parseActivitySeries,
  parseActivityView,
  type ActivityCalendar,
  type ActivityDetail,
  type ActivitySeries,
  type ActivityView,
} from "./activities";
import { parseDashboardView, type DashboardView } from "./dashboard-view";
import { PreparedViewPending } from "./prepared-view";
import { parseSyncState, type SyncState } from "./sync";
import { parseTrainabilityHistory, type TrainabilityHistory } from "./trainability";

// Render Free can take more than 50 seconds to wake the API after inactivity.
// Keep the preview reliable without introducing a paid always-on service.
const TIMEOUT_MS = 75_000;
const DIRECT_WAKE_TIMEOUT_MS = 25_000;
const DIRECT_WAKE_RETRY_DELAY_MS = 2_000;
const DIRECT_WAKE_ATTEMPTS = 3;
export type DataMode = "api" | "fixture";

export async function getSpeedModel(athleteAlias:string,query:Record<string,string>={}) {
  const token=process.env.ONFLOWS_SERVICE_TOKEN;
  if(!token)throw new Error("Server configuration is unavailable");
  const {parseSpeedModel}=await import("./models");
  return parseSpeedModel(await fetchApiResource(`/api/v2/athlete/models/speed?${new URLSearchParams(query)}`,token,athleteAlias));
}

export async function getSpeedPreview(athleteAlias:string,query:Record<string,string>) {
  const token=process.env.ONFLOWS_SERVICE_TOKEN;
  if(!token)throw new Error("Server configuration is unavailable");
  const {parseSpeedPreview}=await import("./speed-tests");
  return parseSpeedPreview(await fetchApiResource(`/api/v2/athlete/models/speed-preview?${new URLSearchParams(query)}`,token,athleteAlias));
}

export async function getSpeedExposure(athleteAlias:string,sport:string) {
  const token=process.env.ONFLOWS_SERVICE_TOKEN;
  if(!token)throw new Error("Server configuration is unavailable");
  return fetchApiResource(`/api/v2/athlete/models/speed-history?${new URLSearchParams({sport})}`,token,athleteAlias);
}

export async function getSpeedLoad(athleteAlias:string,sport?:string,periodStart?:string,periodEnd?:string,asOf?:string) {
  const token=process.env.ONFLOWS_SERVICE_TOKEN;
  if(!token)throw new Error("Server configuration is unavailable");
  const {parseSpeedLoad}=await import("./speed-load");
  const params = new URLSearchParams();
  if(sport) params.set("sport",sport);
  if(periodStart) params.set("period_start",periodStart);
  if(periodEnd) params.set("period_end",periodEnd);
  if(asOf) params.set("as_of",asOf);
  const query = params.size ? `?${params}` : "";
  return parseSpeedLoad(await fetchApiResource(`/api/v2/athlete/models/speed-load${query}`,token,athleteAlias));
}

export async function getResponseHistory(athleteAlias:string,start?:string,end?:string) {
  const {parseResponseHistory} = await import("./response-monitoring");
  const params = new URLSearchParams();
  if (start) params.set("period_start",start);
  if (end) params.set("period_end",end);
  return parseResponseHistory(await fetchApiResource(`/api/v2/athlete/response?${params}`,process.env.ONFLOWS_SERVICE_TOKEN,athleteAlias));
}

export async function getLearningView(athleteAlias: string, days = 30, end?: string) {
  const { parseRecoveryLearningView } = await import("./recovery-learning");
  const params = new URLSearchParams({days:String(days)});
  if (end) params.set("end",end);
  return parseRecoveryLearningView(await fetchApiResource(`/api/v2/athlete/learning?${params}`, process.env.ONFLOWS_SERVICE_TOKEN, athleteAlias));
}
export interface TrainingStatusResult { data: TrainingStatus; mode: DataMode }
export interface AthleteSettings {
  hrmax_effective_from?: string | null;
  age_years?: number | null;
  leading_indicator?: "HEART_RATE" | "SPEED";
  hrmax_source?: "MANUAL" | "TANAKA" | "OBSERVED" | null;
  configured: boolean;
  hr_zone_bounds_bpm: [number, number, number, number, number, number] | null;
  hr_zone_edit_reference_bpm?: number[] | null;
  timezone: string | null;
  hrmax_bpm: number | null;
  hr_zone_source: "MANUAL" | "AUTOMATIC_HRMAX" | null;
  hr_zone_percentages: number[] | null;
  automatic_hr_zone_percentages: number[] | null;
}
export interface ActivityShadowIndexRow {
  activity_ref: string;
  run_key: string;
  created_at?: string;
  vflat_model_version?: string | null;
  hrmod_model_version?: string | null;
  terrain_model_version?: string | null;
}
export interface ActivityShadowIndex {
  schema_version: "activity-shadow-index-v1";
  activities: ActivityShadowIndexRow[];
}

interface ResourceReliabilityOptions {
  actorUserId?: string;
  continueAfterReadinessFailure?: boolean;
  skipReadiness?: boolean;
  timeoutMs?: number;
  attempts?: number;
}

const pause = (milliseconds: number) => new Promise((resolve) => setTimeout(resolve, milliseconds));

export async function fetchApiResource(
  path: string,
  token?: string,
  athleteAlias?: string,
  reliability: ResourceReliabilityOptions = {},
): Promise<unknown> {
  const startedAt = Date.now();
  const baseUrl = process.env.ONFLOWS_API_BASE_URL;
  if (!baseUrl) throw new Error("ONFLOWS_API_BASE_URL не е зададен. Изберете API адрес или explicit fixture режим.");
  let readinessFailed = false;
  if (!reliability.skipReadiness) {
    try {
      await waitForApi(baseUrl);
    } catch (error) {
      if (error instanceof Error && "status" in error && error.status === 429)
        throw new Error(API_RATE_LIMIT_MESSAGE, { cause: error });
      if (!reliability.continueAfterReadinessFailure)
        throw new Error("API услугата не се събуди навреме.", { cause: error });
      readinessFailed = true;
    }
  }

  const readyAt = Date.now();
  // A healthy Render process can still return one transient gateway/store 5xx
  // while several dashboard resources read the same snapshot in parallel.
  // Retry only infrastructure responses; valid 4xx and contract failures still
  // fail immediately.
  const attempts = reliability.attempts ?? DIRECT_WAKE_ATTEMPTS;
  let response: Response | null = null;
  let requestError: unknown;
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    try {
      response = await fetch(new URL(path, baseUrl), {
        signal: AbortSignal.timeout(reliability.timeoutMs ?? (readinessFailed || attempt > 1 ? DIRECT_WAKE_TIMEOUT_MS : TIMEOUT_MS)), cache: "no-store",
        headers: {
          Accept: "application/json",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
          ...(athleteAlias ? { "X-OnFlows-Athlete-Alias": athleteAlias } : {}),
          ...(reliability.actorUserId ? { "X-OnFlows-Actor-Id": reliability.actorUserId } : {}),
        },
      });
      requestError = undefined;
    } catch (error) {
      response = null;
      requestError = error;
    }
    if (response?.status === 503 && response.headers.get("X-OnFlows-Preparation") === "pending")
      throw new PreparedViewPending();
    // A prepared learning report can be pending without an infrastructure failure.
    // Preserve that state before the generic 5xx retry cancels the response body.
    if (response?.status === 503 && path.split("?")[0] === "/api/v2/athlete/learning") {
      const payload = await response.clone().json().catch(() => null) as { detail?: unknown } | null;
      const { LEARNING_PREPARING_MESSAGE, LearningPreparingError } = await import("./recovery-learning");
      if (payload?.detail === LEARNING_PREPARING_MESSAGE) throw new LearningPreparingError();
    }
    const retryableResponse = response !== null && (
      response.status === 502 || response.status === 503 || response.status === 504 ||
      (response.ok && !(response.headers.get("content-type") ?? "").toLowerCase().includes("application/json"))
    );
    if (response && !retryableResponse) break;
    markApiUnavailable(baseUrl);
    await response?.body?.cancel();
    if (attempt < attempts) await pause(DIRECT_WAKE_RETRY_DELAY_MS);
  }
  if (!response)
    throw new Error("API услугата не отговори навреме или не е достъпна.", { cause: requestError });
  if (!response.ok) throw new Error(`API услугата върна грешка (${response.status}).`);
  try {
    const payload = await response.json();
    const finishedAt = Date.now();
    if (finishedAt - startedAt >= 1000) {
      // Timing only: no athlete identifiers, query strings, headers or payloads.
      const resource = path.split("?")[0].replace(/\/activities\/[^/]+/, "/activities/:activity");
      console.info(`onflows_api_read resource=${resource} readiness_ms=${readyAt - startedAt} request_ms=${finishedAt - readyAt}`);
    }
    return payload;
  } catch (error) { throw new Error("API услугата върна невалиден JSON.", { cause: error }); }
}

export async function getTrainabilityHistory(athleteAlias?: string, start?: string, end?: string): Promise<TrainabilityHistory> {
  if (process.env.ONFLOWS_DATA_MODE === "fixture") {
    const { trainabilityFixture } = await import("./trainability-fixture");
    return parseTrainabilityHistory(trainabilityFixture);
  }
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  const query = new URLSearchParams();
  if (start) query.set("period_start", start);
  if (end) query.set("period_end", end);
  return parseTrainabilityHistory(await fetchApiResource(`/api/v2/real/trainability?${query}`, token, athleteAlias));
}

export async function getSyncState(
  athleteAlias?: string,
  options: { direct?: boolean } = {},
): Promise<SyncState> {
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  const payload = await fetchApiResource(
    "/api/v2/real/sync-status",
    token,
    athleteAlias,
    { skipReadiness: options.direct ?? false, timeoutMs: 10_000, attempts: 1 },
  );
  return parseSyncState(payload);
}

export async function getDashboardView(
  athleteAlias?: string,
  periodStart?: string,
  periodEnd?: string,
): Promise<DashboardView> {
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  const query = new URLSearchParams();
  if (periodStart) query.set("period_start", periodStart);
  if (periodEnd) query.set("period_end", periodEnd);
  const suffix = query.size > 0 ? `?${query.toString()}` : "";
  return parseDashboardView(await fetchApiResource(
    `/api/v2/real/dashboard-view${suffix}`,
    token,
    athleteAlias,
  ));
}

export async function getTrainingStatus(athleteAlias?: string): Promise<TrainingStatusResult> {
  if (process.env.ONFLOWS_DATA_MODE === "fixture")
    return { data: parseTrainingStatus(trainingStatusFixture), mode: "fixture" };
  const real = process.env.ONFLOWS_API_RESOURCE === "real";
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (real && !token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  const payload = await fetchApiResource(real ? "/api/v2/real/training-status" : "/api/v1/demo/training-status", token, athleteAlias);
  return { data: parseTrainingStatus(payload), mode: "api" };
}

export async function getLoadHistory(athleteAlias?: string): Promise<LoadHistory | null> {
  if (process.env.ONFLOWS_DATA_MODE === "fixture") return parseLoadHistory(loadHistoryFixture);
  if (process.env.ONFLOWS_API_RESOURCE !== "real") return null;
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  return parseLoadHistory(await fetchApiResource("/api/v2/real/load-history", token, athleteAlias));
}

export async function getCompletedWork(athleteAlias?: string, periodStart?: string, periodEnd?: string): Promise<CompletedWork | null> {
  if (process.env.ONFLOWS_DATA_MODE === "fixture") return parseCompletedWork(completedWorkFixture);
  if (process.env.ONFLOWS_API_RESOURCE !== "real") return null;
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  const query = new URLSearchParams();
  if (periodStart) query.set("period_start", periodStart);
  if (periodEnd) query.set("period_end", periodEnd);
  const suffix = query.size > 0 ? `?${query.toString()}` : "";
  return parseCompletedWork(await fetchApiResource(`/api/v2/real/completed-work${suffix}`, token, athleteAlias));
}

export async function getVolumeHistory(athleteAlias?: string): Promise<VolumeHistory | null> {
  if (process.env.ONFLOWS_DATA_MODE === "fixture") return parseVolumeHistory(volumeHistoryFixture);
  if (process.env.ONFLOWS_API_RESOURCE !== "real") return null;
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  return parseVolumeHistory(await fetchApiResource("/api/v2/real/volume-history", token, athleteAlias));
}

export async function getRecoveryHistory(athleteAlias?: string): Promise<RecoveryHistory | null> {
  if (process.env.ONFLOWS_DATA_MODE === "fixture") return parseRecoveryHistory(recoveryHistoryFixture);
  if (process.env.ONFLOWS_API_RESOURCE !== "real") return null;
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  return parseRecoveryHistory(await fetchApiResource("/api/v2/real/recovery-history", token, athleteAlias));
}

export async function getAthleteSettings(athleteAlias: string): Promise<AthleteSettings> {
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  const payload = await fetchApiResource("/api/v2/athlete/settings", token, athleteAlias);
  if (typeof payload !== "object" || payload === null || !("configured" in payload) || typeof payload.configured !== "boolean")
    throw new Error("API услугата върна невалидни настройки на спортиста.");
  const bounds = "hr_zone_bounds_bpm" in payload ? payload.hr_zone_bounds_bpm : null;
  const timezone = "timezone" in payload ? payload.timezone : null;
  const hrmax = "hrmax_bpm" in payload ? payload.hrmax_bpm : null;
  const source = "hr_zone_source" in payload ? payload.hr_zone_source : (payload.configured ? "MANUAL" : null);
  const percentages = "hr_zone_percentages" in payload ? payload.hr_zone_percentages : null;
  const reference = "hr_zone_edit_reference_bpm" in payload ? payload.hr_zone_edit_reference_bpm : null;
  if (reference !== null && (!Array.isArray(reference) || reference.length !== 4
    || !reference.every((value, i) => Number.isInteger(value) && value >= 30 && value <= 240 && (i === 0 || value > reference[i - 1]))))
    throw new Error("Невалидни изходни пулсови граници.");
  const automaticPercentages = "automatic_hr_zone_percentages" in payload ? payload.automatic_hr_zone_percentages : null;
  if (bounds !== null && (!Array.isArray(bounds) || bounds.length !== 6 || !bounds.every((value) => Number.isInteger(value))))
    throw new Error("API услугата върна невалидни HR граници.");
  if (timezone !== null && typeof timezone !== "string")
    throw new Error("API услугата върна невалидна часова зона.");
  if (hrmax !== null && (!Number.isInteger(hrmax) || Number(hrmax) < 30 || Number(hrmax) > 240))
    throw new Error("API услугата върна невалиден HRmax.");
  if (source !== null && source !== "MANUAL" && source !== "AUTOMATIC_HRMAX")
    throw new Error("API услугата върна невалиден произход на HR зоните.");
  const validPercentages = (values: unknown): values is number[] => Array.isArray(values) && values.length === 6
    && values.every((value, index) => typeof value === "number" && Number.isFinite(value) && value > 0 && value <= 100 && (index === 0 || value > values[index - 1])) && values[5] === 100;
  if ((percentages !== null && !validPercentages(percentages))
    || (automaticPercentages !== null && !validPercentages(automaticPercentages))
    || (source === "AUTOMATIC_HRMAX" && (percentages === null || hrmax === null)))
    throw new Error("API услугата върна невалидна схема за HR зоните.");
  return { configured: payload.configured, hr_zone_edit_reference_bpm: reference, hr_zone_bounds_bpm: bounds as AthleteSettings["hr_zone_bounds_bpm"], timezone, hrmax_bpm: hrmax as number | null,
    age_years: "age_years" in payload && typeof payload.age_years === "number" ? payload.age_years : null,
    leading_indicator: "leading_indicator" in payload && payload.leading_indicator === "SPEED" ? "SPEED" : "HEART_RATE",
    hrmax_source: "hrmax_source" in payload ? payload.hrmax_source as AthleteSettings["hrmax_source"] : null,
    hrmax_effective_from: "hrmax_effective_from" in payload && typeof payload.hrmax_effective_from === "string" ? payload.hrmax_effective_from : null,
    hr_zone_source: source, hr_zone_percentages: percentages as number[] | null, automatic_hr_zone_percentages: automaticPercentages as number[] | null };
}

export async function getActivityShadowIndex(
  athleteAlias: string,
): Promise<ActivityShadowIndex> {
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  const payload = await fetchApiResource(
    "/api/v2/real/activity-shadows",
    token,
    athleteAlias,
  );
  if (
    typeof payload !== "object" || payload === null ||
    !("activities" in payload) || !Array.isArray(payload.activities)
  ) throw new Error("API услугата върна невалиден shadow index.");
  return payload as ActivityShadowIndex;
}

export async function getActivityShadow(
  athleteAlias: string,
  activityRef: string,
): Promise<Record<string, unknown>> {
  if (process.env.ONFLOWS_DATA_MODE === "fixture") {
    const timeseries = activitySeriesFixture.series.map((row) => ({
      ...row,
      speed_raw_kmh: row.speed_kmh,
      vflat_b65_kmh: row.speed_kmh === null ? null : row.speed_kmh * 1.04,
      hr_raw_bpm: row.hr_bpm,
      hr_clean_bpm: row.hr_bpm,
      hrmod_candidate_bpm: row.hr_bpm === null ? null : row.hr_bpm + 2,
      hrmod_final_bpm: row.hr_bpm === null ? null : row.hr_bpm + 1.2,
      grade_raw_pct: row.grade_pct,
      grade_smoothed_pct: row.grade_pct,
      added_bpm: 1.2,
      removed_bpm: 0,
      receiver_flag: false,
      donor_flag: false,
    }));
    return {
      schema_version: "activity-shadow-derived-v3",
      experimental: true,
      affects_canonical_load: false,
      vflat_model_version: "vflat_b65_dynamic_v3",
      vflat_config_version: "vflat_b65_config_v3",
      sprint_str_model_version: "vflat_sprint_str_v1",
      sprint_str_config_version: "vflat_sprint_str_config_v1",
      hrmod_model_version: "hrmod_mirror_area_shift_v9",
      hrmod_config_version: "hrmod_config_v9",
      terrain_model_version: "terrain_downhill_donor_exclusion_v4",
      timeseries,
      segments_15s: [],
      sprint_str_summary: { candidate_count: 0, candidate_active_seconds: 0, affects_canonical_load: false, double_counts_hr_zones: false },
      sprint_str_intervals: [],
      hrmod_waves: [],
      zone_summary: [],
      diagnostics: { hrmod: { corrected_wave_count: 0 } },
    };
  }
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  if (!/^(?:shadow-|act_)[a-f0-9]{32}$/.test(activityRef))
    throw new Error("Невалиден shadow activity reference.");
  const path = activityRef.startsWith("act_")
    ? `/api/v2/real/activities/${encodeURIComponent(activityRef)}/shadow`
    : `/api/v2/real/activity-shadow?activity_ref=${encodeURIComponent(activityRef)}`;
  const payload = await fetchApiResource(
    path,
    token,
    athleteAlias,
  );
  if (typeof payload !== "object" || payload === null)
    throw new Error("API услугата върна невалиден shadow резултат.");
  return payload as Record<string, unknown>;
}

export async function getActivityCalendar(
  athleteAlias?: string,
  periodStart?: string,
  periodEnd?: string,
): Promise<ActivityCalendar> {
  if (process.env.ONFLOWS_DATA_MODE === "fixture") return activityCalendarFixture;
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  const query = new URLSearchParams();
  if (periodStart) query.set("period_start", periodStart);
  if (periodEnd) query.set("period_end", periodEnd);
  const suffix = query.size ? `?${query.toString()}` : "";
  return parseActivityCalendar(await fetchApiResource(`/api/v2/real/activities${suffix}`, token, athleteAlias));
}

export async function getActivityDetail(
  activityRef: string,
  athleteAlias?: string,
): Promise<ActivityDetail> {
  if (!/^act_[a-f0-9]{32}$/.test(activityRef)) throw new Error("Невалиден activity reference.");
  if (process.env.ONFLOWS_DATA_MODE === "fixture") {
    const selected = activityCalendarFixture.activities.find((activity) => activity.activity_ref === activityRef);
    return selected ? { ...activityDetailFixture, ...selected, activity_ref: selected.activity_ref } : activityDetailFixture;
  }
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  return parseActivityDetail(await fetchApiResource(
    `/api/v2/real/activities/${encodeURIComponent(activityRef)}`,
    token,
    athleteAlias,
    { continueAfterReadinessFailure: true },
  ));
}

export async function getActivitySeries(
  activityRef: string,
  athleteAlias?: string,
): Promise<ActivitySeries | null> {
  if (process.env.ONFLOWS_DATA_MODE === "fixture") return { ...activitySeriesFixture, activity_ref: activityRef };
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  try {
    return parseActivitySeries(await fetchApiResource(
      `/api/v2/real/activities/${encodeURIComponent(activityRef)}/series`,
      token,
      athleteAlias,
      { continueAfterReadinessFailure: true },
    ));
  } catch (error) {
    if (error instanceof Error && error.message.includes("(404)")) return null;
    throw error;
  }
}

export async function getActivityView(
  activityRef: string,
  athleteAlias?: string,
): Promise<ActivityView> {
  if (!/^act_[a-f0-9]{32}$/.test(activityRef)) throw new Error("Невалиден activity reference.");
  if (process.env.ONFLOWS_DATA_MODE === "fixture") {
    const selected = activityCalendarFixture.activities.find((activity) => activity.activity_ref === activityRef);
    const activity = selected
      ? { ...activityDetailFixture, ...selected, activity_ref: selected.activity_ref }
      : { ...activityDetailFixture, activity_ref: activityRef };
    const shadow = activity.shadow_available ? await getActivityShadow("", activityRef) : null;
    return parseActivityView({
      schema_version: "activity-view-v1",
      generation_id: null,
      revision: 0,
      analysis_as_of: null,
      activated_at: null,
      activity,
      series: { ...activitySeriesFixture, activity_ref: activity.activity_ref },
      shadow,
    });
  }
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  return parseActivityView(await fetchApiResource(
    `/api/v2/real/activities/${encodeURIComponent(activityRef)}/view`,
    token,
    athleteAlias,
    { continueAfterReadinessFailure: true },
  ));
}

export async function getAthletePlanningProfile(athleteAlias: string): Promise<PlanningProfileResponse> {
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  return parsePlanningProfileResponse(
    await fetchApiResource("/api/v2/athlete/planning-profile", token, athleteAlias),
  );
}

export async function getPlanningMethodology(athleteAlias: string): Promise<PlanningMethodology> {
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  return parsePlanningMethodology(
    await fetchApiResource("/api/v2/planning/methodology", token, athleteAlias),
  );
}

export async function getMesocycleAccentPreferences(
  athleteAlias: string,
): Promise<MesocycleAccentPreferencesResponse> {
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  return parseMesocycleAccentPreferencesResponse(
    await fetchApiResource(
      "/api/v2/athlete/mesocycle-accent-preferences",
      token,
      athleteAlias,
    ),
  );
}

export async function getPlanningCalendar(
  athleteAlias: string,
): Promise<PlanningCalendarResponse> {
  const token = process.env.ONFLOWS_SERVICE_TOKEN;
  if (!token) throw new Error("ONFLOWS_SERVICE_TOKEN не е зададен на Next.js server.");
  return parsePlanningCalendarResponse(
    await fetchApiResource(
      "/api/v2/athlete/planning-calendar",
      token,
      athleteAlias,
    ),
  );
}

export async function getEnergyHistory(athleteAlias:string,start?:string,end?:string){
 const {parseEnergy}=await import('./energy');
 const params=new URLSearchParams();if(start)params.set('period_start',start);if(end)params.set('period_end',end);
 return parseEnergy(await fetchApiResource(`/api/v2/athlete/energy?${params}`,process.env.ONFLOWS_SERVICE_TOKEN,athleteAlias));
}

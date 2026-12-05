import { Suspense } from "react";
import { ReservePromptNotice } from "../components/reserve-prompt-notice";
import { getAthleteSettings, getCompletedWork, getDashboardView, getLoadHistory, getRecoveryHistory, getSyncState, getTrainingStatus, getVolumeHistory, type TrainingStatusResult } from "../lib/api";
import type { CompletedWork } from "../lib/completed-work";
import type { LoadHistory } from "../lib/load-history";
import type { RecoveryHistory } from "../lib/recovery-history";
import type { VolumeHistory } from "../lib/volume-history";
import { SyncActionForm } from "../components/sync-action-form";
import Link from "next/link";
import { Dashboard } from "../components/dashboard";
import { ErrorState } from "../components/error-state";
import { multiProfileMode } from "../lib/athlete-session";
import { AthleteSettingsForm } from "../components/athlete-settings-form";
import type { SyncState } from "../lib/sync";
import { syncInProgress } from "../lib/sync";
import { SyncPendingState } from "../components/sync-pending-state";
import { currentAccountDisplayName } from "../lib/account-profile";
import { currentAccountRoles, currentAuthorizedAthlete } from "../lib/account-access";
import { dashboardView } from "../lib/dashboard-navigation";
import { speedLoadCacheScope } from "../lib/speed-load-scope";
import { API_RATE_LIMIT_MESSAGE } from "../lib/api-wake";

type PageResult =
  | { ok: true; value: TrainingStatusResult; completedWork: CompletedWork | null; loadHistory: LoadHistory | null; recoveryHistory: RecoveryHistory | null; volumeHistory: VolumeHistory | null; generationId?: string | null; generationRevision?: number; generationActivatedAt?: string | null; completedWorkMessage?: string; loadHistoryMessage?: string; recoveryHistoryMessage?: string; volumeHistoryMessage?: string }
  | { ok: false; message: string };

const notices: Record<string, string> = {
  connected: "Intervals профилът е свързан защитено. Стартирайте първото обновяване.",
  error: "Свързването с Intervals не завърши. Опитайте отново.",
  "error-callback": "Intervals върна непълен или отказан OAuth отговор. Опитайте свързването отново.",
  "error-state": "Защитената OAuth заявка е изтекла или вече е използвана. Стартирайте ново свързване.",
  "error-exchange": "Intervals не издаде валиден read-only достъп. Опитайте свързването отново.",
  "error-permissions": "Intervals не предостави всички необходими права само за четене.",
  "error-binding": "Този Intervals профил вече е свързан с друга защитена сесия.",
  "error-identity": "Не успяхме да създадем защитена самоличност за спортиста. Опитайте отново.",
  "error-storage": "Защитеното хранилище временно не е достъпно. Опитайте отново.",
  "error-authorization": "Свързването не можа да бъде записано. Опитайте отново.",
  "error-session": "Intervals потвърди достъпа, но защитената сесия не беше създадена.",
  "connect-error": "Връзката с OAuth услугата не е достъпна в момента.",
  "connect-start-error": "OAuth връзката с Intervals не стартира. Опитайте отново.",
  "session-error": "Intervals потвърди връзката, но защитената сесия не беше създадена.",
  "refresh-error": "Обновяването не завърши успешно. Последният валиден анализ е запазен.",
  refreshed: "Реалните данни са обновени успешно.",
  "recovery-restored": "Товарното възстановяване е преизчислено и възстановено успешно.",
  "session-required": "Свържете Intervals профила, за да отворите неговите данни.",
};

const settingsNotices: Record<string, string> = {
  saved: "Индивидуалните настройки са запазени. При промяна на максималния пулс или зоните анализът се преизчислява автоматично във фонов режим.",
  invalid: "Въведете нарастващи пулсови граници в показаните диапазони. При промяна от избрана дата проверете дали тя е в последните 12 месеца.",
  error: "Настройките не бяха запазени. Опитайте отново.",
  forbidden: "Този профил е достъпен само за преглед. Главният треньор може да даде право за редакция.",
};

const syncNotices: Record<string, string> = {
  queued: "Обновяването е добавено към опашката и ще продължи във фонов режим.",
  coalesced: "За този профил вече има активно обновяване; използваме същата задача.",
  "enqueue-error": "Не успяхме да потвърдим новата заявка. Проверяваме запазения статус, без да стартираме автоматично второ обновяване.",
};

const profileNotices: Record<string, string> = {
  selected: "Избраният профил на спортист е активен.",
};

export default async function Page({ searchParams }: { searchParams: Promise<{ view?: string; intervals?: string; settings?: string; sync?: string; profile?: string; wake?: string; report_start?: string; report_end?: string; report_source?: string }> }) {
  const query = await searchParams;
  const view = dashboardView(query.view);
  let result: PageResult;
  const integrationActions = process.env.ONFLOWS_API_RESOURCE === "real";
  const multiProfile = integrationActions && multiProfileMode();
  const [athleteAccess, accountDisplayName, accountRoles] = multiProfile
    ? await Promise.all([currentAuthorizedAthlete(), view === "details" ? currentAccountDisplayName() : null, view === "details" ? currentAccountRoles() : []])
    : [null, null, []];
  const athleteAlias = athleteAccess?.athleteAlias ?? null;

  if (multiProfile && !athleteAlias) {
    const notice = query.intervals ? notices[query.intervals] : undefined;
    return <ErrorState
      message="Няма избран достъпен профил на спортист."
      integrationActions
      profileSelectionAvailable
      refreshAvailable={false}
      notice={notice}
    />;
  }

  // The dashboard includes physiological results inside training status as
  // well as recovery history. Gate the complete aggregate before any fetch.
  if (multiProfile && !athleteAccess?.canViewRecovery) {
    return <ErrorState message="Нямате достъп до физиологичните данни на този профил. Споделената програма е достъпна от „Седмична програма“." refreshAvailable={false} />;
  }

  if (query.settings === "edit" && multiProfile && athleteAlias) {
    if (!athleteAccess?.canEditPlan) return <ErrorState
      message="Нямаш право да променяш зоните и HRmax на този спортист."
      profileSelectionAvailable
      retryAvailable
    />;
    let settings: Awaited<ReturnType<typeof getAthleteSettings>> | null = null;
    let settingsError: string | null = null;
    try {
      settings = await getAthleteSettings(athleteAlias);
    } catch (error) {
      settingsError = error instanceof Error ? error.message : "Настройките на профила не са достъпни.";
    }
    if (!settings) {
      return <ErrorState
        message={settingsError ?? "Настройките на профила не са достъпни."}
        integrationActions={integrationActions}
        connectAvailable={false}
        retryAvailable
        notice={settingsNotices.error}
      />;
    }
    return <AthleteSettingsForm
      editing
      initialBounds={settings.hr_zone_bounds_bpm}
      initialReference={settings.hr_zone_edit_reference_bpm}
      initialTimezone={settings.timezone}
      initialHrmax={settings.hrmax_bpm}
      initialSource={settings.hr_zone_source}
      initialPercentages={settings.hr_zone_percentages}
      initialAge={settings.age_years}
      initialIndicator={settings.leading_indicator}
      initialHrmaxSource={settings.hrmax_source}
      initialEffectiveFrom={settings.hrmax_effective_from}
      automaticPercentages={settings.automatic_hr_zone_percentages}
    />;
  }

  let syncState: SyncState | null = null;
  let syncStatusUnavailable = false;
  if (integrationActions) {
    const [viewResult, syncResult] = await Promise.allSettled([
      getDashboardView(athleteAlias ?? undefined, view === "report" ? query.report_start : undefined, view === "report" ? query.report_end : undefined),
      getSyncState(athleteAlias ?? undefined),
    ]);
    if (syncResult.status === "fulfilled") syncState = syncResult.value;
    else syncStatusUnavailable = true;
    const trainingStatus = viewResult.status === "fulfilled" ? viewResult.value.training_status : null;
    if (viewResult.status === "fulfilled" && trainingStatus) {
      const view = viewResult.value;
      result = {
        ok: true,
        value: { data: trainingStatus, mode: "api" },
        completedWork: view.completed_work,
        loadHistory: view.load_history,
        recoveryHistory: view.recovery_history,
        volumeHistory: view.volume_history,
        generationId: view.generation_id,
        generationRevision: view.revision,
        generationActivatedAt: view.activated_at,
        completedWorkMessage: view.completed_work ? undefined : "Отчетът за извършеното натоварване не е наличен в активната версия.",
        loadHistoryMessage: view.load_history ? undefined : "Историята на натоварването не е налична в активната версия.",
        recoveryHistoryMessage: view.recovery_history ? undefined : "Recovery историята изисква ново обновяване.",
        volumeHistoryMessage: view.volume_history ? undefined : "Обемната история не е налична в активната версия.",
      };
    } else {
      const error = viewResult.status === "rejected" ? viewResult.reason : null;
      result = {
        ok: false,
        message: error instanceof Error ? error.message : "Все още няма активна версия на тренировъчния анализ.",
      };
    }
  } else {
    const [statusResult, completedWorkResult, historyResult, recoveryResult, volumeResult] = await Promise.allSettled([
      getTrainingStatus(athleteAlias ?? undefined),
      getCompletedWork(athleteAlias ?? undefined, query.report_start, query.report_end),
      getLoadHistory(athleteAlias ?? undefined),
      getRecoveryHistory(athleteAlias ?? undefined),
      getVolumeHistory(athleteAlias ?? undefined),
    ]);
    if (statusResult.status === "fulfilled") {
      result = {
        ok: true,
        value: statusResult.value,
        completedWork: completedWorkResult.status === "fulfilled" ? completedWorkResult.value : null,
        loadHistory: historyResult.status === "fulfilled" ? historyResult.value : null,
        recoveryHistory: recoveryResult.status === "fulfilled" ? recoveryResult.value : null,
        volumeHistory: volumeResult.status === "fulfilled" ? volumeResult.value : null,
        completedWorkMessage: completedWorkResult.status === "rejected" ? (completedWorkResult.reason instanceof Error ? completedWorkResult.reason.message : "Отчетът за извършеното натоварване не е достъпен.") : undefined,
        loadHistoryMessage: historyResult.status === "rejected" ? (historyResult.reason instanceof Error ? historyResult.reason.message : "Историята на натоварването не е достъпна.") : undefined,
        recoveryHistoryMessage: recoveryResult.status === "rejected" ? (recoveryResult.reason instanceof Error ? recoveryResult.reason.message : "Recovery историята не е достъпна.") : undefined,
        volumeHistoryMessage: volumeResult.status === "rejected" ? (volumeResult.reason instanceof Error ? volumeResult.reason.message : "Обемната история не е достъпна.") : undefined,
      };
    } else {
      const error = statusResult.reason;
      result = {
        ok: false,
        message: error instanceof Error ? error.message : "Възникна неочаквана грешка.",
      };
    }
  }

  const settingsNotice = query.settings ? settingsNotices[query.settings] : undefined;
  let athleteSettingsRequired = false;
  let automaticPercentages: number[] | null = null;
  if (!result.ok && multiProfile && athleteAlias && result.message !== API_RATE_LIMIT_MESSAGE && result.message !== "API услугата не се събуди навреме.") {
    try {
      const settings = await getAthleteSettings(athleteAlias);
      athleteSettingsRequired = !settings.configured;
      automaticPercentages = settings.automatic_hr_zone_percentages;
    } catch {
      // Keep the normal API error visible when the settings service is unavailable.
    }
  }
  if (athleteSettingsRequired)
    return <AthleteSettingsForm notice={settingsNotice} automaticPercentages={automaticPercentages} />;

  if (!result.ok && syncState?.state === "SUCCEEDED" && syncState.stage === "NO_ACTIVITIES" && syncState.active_generation_id === null)
    return <main className="state-page"><h1>Профилът е свързан</h1>
      <p>Все още няма записани тренировки. След първата тренировка в Intervals обновете данните.</p>
      <div className="integration-actions"><SyncActionForm /><Link className="text-action" href="/planning">Профил за планиране</Link></div>
    </main>;

  if (!result.ok && syncState && syncInProgress(syncState) && syncState.active_generation_id === null)
    return <SyncPendingState state={syncState} />;

  const integrationNotice = query.intervals === "connected" && result.ok && result.loadHistory
    ? undefined
    : query.intervals ? notices[query.intervals] : undefined;
  const syncNotice = query.sync ? syncNotices[query.sync] : undefined;
  const profileNotice = query.profile ? profileNotices[query.profile] : undefined;
  const notice = settingsNotice ?? syncNotice ?? profileNotice ?? integrationNotice ?? (syncStatusUnavailable && result.ok ? "Статусът на обновяването временно не е достъпен; показваме последната активна версия." : undefined);
  return result.ok
    ? <>{athleteAccess?.isOwner && athleteAccess.actorUserId && view !== "report" &&
        <Suspense fallback={null}><ReservePromptNotice alias={athleteAccess.athleteAlias} actor={athleteAccess.actorUserId}/></Suspense>}
      <Dashboard speedCacheScope={athleteAccess?.canViewRecovery ? speedLoadCacheScope(athleteAccess) : undefined} canViewSpeed={athleteAccess?.canViewRecovery ?? false} reportSource={query.report_source === "speed" ? "speed" : "hr"} view={view} reportStart={query.report_start} reportEnd={query.report_end} {...result.value} completedWork={result.completedWork} loadHistory={result.loadHistory} recoveryHistory={result.recoveryHistory} volumeHistory={result.volumeHistory} generationId={result.generationId} generationRevision={result.generationRevision} generationActivatedAt={result.generationActivatedAt} syncState={syncState} completedWorkMessage={result.completedWorkMessage} loadHistoryMessage={result.loadHistoryMessage} recoveryHistoryMessage={result.recoveryHistoryMessage} volumeHistoryMessage={result.volumeHistoryMessage} integrationActions={integrationActions} sessionActions={multiProfile} athleteCanEdit={athleteAccess?.canEditPlan ?? false} accountDisplayName={accountDisplayName} accountRoles={accountRoles} athleteDisplayName={athleteAccess?.displayName} notice={notice} /></>
    : <ErrorState
      message={result.message}
      syncState={syncState}
      integrationActions={integrationActions}
      connectAvailable={!multiProfile || !athleteAlias}
      retryAvailable={Boolean(multiProfile && athleteAlias)}
      notice={notice}
    />;
}

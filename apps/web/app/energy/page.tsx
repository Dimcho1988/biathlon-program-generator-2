import { currentAuthorizedAthlete } from "../../lib/account-access";
import { getEnergyHistory } from "../../lib/api";
import { ErrorState } from "../../components/error-state";
import { EnergyDashboard } from "../../components/energy-dashboard";
import type { EnergyHistory } from "../../lib/energy";
import "./energy.css";
export const dynamic = "force-dynamic";
export default async function EnergyPage({
  searchParams,
}: {
  searchParams: Promise<{ start?: string; end?: string; view?: string }>;
}) {
  const access = await currentAuthorizedAthlete();
  if (!access || !access.canViewRecovery)
    return (
      <ErrorState
        message="Влезте и изберете спортист със споделени данни за възстановяване."
        refreshAvailable={false}
      />
    );
  const q = await searchParams;
  let data: EnergyHistory;
  try {
    data = await getEnergyHistory(access.athleteAlias, q.start, q.end);
    const { projectEnergy } = await import("../../lib/energy");
    data = projectEnergy(data, access.isOwner || access.canViewPlan === true);
    if (q.view === "forecast" && !q.start && !q.end && data.tomorrow && data.forecast_until) {
      const start = data.tomorrow, end = data.forecast_until;
      data = { ...data, period_start: start, period_end: end,
        days: data.days.filter(day => start <= day.day && day.day <= end) };
    }
  } catch (e) {
    return (
      <ErrorState
        message={
          e instanceof Error
            ? e.message
            : "Енергийният отчет временно е недостъпен."
        }
        retryAvailable
        retryHref="/energy"
      />
    );
  }
  return (
    <main className="energy-page">
      <header>
        <p className="eyebrow">
          {access.displayName} · {data.timezone}
        </p>
        <h1>Енергия и хранене</h1>
        <p>Оценен разход по участъци и хранителни цели за избрания ден.</p>
      </header>
      <EnergyDashboard
        key={`${access.athleteAlias}:${data.today}:${data.period_start}:${data.period_end}`}
        data={data}
        canEdit={access.isOwner || access.canEditPlan}
      />
    </main>
  );
}

// @vitest-environment jsdom
import { describe, it, expect, vi } from "vitest";
import React, {act} from "react";
import {createRoot} from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { parseEnergy, projectEnergy, type EnergyHistory, type EnergyDay } from "../lib/energy";
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
vi.mock("next/link", () => ({
  default: ({ children, ...props }: React.ComponentProps<"a">) => (
    <a {...props}>{children}</a>
  ),
}));
import { EnergyDashboard } from "../components/energy-dashboard";
const zero = {
  kcal: 0,
  carbohydrate_kcal: 0,
  fat_kcal: 0,
  protein_kcal: 0,
  carbohydrate_g: 0,
  fat_g: 0,
  protein_g: 0,
};
const data: EnergyHistory = {
  schema_version: "energy-constrained-cubic-v1",
  period_start: "2026-11-14",
  period_end: "2026-11-14",
  today: "2026-11-19",
  timezone: "Europe/Vienna",
  profile: null,
  profile_revision: 0,
  profiles: [],
  assumptions: ["Оценка"],
  references: [],
  days: [
    {
      day: "2026-11-14",
      activities: [],
      weight_kg: null,
      activity: zero,
      outside: null,
      total: null,
      accounted: zero,
      coverage_percent: null,
      status: "PARTIAL",
      reason: "Липсват данни",
      resting_basis: "MISSING_PROFILE",
      targets: null,
    },
  ],
};
describe("energy review", () => {
  it.each([277.5, -277.5])("shows tomorrow's target and signed correction %s without future expenditure", (correction) => {
    const tomorrow = "2026-11-20";
    const forecast = { ...data.days[0], day: tomorrow, status: "FORECAST", weight_kg: 70,
      targets: { kcal: 3000 + correction, protein_g: 112, protein_g_per_kg: 1.6,
        energy_kcal_per_kg: (3000 + correction) / 70, protein_basis: "SEVEN_DAY_ENERGY_RULE" as const,
        carbohydrate_g: 350, fat_g: 130, allocation_note: "Работна препоръка" },
      nutrition_basis: { version: "nutrition-seven-day-quarter-v1", status: "AVAILABLE" as const,
        target_day: tomorrow, provisional: true, window_start: "2026-11-12", window_end: "2026-11-18",
        available_days: 7, missing_days: [], mean_expenditure_kcal: 3000,
        last_day_expenditure_kcal: 3000 + correction * 4, deviation_percent: correction / 7.5,
        deviation_kcal: correction * 4, nonprotein_carbohydrate_fraction: .6, weight_kg: 70, history: [],
        correction_factor: .25, correction_kcal: correction, notes: ["Предварителна цел"],
        food_preferences: { preferences: "", allergies: "" } } };
    const html = renderToStaticMarkup(<EnergyDashboard canEdit data={{ ...data, tomorrow,
      period_end: tomorrow, days: [...data.days, forecast] }} />);
    expect(html).toContain("Хранителна цел за утре");
    expect(html).toContain((3000 + correction).toLocaleString("bg-BG", {maximumFractionDigits: 0}));
    expect(html).toContain(`корекция: ${correction > 0 ? "+" : ""}${correction.toLocaleString("bg-BG", {maximumFractionDigits: 0})} kcal`);
    expect(html).toContain("7/7 дни");
    expect(html).toContain("Предварителна цел");
    expect(html).toContain(`/assistant?energy_date=${tomorrow}`);
    expect(html).toMatch(/name="effective_from"[^>]*value="2026-11-19"/);
    expect(html).not.toContain("Оценен разход до момента");
    expect(html).not.toContain("Подробности за тренировките");
  });
  it("keeps the saved report visible during refresh with its timestamp and explicit date", () => {
    const html = renderToStaticMarkup(<EnergyDashboard canEdit data={{ ...data, tomorrow: data.days[0].day,
      preparation: { status: "UPDATING", prepared_at: "2026-11-13T20:00:00Z",
        evaluated_on: "2026-11-13", reason: "DAY_CHANGED" } }} />);
    expect(html).toContain("Обновява се.");
    expect(html).toContain("2026-11-13T20:00:00Z");
    expect(html).toContain("Дневни стойности");
    expect(html).toContain("Провери отново");
    expect(html).not.toContain("Хранителна цел за утре");
  });
  it("does not display incomplete totals as zero or offer calorie targets", () => {
    const html = renderToStaticMarkup(
      <EnergyDashboard data={data} canEdit={false} />,
    );
    expect(html).toContain("Няма пълна дневна оценка");
    expect(html).not.toContain("Ориентир за прием");
    expect(html).toContain("disabled");
    expect(html).toContain("/assistant?energy_date=2026-11-14");
  });
  it("rejects incompatible report shapes", () => {
    expect(() => parseEnergy({ days: [] })).toThrow();
    expect(parseEnergy(data)).toBe(data);
  });
  it("opens the seven-day target view and excludes private plan summaries", () => {
    const basis: NonNullable<EnergyDay["nutrition_basis"]> = {
      version: "nutrition-seven-day-history-anchor-v4", status: "AVAILABLE", target_day: "2026-11-20",
      provisional: true, window_start: "2026-11-12", window_end: "2026-11-18", available_days: 7,
      missing_days: [], mean_expenditure_kcal: 2700, last_day_expenditure_kcal: 2700,
      deviation_kcal: 0, deviation_percent: 0, correction_factor: .25, correction_kcal: 0,
      nonprotein_carbohydrate_fraction: null, weight_kg: 70, history: [], notes: [],
      food_preferences: { allergies: "ядки", preferences: "" }, anchor_source: "HISTORICAL_MEAN", forecast_role: "INFORMATION_ONLY",
      forecast: { source: "PLANNED_TRAINING", plan_revision: 4, kcal: 2800, outside_kcal: 2000,
        activity_kcal: 800, duration_s: 3600, sessions: [{title:"Private session", sport:"Run",zone:"Z2",duration_min:60,kcal:800,methods:["PLANNED_HR"]}] }
    };
    const report = { ...data, tomorrow: "2026-11-20", forecast_until: "2026-11-26",
      period_start: "2026-11-20", period_end: "2026-11-26",
      days: [{ ...data.days[0], day: "2026-11-20", status: "FORECAST", nutrition_basis: basis }] };
    const projected = projectEnergy(report, false);
    expect(projected.days[0].nutrition_basis?.forecast).not.toHaveProperty("sessions");
    expect(projected.days[0].nutrition_basis?.forecast).not.toHaveProperty("plan_revision");
    expect(report.days[0].nutrition_basis.forecast?.sessions).toHaveLength(1);
    const html = renderToStaticMarkup(<EnergyDashboard data={projected} canEdit={false}/>);
    expect(html).toContain("Прогноза за следващите 7 дни");
    expect(html).toContain('href="/energy?view=forecast"');
    expect(html).toContain('max="2026-11-26"');
    expect(html).toContain("Прогнозен разход");
    expect(html).toContain("Отделна прогноза по плана");
    expect(html).toContain("Основа — среден разход за 7 дни");
    expect(html).toContain("не променя автоматично хранителната цел");
    expect(html).not.toContain("Общ дневен разход");
    expect(html).toMatch(/value="kcal" selected=""/);
  });
  it("shows one dietary protein target and never the oxidation amount", () => {
    const accounted = { kcal: 2400, carbohydrate_kcal: 1200, fat_kcal: 900, protein_kcal: 300,
      carbohydrate_g: 300, fat_g: 100, protein_g: 75 };
    const day = { ...data.days[0], accounted, outside: accounted, weight_kg: 67,
      energy_sources: { resting_outside_kcal: 1800, movement_outside_kcal: 600, activity_kcal: 0 },
      targets: { kcal: null, protein_g: 120.6, protein_g_per_kg: 1.8, energy_kcal_per_kg: null,
        protein_basis: "INCOMPLETE_DAY_FALLBACK" as const, carbohydrate_g: null, fat_g: null, allocation_note: "Резервна цел" } };
    const html = renderToStaticMarkup(<EnergyDashboard canEdit={false} data={{ ...data, days: [day] }} />);
    expect(html).toContain("Дневни калории и хранителни цели");
    expect(html).toContain("Частична сума");
    expect(html).toContain((2400).toLocaleString("bg-BG"));
    expect(html).toContain("121");
    expect(html).toContain("Изчаква пълен дневен отчет");
    expect(html).not.toContain("75 / 300");
    expect(html).not.toContain("Окислени белтъчини");
  });
  it("labels strength as a session estimate and collapses the details", () => {
    const activity = { ...zero, kcal: 260, carbohydrate_kcal: 124, fat_kcal: 124, protein_kcal: 12,
      carbohydrate_g: 31, fat_g: 124 / 9, protein_g: 3 };
    const day = { ...data.days[0], activity, accounted: activity, estimated_activity_seconds: 3600,
      activities: [{ ...activity, activity_ref: "strength", sport: "WeightTraining", duration_s: 3600,
        coverage_percent: 0, timeline: [], method: "STRENGTH_MET" as const, met: 3.5, above_rest_kcal: 190 }] };
    const html = renderToStaticMarkup(<EnergyDashboard canEdit={false} data={{ ...data, days: [day] }} />);
    expect(html).toContain("Силова тренировка");
    expect(html).toContain("приблизително по 3,5 MET");
    expect(html).toContain("260");
    expect(html).toContain('<details class="energy-panel"><summary>Подробности за тренировките');
    expect(html).not.toContain("покритие 0%");
  });
  it("uses existing inputs without requiring duplicate entries", () => {
    const profile = { effective_from: "2026-11-14", sex: "FEMALE" as const, weight_kg: 67,
      height_cm: 170, birth_year: 1990, resting_kcal: null, outside_factor: 1.2,
      outside_cho_fraction: 0.5, preferences: "", allergies: "" };
    const html = renderToStaticMarkup(<EnergyDashboard canEdit data={{ ...data, profile, profile_missing: [],
      days: [{ ...data.days[0], weight_kg: 67 }] }} />);
    expect(html).toContain("Лични данни · използват се наличните");
    expect(html).toContain("Автоматично · 67");
    expect(html).not.toContain("Липсващи данни:");
    expect(html).not.toMatch(/name="weight_kg"[^>]*required/);
    expect(html).toContain('name="outside_factor"');
  });
});


it("keeps partial substrate trends and saves the outside factor without re-entering body data", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const fetcher = vi.fn().mockResolvedValue({ok: true, json: async () => ({saved: true})});
  vi.stubGlobal("fetch", fetcher);
  const div = document.createElement("div"), root = createRoot(div);
  try {
    const accounted = {...zero, kcal: 2400, carbohydrate_g: 300, fat_g: 100};
    await act(async () => root.render(<EnergyDashboard canEdit data={{...data, days: [{...data.days[0], accounted, outside: accounted}]}}/>));
    const select = [...div.querySelectorAll("select")].find(s => s.querySelector('option[value="fuel_g"]'))!;
    await act(async () => {select.value="fuel_g"; select.dispatchEvent(new Event("change", {bubbles:true}));});
    expect(div.querySelector('.energy-daybar')?.getAttribute('aria-label')).toContain("Въглехидрати 300 g · Мазнини 100 g");
    const form = div.querySelector<HTMLFormElement>(".energy-form")!;
    form.querySelector<HTMLInputElement>('input[name="outside_factor"]')!.value = "1.4";
    await act(async () => {form.dispatchEvent(new Event("submit", {bubbles:true, cancelable:true}));});
    expect(JSON.parse(fetcher.mock.calls[0][1].body)).toMatchObject({outside_factor:1.4, sex:null, weight_kg:null,
      height_cm:null, birth_year:null, effective_from:"2026-11-14", expected_revision:0});
    expect(div.textContent).toContain("Настройките са записани.");
  } finally {await act(async () => root.unmount()); vi.unstubAllGlobals();}
});

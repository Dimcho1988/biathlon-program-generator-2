// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { ReservePromptCards } from "../components/reserve-prompt-cards";
import { saveModel } from "../lib/models";

const router = vi.hoisted(() => ({refresh: vi.fn()}));
vi.mock("next/navigation", () => ({useRouter: () => router}));
vi.mock("../lib/models", () => ({saveModel: vi.fn()}));

it("links to the exact activity and hides it after a persisted skip", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.mocked(saveModel).mockResolvedValue({saved: true, entry_key: "skip", revision: 1});
  const container = document.createElement("div");
  const root = createRoot(container);
  try {
    await act(async () => root.render(<ReservePromptCards prompts={[{
      activity_ref: "act_test", source_run_key: "source", sport: "Run", day: "2026-12-04",
      name: "Бягане", points: [{start_s: 30, end_s: 150, duration_s: 120}],
    }]} />));
    expect(container.querySelector("a")?.getAttribute("href")).toBe("/speed?sport=Run&activity_ref=act_test&notice=reserve#candidate-act_test");
    await act(async () => container.querySelector("button")?.click());
    expect(saveModel).toHaveBeenCalledWith("segment-reserve", expect.objectContaining({
      activity_ref: "act_test", sport: "Run", skip_activity: true, reserve_s: null,
    }));
    expect(container.querySelector("aside")).toBeNull();
    expect(router.refresh).toHaveBeenCalled();
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

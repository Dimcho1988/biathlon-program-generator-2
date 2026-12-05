// @vitest-environment jsdom
import {act} from "react";
import {createRoot} from "react-dom/client";
import {expect, it, vi} from "vitest";
import {NotificationSections, type NotificationItem} from "../components/notification-sections";
import {saveModel} from "../lib/models";

const router = vi.hoisted(() => ({refresh: vi.fn()}));
vi.mock("next/navigation", () => ({useRouter: () => router}));
vi.mock("../lib/models", () => ({saveModel: vi.fn()}));

it("preserves a deferred invitation and its exact evaluation link in history", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.mocked(saveModel).mockResolvedValue({saved: true, entry_key: "skip", revision: 1});
  const node = document.createElement("div");
  const root = createRoot(node);
  const item: NotificationItem = {activity_ref: "act_test", source_run_key: "run",
    day: "2026-12-04", name: "Hochfilzen", sport: "NordicSki", editable: true,
    status: "pending", answered_count: 0, points: [{start_s: 0, end_s: 30, duration_s: 15}]};
  try {
    await act(async () => root.render(<NotificationSections items={[item]}/>));
    const pending = node.querySelector("section[aria-labelledby=pending-notifications]")!;
    expect(pending.textContent).toContain("Hochfilzen");
    await act(async () => pending.querySelector("button")!.click());
    expect(saveModel).toHaveBeenCalledWith("segment-reserve", expect.objectContaining({reserve_s: null, skip_activity: true}));
    expect(pending.textContent).not.toContain("Hochfilzen");
    const history = node.querySelector("section[aria-labelledby=previous-notifications]")!;
    expect(history.textContent).toContain("Hochfilzen");
    expect(history.textContent).toContain("Пропуснато");
    expect(history.querySelector("a")?.getAttribute("href")).toBe("/speed?sport=NordicSki&activity_ref=act_test&notice=reserve#candidate-act_test");
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

// @vitest-environment jsdom
import React, {act} from "react";
import {createRoot} from "react-dom/client";
import {afterEach, expect, it, vi} from "vitest";
import {SegmentReserve} from "../components/segment-reserve";
import {saveModel, type SpeedCandidate} from "../lib/models";

const refresh = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({useRouter: () => ({refresh})}));
vi.mock("../lib/models", () => ({saveModel: vi.fn()}));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

it.each([0, 1, 2])("acknowledges a %s second answer without waiting for the next curve", async (seconds) => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  const point = {
    duration_s:60, start_s:0, end_s:60, speed_kmh:22.7,
  } as SpeedCandidate;
  let finish!: (value: {saved: boolean; revision: number}) => void;
  vi.mocked(saveModel).mockImplementation(() => new Promise(resolve => {finish = resolve}));
  await act(async () => root.render(<SegmentReserve point={point} sport="Run" activity="candidate" source="revision" canReport />));
  const input = host.querySelector('input')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, String(seconds));
    input.dispatchEvent(new Event("input", {bubbles:true}));
  });
  await act(async () => host.querySelector('form')!.dispatchEvent(new Event("submit", {bubbles:true, cancelable:true})));
  expect(saveModel).toHaveBeenCalledWith("segment-reserve", expect.objectContaining({reserve_s:seconds}));
  expect(host.textContent).toContain("Записва се");
  expect(refresh).not.toHaveBeenCalled();
  await act(async () => finish({saved:true, revision:1}));
  expect(host.querySelector('[role="status"]')?.textContent).toBe("Оценката е записана.");
  expect(host.textContent).toContain(`резерв ${seconds} сек.`);
  expect(refresh).toHaveBeenCalledTimes(1);
  await act(async () => root.unmount());
  host.remove();
});

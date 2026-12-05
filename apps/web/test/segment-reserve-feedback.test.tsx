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


it("saves and revokes explicit regression confirmation without requiring reserve seconds", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  const point = {duration_s:60, start_s:0, end_s:60, speed_kmh:22.7} as SpeedCandidate;
  vi.mocked(saveModel).mockResolvedValueOnce({saved:true, revision:1}).mockResolvedValueOnce({saved:true, revision:2});
  await act(async () => root.render(<SegmentReserve point={point} sport="Run" activity="candidate" source="revision" canReport />));
  const confirm = host.querySelector<HTMLInputElement>('input[type="checkbox"]')!;
  const submit = host.querySelector<HTMLButtonElement>('button[type="submit"]')!;
  expect(confirm.checked).toBe(false);
  expect(submit.disabled).toBe(true);
  await act(async () => confirm.click());
  expect(submit.disabled).toBe(false);
  await act(async () => submit.click());
  expect(saveModel).toHaveBeenLastCalledWith("segment-reserve",
    expect.objectContaining({reserve_s:null, regression_confirmed:true, expected_revision:0}));
  expect(host.querySelector('[role="status"]')?.textContent).toBe("Отсечката е потвърдена за регресията.");
  await act(async () => confirm.click());
  await act(async () => submit.click());
  expect(saveModel).toHaveBeenLastCalledWith("segment-reserve",
    expect.objectContaining({reserve_s:null, regression_confirmed:false, expected_revision:1}));
  expect(host.querySelector('[role="status"]')?.textContent).toBe("Потвърждението за регресията е отменено.");
  await act(async () => root.unmount());
  host.remove();
});


it("excludes a point and offers undo without editing the saved reserve", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  const point = {duration_s:60, start_s:0, end_s:60, speed_kmh:22.7, reserve_s:2,
    reserve_revision:5, regression_confirmed:true} as SpeedCandidate;
  vi.mocked(saveModel).mockResolvedValueOnce({saved:true, revision:6}).mockResolvedValueOnce({saved:true, revision:7});
  await act(async () => root.render(<SegmentReserve point={point} sport="Run" activity="candidate" source="revision" canReport />));
  const button = () => host.querySelector<HTMLButtonElement>('button[type="button"]')!;
  expect(button().textContent).toBe("Изключи от регресията");
  await act(async () => button().click());
  expect(saveModel).toHaveBeenLastCalledWith("segment-reserve",
    expect.objectContaining({reserve_s:null, regression_rejected:true, expected_revision:5}));
  expect(button().textContent).toBe("Отмени изключването");
  expect(host.querySelector("form")).toBeNull();
  await act(async () => button().click());
  expect(saveModel).toHaveBeenLastCalledWith("segment-reserve",
    expect.objectContaining({reserve_s:null, regression_rejected:false, expected_revision:6}));
  expect(host.textContent).toContain("резерв 2 сек.");
  await act(async () => root.unmount());
  host.remove();
});

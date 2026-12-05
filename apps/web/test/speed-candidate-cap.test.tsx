import {renderToStaticMarkup} from "react-dom/server";
import {expect,it,vi} from "vitest";
import {SpeedCandidateList} from "../components/speed-candidate-list";
import type {SpeedModel} from "../lib/models";

vi.mock("next/navigation", () => ({useRouter: () => ({refresh: () => {}})}));

const points = Array.from({length:10}, (_,i) => ({
  start_s:i, end_s:i+120, duration_s:120, speed_kmh:20+i, status:"CANDIDATE" as const,
  coverage_percent:100, difference_percent:1, reference_kmh:20,
  training_representative:[0,4,9].includes(i),
}));
const model = {sport:"NordicSki", tests:[], candidate_activities:[{
  activity_ref:"act_x", day:"2026-12-04", name:"Hochfilzen Биатлон", source_run_key:"source", points,
}]} satisfies Pick<SpeedModel, "sport" | "tests" | "candidate_activities">;

it.each(["NordicSki","RollerSki","Run"])("counts only the three fitted points for %s", sport => {
  const html=renderToStaticMarkup(<SpeedCandidateList model={{...model,sport}} canEdit={false}/>);
  expect(html).toContain("Hochfilzen Биатлон · 3 отсечки");
  expect(html).not.toContain("Hochfilzen Биатлон · 10 отсечки");
  expect(html.match(/от началото/g)).toHaveLength(3);
});
it("does not hide ordinary test suggestions for unsupported sports", () => {
  const html=renderToStaticMarkup(<SpeedCandidateList model={{...model,sport:"Ride"}} canEdit={false}/>);
  expect(html).toContain("Hochfilzen Биатлон · 10 отсечки");
});

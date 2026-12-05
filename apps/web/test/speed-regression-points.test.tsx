// @vitest-environment jsdom
import React,{act} from "react";
import {createRoot} from "react-dom/client";
import {expect,it,vi} from "vitest";
import {regressionPoints,RegressionMarkers,RegressionPointControls} from "../components/speed-regression-points";
import type {SpeedCandidate} from "../lib/models";

const base:SpeedCandidate={start_s:1,end_s:150,duration_s:120,speed_kmh:24,reference_kmh:22,difference_percent:9,coverage_percent:98,status:"CANDIDATE",training_representative:true};
const fixture={training_adjustment:{days:1,window_days:60,point_count:9,base_weight:10},candidate_activities:[{
  activity_ref:"act_test",source_run_key:"source",day:"2026-12-04",name:"Пробна тренировка",
  points:[base,{...base,start_s:160,end_s:310,reserve_s:0},
    {...base,start_s:320,end_s:470,reserve_s:2,estimated_duration_s:118,estimated_speed_kmh:24*120/118},
    {...base,start_s:473,end_s:495,regression_rejected:true},
    {...base,start_s:500,end_s:650,training_representative:false},
    {...base,start_s:660,end_s:810,status:"OBSERVATION"} as SpeedCandidate],
}]};

it("uses only fitted points and keeps measured and estimated coordinates distinct",()=>{
  const list=regressionPoints(fixture);
  expect(list.map(p=>[p.duration,p.speed,p.shifted])).toEqual([[120,24,false],[120,24,false],[118,24*120/118,true]]);
  expect(list[2]).toMatchObject({measuredDuration:120,measuredSpeed:24,reserve:2});
  expect(regressionPoints({...fixture,training_adjustment:null})).toEqual([]);
});

it("draws the effective coordinates and allows touch and select access",async()=>{
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT",true);
  const list=regressionPoints(fixture);
  const select=vi.fn();
  const container=document.createElement("div");
  const root=createRoot(container);
  try {
    await act(async()=>root.render(<><svg><RegressionMarkers points={list} active={list[2].id} x={d=>d} y={v=>v} onSelect={select}/></svg><RegressionPointControls points={list} active={list[2]} sport="Run" shown onToggle={()=>{}} onSelect={select}/></>));
    expect(container.querySelectorAll("g[data-regression-markers] > g")).toHaveLength(3);
    const marker=container.querySelectorAll("g[data-regression-markers] > g")[2];
    expect(marker.getAttribute("transform")).toBe(`translate(118 ${24*120/118})`);
    expect(marker.querySelector("path")).not.toBeNull();
    await act(async()=>marker.dispatchEvent(new MouseEvent("click",{bubbles:true})));
    expect(select).toHaveBeenCalledWith(list[2].id);
    expect(container.querySelectorAll("select option")).toHaveLength(4);
    expect(container.textContent).toContain("Измерено:");
    expect(container.textContent).toContain("резерв 2 сек.");
    expect(container.querySelector("a")?.getAttribute("href")).toBe("/speed?sport=Run&activity_ref=act_test#candidate-act_test");
  } finally {
    await act(async()=>root.unmount());
    vi.unstubAllGlobals();
  }
});

import type {WellnessCoverageDiagnostics} from "./recovery-history";
import type {SpeedRole} from "./speed-basis";
export const MODEL_ZONES = ["Z1","Z2","Z3","Z4","Z5","STR"] as const;
export type ModelZone = typeof MODEL_ZONES[number];
export interface ZoneConfig {duration_coefficient:number;shape:number;sensitivity:number;initial_daily_min:number}
export interface RecoveryConfig {expected_revision:number;zones:Record<ModelZone,ZoneConfig>}
interface Baseline {recovery_basis?:"CAPACITY_Q"|"LEGACY_E";baseline_daily_min:number;baseline_raw_daily_min:number|null;history_days:number;baseline_source:"NO_HISTORY"|"NO_ZONE_LOAD"|"SHORT_HISTORY"|"SPARSE_ZONE_HISTORY"|"PERSONAL"}
export interface RecoveryDataQuality {
  complete:boolean;missing_days:number;partial_activities:number;expected_days:number;covered_days:number;
  readiness_available?:boolean;readiness_basis?:"RECORDED_LOAD"|"ESTIMATED_LOAD"|"UNAVAILABLE";estimated?:boolean;
  recorded_seconds?:number|null;unknown_seconds?:number|null;paused_seconds?:number|null;coverage_percent?:number|null;
  issues?:Array<{activity_ref:string|null;date:string|null;sport:string|null;reason:string}>;
  estimation?:{policy:string;version:string;supported:boolean;estimated_minutes:number;estimated_activity_count:number;unresolved_activity_count:number;missing_calendar_days:string[]}|null;
}
export interface RecoveryV2 {
  schema_version:"recovery-history-v2";athlete_id:string;period_start:string;period_end:string;as_of:string;
  basis:"load-only";time_resolution:"calendar-day";ready_threshold_percent:90;
  model:{algorithm_version:"recovery-daily-e-biexponential-v2"|"recovery-daily-e-biexponential-v2.1"|"recovery-daily-e-biexponential-v2.2"|"recovery-daily-e-biexponential-v2.3"|"recovery-capacity-biexponential-v2.4";parameter_version:string;parameter_fingerprint:string;practical_full_recovery_percent:90};
  config_revision:number;settings:Record<ModelZone,ZoneConfig>;
  current:Array<Baseline & {zone:ModelZone;readiness_percent:number;residual_fatigue:number;days_to_practical_recovery:number}>;
  daily:Array<Baseline & {date:string;zone:ModelZone;readiness_before_percent:number;readiness_after_percent:number;residual_fatigue_after:number;impulse:number;effective_load:number;isolated_days_to_90:number;residual_fatigue_now?:number|null;shape_used?:number|null;direct_load?:number|null;depletion_fraction?:number|null;capacity_estimated?:boolean;exhaustion_multiplier?:number|null}>;
  forecast:Array<{zone:ModelZone;days:number;readiness_percent:number}>;
  source_as_of:string;source_stale:boolean;warnings:string[];
  data_quality?:RecoveryDataQuality|null;
  wellness_diagnostics?:WellnessCoverageDiagnostics|null;
}
const finite=(v:unknown):v is number=>typeof v==="number"&&Number.isFinite(v);
export function parseRecoveryV2(value:unknown):RecoveryV2 {
  const r=value as RecoveryV2;
  if(!r || r.schema_version!=="recovery-history-v2" || r.ready_threshold_percent!==90 || r.basis!=="load-only"
    || r.time_resolution!=="calendar-day" || !r.model || !["recovery-daily-e-biexponential-v2","recovery-daily-e-biexponential-v2.1","recovery-daily-e-biexponential-v2.2","recovery-daily-e-biexponential-v2.3","recovery-capacity-biexponential-v2.4"].includes(r.model.algorithm_version)
    || r.model.practical_full_recovery_percent!==90 || !Number.isInteger(r.config_revision)
    || !Array.isArray(r.current)||r.current.length!==6||!Array.isArray(r.daily)||!Array.isArray(r.forecast)||!r.settings) throw new Error("Невалиден Recovery v2 модел.");
  for(const [i,c] of r.current.entries()) {
    if(c.zone!==MODEL_ZONES[i]||!finite(c.readiness_percent)||c.readiness_percent<0||c.readiness_percent>100
      ||!finite(c.residual_fatigue)||c.residual_fatigue<0||!finite(c.days_to_practical_recovery)||c.days_to_practical_recovery<0
      ||Math.abs(c.readiness_percent-Math.max(0,100-c.residual_fatigue))>.001
      ||!finite(c.baseline_daily_min)||c.baseline_daily_min<=0) throw new Error("Несъгласувана готовност.");
    const s=r.settings[c.zone];
    if(!s||!Object.values(s).every(v=>finite(v)&&v>0)||s.shape<1||s.shape>10)throw new Error("Невалидни коефициенти.");
    if(["recovery-daily-e-biexponential-v2.2","recovery-daily-e-biexponential-v2.3"].includes(r.model.algorithm_version)
      && ((c.baseline_raw_daily_min!==null&&(!finite(c.baseline_raw_daily_min)||c.baseline_raw_daily_min<0))
        ||Math.abs(c.baseline_daily_min-s.initial_daily_min-(c.baseline_raw_daily_min??0))>.001))
      throw new Error("Несъгласувана базова добавка.");
  }
  for(const p of r.forecast) if(!MODEL_ZONES.includes(p.zone)||!finite(p.days)||p.days<0||!finite(p.readiness_percent)||p.readiness_percent<0||p.readiness_percent>100)throw new Error("Невалидна възстановителна крива.");
  for(const d of r.daily) if(!MODEL_ZONES.includes(d.zone)||!/^\d{4}-\d{2}-\d{2}$/.test(d.date)||!finite(d.readiness_after_percent)||d.readiness_after_percent<0||d.readiness_after_percent>100)throw new Error("Невалидна история на възстановяването.");
  if(["recovery-daily-e-biexponential-v2.3","recovery-capacity-biexponential-v2.4"].includes(r.model.algorithm_version) && r.daily.some(d=>!finite(d.shape_used)||d.shape_used<1||d.shape_used>5))throw new Error("Невалидна динамична стръмност.");
  if(r.model.algorithm_version==="recovery-capacity-biexponential-v2.4") {
    for(const d of r.daily) if(d.recovery_basis==="CAPACITY_Q" &&
      (!finite(d.direct_load)||d.direct_load<0||!finite(d.depletion_fraction)||d.depletion_fraction<0
       ||!finite(d.exhaustion_multiplier)||Math.abs(d.exhaustion_multiplier-(.8+.6*Math.max(0,Math.min(.5,d.depletion_fraction-.5))))>1e-9))
      throw new Error("Невалидна оценка на изчерпването.");
    for(const c of r.current) if(c.recovery_basis==="CAPACITY_Q" &&
      Math.abs(c.baseline_daily_min-((c.baseline_raw_daily_min??0)>0?c.baseline_raw_daily_min!:r.settings[c.zone].initial_daily_min))>.001)
      throw new Error("Несъгласувана среднодневна база Q.");
  }
  const quality=r.data_quality;
  if(quality!=null){
    if(quality.issues!==undefined&&(!Array.isArray(quality.issues)||quality.issues.some(issue=>!issue||typeof issue.reason!=="string"
      ||[issue.activity_ref,issue.date,issue.sport].some(value=>value!==null&&typeof value!=="string"))))throw new Error("Невалидно описание на липсващия товар.");
    if(typeof quality.complete!=="boolean"||![quality.missing_days,quality.partial_activities,quality.expected_days,quality.covered_days].every(v=>Number.isInteger(v)&&v>=0)
      ||quality.covered_days>quality.expected_days)throw new Error("Невалидно покритие за възстановяването.");
    for(const value of [quality.recorded_seconds,quality.unknown_seconds,quality.paused_seconds,quality.coverage_percent])if(value!=null&&(!finite(value)||value<0))throw new Error("Невалидно покритие за възстановяването.");
    if((quality.coverage_percent??0)>100||(quality.recorded_seconds!=null&&quality.unknown_seconds!=null&&quality.unknown_seconds>quality.recorded_seconds+.001))throw new Error("Несъгласувано покритие за възстановяването.");
    if(quality.readiness_available!==undefined||quality.readiness_basis!==undefined||quality.estimated!==undefined){
      if(typeof quality.readiness_available!=="boolean"||typeof quality.estimated!=="boolean"||!["RECORDED_LOAD","ESTIMATED_LOAD","UNAVAILABLE"].includes(quality.readiness_basis??""))throw new Error("Невалиден произход на възстановяването.");
      const estimated=quality.estimation;
      if(estimated!=null&&(typeof estimated.policy!=="string"||typeof estimated.version!=="string"||typeof estimated.supported!=="boolean"
        ||!finite(estimated.estimated_minutes)||estimated.estimated_minutes<0||![estimated.estimated_activity_count,estimated.unresolved_activity_count].every(v=>Number.isInteger(v)&&v>=0)
        ||!Array.isArray(estimated.missing_calendar_days)||!estimated.missing_calendar_days.every(day=>typeof day==="string"&&/^\d{4}-\d{2}-\d{2}$/.test(day))))throw new Error("Невалидна оценка на липсващия товар.");
      if(quality.readiness_basis==="ESTIMATED_LOAD"&&(!quality.readiness_available||!quality.estimated||!estimated?.supported||quality.missing_days!==0||estimated.unresolved_activity_count!==0||estimated.missing_calendar_days.length!==0))throw new Error("Неподкрепена моделна оценка за възстановяването.");
      if(quality.readiness_basis==="RECORDED_LOAD"&&(!quality.readiness_available||quality.estimated||!quality.complete))throw new Error("Несъгласуван отчетен товар за възстановяването.");
      if(quality.readiness_basis==="UNAVAILABLE"&&(quality.readiness_available||quality.estimated))throw new Error("Несъгласувана наличност на възстановяването.");
    }
  }
  return r;
}
export type CurveEvidence = "TRAINING_ESTIMATE"|"MEASURED"|"INTERPOLATED"|"EXTRAPOLATED"|"ESTIMATED"|"INITIAL_HEURISTIC_ESTIMATE";
export interface CurveMetadata {speed_role?:SpeedRole;mode:string;absolute_speed_available:boolean;measured_window_s?:[number,number]|null;cap_percent?:number|null;limited_tails?:("SHORT"|"LONG")[];reasons?:string[]}
export interface PreliminaryCapacity {status:string;anchors:Array<{zone:string;duration_s:number;duration_min_s:number;duration_max_s:number;duration_position:number;duration_source:string;measured_weekly_q:number|null;hr_bpm:number|null;speed_kmh:number|null}>;warnings:string[]}
export type AccountingPrediction = Omit<Prediction,"duration_s"|"distance_m"|"evidence"> & {duration_s:null;distance_m:null;evidence:"ACCOUNTING_PROFILE_ESTIMATE";capacity_reason:string};
export interface Prediction {base_speed_kmh?:number;speed_role?:SpeedRole;duration_s:number;speed_kmh:number;distance_m:number;estimated_hr_bpm:number|null;evidence?:CurveEvidence;capped?:boolean;hr_prediction_source?:string|null;hr_prediction_reason?:string|null;zone?:string|null}
export interface DosingModel {
  model_version:string;status:"AVAILABLE"|"UNAVAILABLE";reason?:string|null;
  weights:{index:number;tests:number};weight_basis:string;is_maximal_test:false;use:"METHOD_DOSING";
  points:Array<{duration_s:number;speed_kmh:number;distance_m:number;index_speed_kmh:number;test_speed_kmh:number;estimated_hr_bpm:number|null}>;
  hr_model:HrModel|null;speed_zones:SpeedZoneProfile|null;
  zone_comparison?:Array<{zone:string;hr_bpm:number;duration_s:number|null;index_speed_kmh:number|null;test_speed_kmh:number|null;speed_kmh:number}>;
}
export interface StandardizedCS {status:string;speed_kmh?:number;d_prime_m?:number;difference_percent?:number|null;uses_extrapolation?:boolean;points:Array<{duration_s:number;speed_kmh:number;evidence:string}>}
export interface SpeedZoneProfile {cs_kmh?:number;hr_policy?:{sport_zone_bounds_bpm:number[]};speed_role?:SpeedRole;is_estimated?:boolean;v10?:{status:string;speed_kmh:number|null;evidence?:string;extrapolated?:boolean|null;start_type?:"STANDING"|"FLYING"|"UNKNOWN";reason?:string};status:string;zones:Array<{zone:string;low_kmh:number;high_kmh:number|null;source:string;upper_percent_cs?:number|null}>;note?:string}
export interface SpeedTest {kind:"SPEED_TEST";entry_key:string;revision:number;recorded_at:string;payload:{activity_ref?:string;source?:"MANUAL"|"CANDIDATE";candidate_end_s?:number;source_run_key?:string;test_id?:string;name?:string;flat_terrain?:true;start_type?:"STANDING"|"FLYING"|"UNKNOWN";measurement_input?:"DISTANCE"|"SPEED";distance_m?:number;start_s:number;duration_s:number;speed_kmh:number;day:string;sport:string;enabled:boolean;use_for_cs:boolean;maximal:boolean;test_mode?:"STRICT"|"EXPLORATORY";exploratory_confirmed?:boolean;measured_duration_s?:number;comparable:true;conditions:string;coverage_percent:number|null}}
export interface HrModel {speed_role?:SpeedRole;curve_duration_range_s?:number[];curve_speed_range_kmh?:number[];conflicting_zones?:string[][];model_version:string;hr_range_bpm:number[];speed_range_kmh:number[];zones:Array<{zone:string;hr_bpm:number;duration_s:number|null;duration_min_s:number;duration_max_s:number;speed_kmh:number;source:string;reason:string|null;index:number|null;count:number;candidate_speed_kmh?:number|null;candidate_duration_s?:number|null;candidate_reason?:string}>}
export interface FunctionalProfilePoint {
  duration_s:number;speed_kmh:number;reference_speed_kmh:number;difference_percent:number;shape_difference_percent:number;
  evidence:"MEASURED_TEST"|"TEST_SUPPORTED_ESTIMATE"|"EXTRAPOLATED"|"ESTIMATED";extrapolation_capped:boolean;used_for_shape:boolean;
}
export interface FunctionalProfile {
  schema_version:"athlete-functional-profile-v1";status:"UNAVAILABLE"|"ESTIMATED"|"SINGLE_TEST"|"TEST_SUPPORTED";
  overall_level:{ratio_to_reference:number;difference_percent:number;basis:"REAL_TESTS"|"ESTIMATED_FIXED_DURATIONS";duration_range_s:[number,number]}|null;
  shape:{status:"INSUFFICIENT_REAL_TESTS"|"TEST_SUPPORTED_WINDOW";orientation:"LONGER_DURATION_ADVANTAGE"|"SHORTER_DURATION_ADVANTAGE"|"NO_RELATIVE_DIFFERENCE"|null;endurance_contrast_percent:number|null;test_duration_range_s:[number,number]|null;accepted_test_count:number;uncertainty:"NOT_QUANTIFIED"}|null;
  points:FunctionalProfilePoint[];test_points:FunctionalProfilePoint[];
  training_context:{source:string;unit?:"EQUIVALENT_MINUTES";zones:Array<{zone:string;weekly_minutes:number|null;share_percent:number|null}>;interpretation:"ASSOCIATION_ONLY";hypotheses:string[]};warnings:string[];
}
export interface SpeedCandidate {
  training_representative?:boolean; regression_confirmed?:boolean; regression_rejected?:boolean; reserve_revision?:number; reserve_s?:number;
  estimated_duration_s?:number; estimated_speed_kmh?:number;
  start_s:number; end_s:number; duration_s:number; speed_kmh:number; reference_kmh:number;
  difference_percent:number; coverage_percent:number; status:"CANDIDATE"|"OBSERVATION";
  repeat?:{start_s:number;end_s:number;speed_kmh:number};
}
export interface SpeedModel {
  training_adjustment?:{days:number;window_days:number;point_count:number;base_weight:number;extrapolation?:{corridor_fraction:number;short:string;long:string}}|null;
  candidate_activities?:Array<{activity_ref:string;source_run_key:string;day:string;name:string;points:SpeedCandidate[]}>;
}
export interface SpeedModel {boundary_test_keys?:string[];dosing_model?:DosingModel;speed_zones?:SpeedZoneProfile;hr_zone_source?:"MANUAL"|"AUTOMATIC_HRMAX";test_window?:{start:string;end:string};index_window?:{start:string;end:string;days:number;last_activity_date:string|null};hr_model?:HrModel|null;index_admission?:{activities:number;excluded:number;refresh_required:number;used?:number;incompatible?:number};volume_position_basis?:string;schema_version:"speed-model-v1";model_version:string;sport:string;sports:string[];activities:Array<{activity_ref:string;name:string;day:string;sport:string;elapsed_s?:number|null}>;status:"CALIBRATED"|"PRELIMINARY"|"INITIAL_HEURISTIC"|"UNAVAILABLE"|"REFERENCE_ONLY"|"CONFLICTING_TESTS";curve_metadata?:CurveMetadata;functional_profile?:FunctionalProfile;preliminary_capacity?:PreliminaryCapacity;volume_history_basis?:"HR_MEASURED"|"HR_PARTIAL"|"TOTAL_DURATION"|"UNAVAILABLE";total_weekly_minutes?:number|null;calibration_diagnostics?:{residuals?:Array<{duration_s:number;measured_speed_kmh:number;prior_speed_kmh:number;measured_vs_prior_percent:number}>;real_test_anchors_take_precedence?:boolean;prior_shape_used?:boolean;blend_status?:string;blend_reason?:string;model_error?:string};tests:SpeedTest[];active_test_count:number;exploratory_test_count?:number;active_test_keys:string[];points:Prediction[];volume_scope?:"ALL_SPORTS";volume_weekly_min:Record<string,number|null>;history_days:number;zone_corrections:Record<string,number>;correction_applied_fraction:number;critical_speed:{standardized?:StandardizedCS;status:string;count:number;speed_kmh?:number;d_prime_m?:number;distance_rmse_m?:number};prediction:Prediction|AccountingPrediction|null;prediction_error?:string|null;warnings:string[];source_generation_id:string|null;source_revision:number|null;hr_speed_range_kmh:number[]|null}
export interface SportHrPolicy {
  version:string; offset_bpm:number; basis:string;
  reference_zone_bounds_bpm:number[]; sport_zone_bounds_bpm:number[];
  reference_hrmax_bpm:number|null; sport_hrmax_bpm:number|null; raw_hr_unchanged:true;
}
export interface SpeedModel {
  sport_hr_policy?:SportHrPolicy;
  index_freshness?:{
    version:string;as_of:string;max_age_days:number;excluded_bands:string[];
    last_observation_date:string|null;last_current_observation_date:string|null;
    bands:Record<string,{status:"CURRENT"|"STALE"|"UNAVAILABLE";last_activity_date:string|null;age_days:number|null;
      observed_index:number|null;observed_count:number;observed_seconds:number}>;
  };
}
export interface InitialThresholdEstimate {
  model_version:"heuristic_v0.1_unvalidated"; status:"AVAILABLE"|"UNAVAILABLE";
  use_status:"THRESHOLD_ONLY"|"ZONES"|"SUPERSEDED"|"UNAVAILABLE"; reason:string|null;
  p_percent:number|null; v_threshold_estimated_kmh:number|null;
  speed_role:"RAW_MOVING_SPEED"; is_estimated:true; calibration_eligible:false; used_for_zones:boolean;
  superseded_by?:"TESTS"|"INDEX"; inputs?:{H:number;v:number;S:number};
  window?:{start:string;end_exclusive:string;days:number};
}
export interface SpeedModel {initial_threshold?:InitialThresholdEstimate;speed_role?:SpeedRole;initial_speed_profile?:{source:"INITIAL_HEURISTIC_V50_REFERENCE_SCALE";zone_policy_version:string;is_estimated:true;calibration_eligible:false}}
export interface SpeedModel { preparation?: {status:"READY"|"UPDATING"} }

export function parseSpeedModel(value:unknown):SpeedModel {
  const r=value as SpeedModel;
  if(!r||r.schema_version!=="speed-model-v1"||!Array.isArray(r.points)||!Array.isArray(r.tests))throw new Error("Невалиден скоростен модел.");
  for(const p of r.points)if(!finite(p.duration_s)||p.duration_s<=0||!finite(p.speed_kmh)||p.speed_kmh<=0||!finite(p.distance_m)||p.distance_m<=0)throw new Error("Невалидна скоростна крива.");
  if (r.boundary_test_keys !== undefined && (!Array.isArray(r.boundary_test_keys) || !r.boundary_test_keys.every(k => typeof k === "string"))) throw new Error("Невалидни опори за скоростните зони.");
  const initial=r.initial_threshold;
  if(initial&&(initial.model_version!=="heuristic_v0.1_unvalidated"||initial.speed_role!=="RAW_MOVING_SPEED"
    ||initial.is_estimated!==true||initial.calibration_eligible!==false||typeof initial.used_for_zones!=="boolean"
    ||initial.used_for_zones!==(initial.use_status==="ZONES")
    ||initial.use_status==="ZONES"&&initial.status!=="AVAILABLE"
    ||!["THRESHOLD_ONLY","ZONES","SUPERSEDED","UNAVAILABLE"].includes(initial.use_status)
    ||!["AVAILABLE","UNAVAILABLE"].includes(initial.status)
    ||initial.status==="AVAILABLE"&&(!finite(initial.p_percent)||initial.p_percent<=0
      ||!finite(initial.v_threshold_estimated_kmh)||initial.v_threshold_estimated_kmh<=0
      ||!initial.inputs||!finite(initial.inputs.H)||initial.inputs.H<=0||!finite(initial.inputs.v)||initial.inputs.v<=0
      ||!finite(initial.inputs.S)||initial.inputs.S<0||!initial.window||!Number.isInteger(initial.window.days)||initial.window.days<7)))
    throw new Error("Невалидна начална прагова оценка.");
  if(r.speed_role!==undefined&&!["RAW_MOVING_SPEED","FLAT_EQUIVALENT"].includes(r.speed_role))throw new Error("Невалидна основа на скоростния модел.");
  if(r.status==="INITIAL_HEURISTIC"&&(r.speed_role!=="RAW_MOVING_SPEED"||initial?.use_status!=="ZONES"
    ||r.curve_metadata?.mode!=="HEURISTIC_REFERENCE_SCALE"||r.initial_speed_profile?.source!=="INITIAL_HEURISTIC_V50_REFERENCE_SCALE"
    ||r.initial_speed_profile.is_estimated!==true||r.initial_speed_profile.calibration_eligible!==false
    ||typeof r.initial_speed_profile.zone_policy_version!=="string"))throw new Error("Невалидна начална скоростна оценка.");
  const metadata=r.curve_metadata;
  if(metadata&&(typeof metadata.absolute_speed_available!=="boolean"||typeof metadata.mode!=="string"
    ||metadata.cap_percent!=null&&(!finite(metadata.cap_percent)||metadata.cap_percent<0||metadata.cap_percent>5)
    ||metadata.measured_window_s!=null&&(!Array.isArray(metadata.measured_window_s)||metadata.measured_window_s.length!==2||!metadata.measured_window_s.every(v=>finite(v)&&v>0)||metadata.measured_window_s[1]<metadata.measured_window_s[0])))throw new Error("Невалидна основа на скоростния модел.");
  if(r.functional_profile&&(r.functional_profile.schema_version!=="athlete-functional-profile-v1"||!Array.isArray(r.functional_profile.points)||!Array.isArray(r.functional_profile.test_points)||!Array.isArray(r.functional_profile.training_context?.zones)))throw new Error("Невалиден скоростно-издръжливостен профил.");
  const zones=r.speed_zones;
  if(zones?.status==="AVAILABLE"&&(!Array.isArray(zones.zones)||zones.zones.length!==5||zones.zones.some((z,i)=>
    z.zone!==`Z${i+1}`||!finite(z.low_kmh)||z.low_kmh<0||(i<4? !finite(z.high_kmh)||z.high_kmh<=z.low_kmh : z.high_kmh!==null&&(!finite(z.high_kmh)||z.high_kmh<=z.low_kmh))
    ||i>0&&z.low_kmh!==zones.zones[i-1].high_kmh)))throw new Error("Невалидни скоростни зони.");
  const dose=r.dosing_model;
  if(dose&&(!["dosing-index-test-30-70-v1","dosing-index-test-30-70-v2-common-profile","dosing-index-test-30-70-v3-shared-selection","dosing-index-test-30-70-v4-normative-cs"].includes(dose.model_version)||!["AVAILABLE","UNAVAILABLE"].includes(dose.status)
    ||dose.weights?.index!==.3||dose.weights?.tests!==.7||dose.is_maximal_test!==false||dose.use!=="METHOD_DOSING"
    ||!Array.isArray(dose.points)||dose.status==="AVAILABLE"&&dose.points.length<2
    ||dose.points.some((p,i)=>![p.duration_s,p.speed_kmh,p.distance_m,p.index_speed_kmh,p.test_speed_kmh].every(v=>finite(v)&&v>0)
      ||Math.abs(p.speed_kmh-(.3*p.index_speed_kmh+.7*p.test_speed_kmh))>1e-8
      ||p.estimated_hr_bpm!==null&&(!finite(p.estimated_hr_bpm)||p.estimated_hr_bpm<=0)
      ||i>0&&(p.duration_s<=dose.points[i-1].duration_s||p.speed_kmh>=dose.points[i-1].speed_kmh||p.distance_m<=dose.points[i-1].distance_m))))throw new Error("Невалидна обща крива за дозиране.");
  const cs=r.critical_speed?.standardized;
  if(cs?.status==="MODEL_ESTIMATE"&&(!finite(cs.speed_kmh)||cs.speed_kmh<=0||!Array.isArray(cs.points)||cs.points.length!==2
    ||cs.points.some((p,i)=>p.duration_s!==[180,720][i]||!finite(p.speed_kmh)||p.speed_kmh<=0)))throw new Error("Невалидна стандартизирана CS.");
  return r;
}

export async function saveModel(kind:"recovery"|"speed-test"|"speed-test-manual"|"segment-reserve",payload:unknown){
  const result=await fetch("/api/athlete/models",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({kind,payload})});
  const body=await result.json();
  if(!result.ok)throw new Error(body.error||"Записването не завърши.");
  return body as {saved:boolean;revision:number;entry_key?:string};
}

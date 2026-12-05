-- Cache only presentation data. Imported recordings and active generations remain immutable.
create table onflows_private.activity_displays (
 athlete_alias text not null, activity_ref text not null, source_keys text[], model_key text,
 payload jsonb, requested_at timestamptz, token uuid, available_at timestamptz not null default now(),
 primary key (athlete_alias,activity_ref),
 foreign key (athlete_alias,activity_ref) references public.onflows_activity_catalog(athlete_alias,activity_ref) on delete cascade
);
revoke all on onflows_private.activity_displays from public,anon,authenticated,service_role;
alter table onflows_private.activity_displays enable row level security;

create function onflows_private.activity_display(p_operation text,p_alias text,p_ref text,p_model text,p_token uuid,p_payload jsonb)
returns jsonb language plpgsql security invoker set search_path='' as $$
declare job record; published jsonb;
begin
 if p_model is null or p_model!~'^[a-f0-9]{64}$' then raise exception 'Invalid display version'; end if;
 if p_operation in ('CLAIM','CLAIM_REQUESTED') then
  if p_token is null then raise exception 'Missing display lease'; end if;
  select a.athlete_alias, a.activity_ref, g.generation_id,
   array[a.payload_hash,a.input_key,a.canonical_run_key,a.shadow_run_key] as source_keys
   into job from public.onflows_athlete_analysis_state s
   join public.onflows_analysis_generations g on g.generation_id=s.active_generation_id and g.athlete_alias=s.athlete_alias
   join public.onflows_analysis_generation_activities a on a.generation_id=coalesce(g.activity_set_generation_id,g.generation_id)
      and a.athlete_alias=s.athlete_alias
   left join onflows_private.activity_displays d on d.athlete_alias=a.athlete_alias and d.activity_ref=a.activity_ref
   where (p_operation='CLAIM' or d.requested_at is not null) and
    (d.activity_ref is null or (d.available_at<=now() and
    (d.payload is null or d.model_key<>p_model or d.source_keys is distinct from array[a.payload_hash,a.input_key,a.canonical_run_key,a.shadow_run_key])))
   order by d.requested_at asc nulls last,a.local_date desc nulls last,a.athlete_alias,a.activity_ref limit 1;
  if not found then return null; end if;
  insert into onflows_private.activity_displays as d (athlete_alias,activity_ref,source_keys,model_key,token,available_at)
   values(job.athlete_alias,job.activity_ref,job.source_keys,p_model,p_token,now()+interval '3 minutes')
   on conflict (athlete_alias,activity_ref) do update set source_keys=excluded.source_keys,model_key=p_model,
    payload=null,token=p_token,available_at=excluded.available_at
   where d.available_at<=now() and (d.payload is null or d.model_key<>p_model or d.source_keys is distinct from excluded.source_keys);
  if not found then return null; end if;
  return jsonb_build_object('athlete_alias',job.athlete_alias,'activity_ref',job.activity_ref,'generation_id',job.generation_id);
 end if;
 if p_ref is null or p_ref!~'^act_[0-9a-f]{32}$' or p_alias is null then raise exception 'Invalid display scope'; end if;
 if p_operation='READ' then
  select jsonb_build_object('ready',true,'athlete_alias',p_alias,'activity_ref',p_ref,
   'generation_id',v.generation_id,'revision',v.revision,'analysis_as_of',v.analysis_as_of,'activated_at',v.activated_at,
   'previous_activity_ref',v.previous_activity_ref,'next_activity_ref',v.next_activity_ref,'payload',d.payload,'shadow',r.result_payload)
   into published from public.active_onflows_activity(p_alias,p_ref) v
   join public.onflows_analysis_generations g on g.generation_id=v.generation_id and g.athlete_alias=p_alias
   join public.onflows_analysis_generation_activities a on a.generation_id=coalesce(g.activity_set_generation_id,g.generation_id)
    and a.athlete_alias=p_alias and a.activity_ref=p_ref
   join onflows_private.activity_displays d on d.athlete_alias=p_alias and d.activity_ref=p_ref and d.model_key=p_model
    and d.source_keys=array[a.payload_hash,a.input_key,a.canonical_run_key,a.shadow_run_key] and d.payload is not null
   left join public.onflows_activity_derived_runs r on r.run_key=v.shadow_run_key and r.input_key=v.input_key
    and r.athlete_alias=p_alias and r.activity_ref=p_ref;
  if found then return published; end if;
  if not exists(select 1 from public.onflows_athlete_analysis_state s
   join public.onflows_analysis_generations g on g.generation_id=s.active_generation_id and g.athlete_alias=p_alias
   join public.onflows_analysis_generation_activities a on a.generation_id=coalesce(g.activity_set_generation_id,g.generation_id)
    and a.athlete_alias=p_alias and a.activity_ref=p_ref where s.athlete_alias=p_alias) then return null; end if;
  insert into onflows_private.activity_displays as d (athlete_alias,activity_ref,requested_at) values(p_alias,p_ref,now())
   on conflict (athlete_alias,activity_ref) do update set requested_at=excluded.requested_at where d.requested_at is null;
  return jsonb_build_object('ready',false);
 end if;
 if p_operation not in ('STORE','RELEASE','FAIL') or p_token is null then raise exception 'Invalid display operation'; end if;
 if p_operation='STORE' and (jsonb_typeof(p_payload) is distinct from 'object' or octet_length(p_payload::text)>8388608) then
  raise exception 'Invalid display payload';
 end if;
 update onflows_private.activity_displays set payload=case when p_operation='STORE' then p_payload end,
  requested_at=case when p_operation='STORE' then null else requested_at end,token=null,
  available_at=case when p_operation='FAIL' then now()+interval '5 minutes' else now() end
  where athlete_alias=p_alias and activity_ref=p_ref and token=p_token and model_key=p_model and available_at>now();
 return jsonb_build_object('stored',found and p_operation='STORE');
end $$;
revoke all on function onflows_private.activity_display(text,text,text,text,uuid,jsonb) from public,anon,authenticated,service_role;

-- Serve covered nutrition periods and the last published response during refresh.
CREATE OR REPLACE FUNCTION onflows_private.prepared_view(p_operation text, p_alias text DEFAULT NULL::text, p_kind text DEFAULT NULL::text, p_parameters jsonb DEFAULT '{}'::jsonb, p_token uuid DEFAULT NULL::uuid, p_revision bigint DEFAULT NULL::bigint, p_day date DEFAULT NULL::date, p_model_key text DEFAULT NULL::text, p_payload jsonb DEFAULT NULL::jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO ''
AS $function$
declare j onflows_private.prepared_views%rowtype; src onflows_private.prepared_view_sources%rowtype;
 range_start date; range_end date; selected_days jsonb;
 today_local date; zone text; params jsonb; k text; r bigint; generation uuid; read_state record;
begin
 if p_kind='activity-display' then
  return onflows_private.activity_display(p_operation,p_alias,p_parameters->>'activity_ref',p_model_key,p_token,p_payload);
 end if;
 if p_alias is not null and (p_operation='STORE' or (p_operation='READ' and p_kind not in ('energy','response')))
   and not onflows_private.hr_analysis_current(p_alias) then
  return jsonb_build_object('ready',false,'stored',false,'reason','HR_CALIBRATION_CHANGED');
 end if;
 if p_operation is null or p_operation not in ('READ','STATUS','CLAIM','CLAIM_REQUESTED','CLAIM_BACKGROUND','RENEW','STORE','FAIL') then
  raise exception 'Invalid prepared view operation' using errcode='22023'; end if;
 if p_operation in ('READ','STATUS','CLAIM','CLAIM_REQUESTED','CLAIM_BACKGROUND','STORE') and (p_model_key is null or p_model_key!~'^[a-f0-9]{64}$') then
  raise exception 'Invalid prepared view model' using errcode='22023'; end if;
 if p_operation in ('READ','STATUS','CLAIM','CLAIM_REQUESTED','CLAIM_BACKGROUND','STORE') then
  perform onflows_private.flush_prepared_view_events(p_alias);
 end if;
 if p_operation in ('CLAIM','CLAIM_REQUESTED','CLAIM_BACKGROUND') then
  if p_token is null then raise exception 'Worker token required' using errcode='22023'; end if;
  select v.* into j from onflows_private.prepared_views v
   join onflows_private.prepared_view_sources s using(athlete_alias)
   join public.onflows_athlete_settings a using(athlete_alias)
   join public.onflows_athlete_analysis_state active using(athlete_alias)
   where active.active_generation_id is not null and (p_alias is null or v.athlete_alias=p_alias)
    and (p_operation='CLAIM'
    or (p_operation='CLAIM_REQUESTED' and v.last_requested_at>clock_timestamp()-interval '5 minutes')
    or (p_operation='CLAIM_BACKGROUND' and (v.last_requested_at is null or v.last_requested_at<=clock_timestamp()-interval '5 minutes')))
    and (v.lease_until is null or v.lease_until<=clock_timestamp())
    and (v.payload is null or v.prepared_revision<>onflows_private.prepared_view_revision(v.kind,s.model_revision,s.context_revision)
     or v.evaluated_on is distinct from (clock_timestamp() at time zone a.timezone)::date or v.model_key is distinct from p_model_key)
    and (v.available_at<=clock_timestamp()
     or v.claimed_revision is distinct from onflows_private.prepared_view_revision(v.kind,s.model_revision,s.context_revision)
     or v.claimed_day is distinct from (clock_timestamp() at time zone a.timezone)::date or v.claimed_model_key is distinct from p_model_key)
   -- Failed projections retry with a bounded cooldown. An old transient failure
   -- must not leave READ reporting preparation forever after three attempts.
   order by case when v.last_requested_at > clock_timestamp()-interval '5 minutes' then 0 else 1 end,
    case v.kind when 'management-state' then 0 when 'management-active' then 0
    when 'management-view' then 1 when 'management-profile' then 1 when 'speed-load' then 4
    when 'speed-preview' then 3 else 2 end,v.is_default desc,v.requested_at
   limit 1 for update of v skip locked;
  if not found then return null; end if;
  select * into src from onflows_private.prepared_view_sources where athlete_alias=j.athlete_alias;
  select timezone into zone from public.onflows_athlete_settings where athlete_alias=j.athlete_alias;
  select active_generation_id into generation from public.onflows_athlete_analysis_state where athlete_alias=j.athlete_alias;
  today_local:=(clock_timestamp() at time zone zone)::date;
  r:=onflows_private.prepared_view_revision(j.kind,src.model_revision,src.context_revision);
  update onflows_private.prepared_views set lease_token=p_token,lease_until=clock_timestamp()+interval '90 seconds',
   attempts=case when claimed_revision=r and claimed_day=today_local and claimed_model_key=p_model_key then attempts+1 else 1 end,
   claimed_revision=r,claimed_day=today_local,claimed_model_key=p_model_key,claimed_generation_id=generation,error_code=null
   where athlete_alias=j.athlete_alias and kind=j.kind and parameter_key=j.parameter_key;
  return jsonb_build_object('athlete_alias',j.athlete_alias,'kind',j.kind,'parameters',j.parameters,'revision',r,'day',today_local);
 end if;
 if p_alias is null or p_kind is null or jsonb_typeof(p_parameters) is distinct from 'object'
  or octet_length(p_parameters::text)>16384 then raise exception 'Invalid prepared view scope' using errcode='22023'; end if;
 select timezone into zone from public.onflows_athlete_settings where athlete_alias=p_alias;
 if not found then return null; end if;
 today_local:=(clock_timestamp() at time zone zone)::date;
 params:=onflows_private.prepared_view_parameters(p_kind,p_parameters,today_local);
 k:=md5(params::text);
 if p_operation in ('READ','STATUS') then
  if not exists(select 1 from public.onflows_athlete_analysis_state where athlete_alias=p_alias and active_generation_id is not null) then
   return jsonb_build_object('ready',false); end if;
  if not exists(select 1 from onflows_private.prepared_view_sources where athlete_alias=p_alias) then
   perform onflows_private.request_prepared_views(p_alias); end if;
  -- A complete, current report already contains all scientific results for its
  -- subperiods. Return the matching daily rows and the profile on the last day.
  if p_kind='energy' and params<>'{}'::jsonb and params-'period_start'-'period_end'='{}'::jsonb then
   range_end:=coalesce((params->>'period_end')::date,today_local+7);
   range_start:=coalesce((params->>'period_start')::date,least(range_end,today_local+1)-29);
   if range_start<=range_end and range_end-range_start<90 and range_end<=today_local+7 then
    select v.* into j from onflows_private.prepared_views v
     join onflows_private.prepared_view_sources s using(athlete_alias)
     join public.onflows_athlete_analysis_state a using(athlete_alias)
     where v.athlete_alias=p_alias and v.kind='energy' and a.active_generation_id is not null
      and v.model_key=p_model_key and v.evaluated_on=today_local
      and v.prepared_revision=onflows_private.prepared_view_revision(v.kind,s.model_revision,s.context_revision)
      and onflows_private.hr_analysis_current(p_alias)
      and not exists(select 1 from onflows_private.prepared_view_events e where e.athlete_alias=p_alias
       and (e.models or onflows_private.prepared_view_revision('energy',0,1)=1))
      and v.payload->>'period_start'<=range_start::text and v.payload->>'period_end'>=range_end::text
      and jsonb_typeof(v.payload->'_period_profiles'->range_end::text)='object'
     order by v.is_default desc,v.prepared_at desc limit 1;
    if found then
     select jsonb_agg(d.value order by d.value->>'day') into selected_days
      from jsonb_array_elements(j.payload->'days') d(value)
      where d.value->>'day' between range_start::text and range_end::text
      having count(*)=range_end-range_start+1 and count(distinct d.value->>'day')=count(*);
     if selected_days is not null then
      if p_operation='STATUS' then return jsonb_build_object('ready',true,'prepared_at',j.prepared_at); end if;
      return jsonb_build_object('ready',true,'athlete_alias',p_alias,'kind',p_kind,
       'prepared_at',j.prepared_at,'preparation',jsonb_build_object('status','READY',
        'prepared_at',j.prepared_at,'evaluated_on',j.evaluated_on,'reason',null),
       'payload',(j.payload-'_period_profiles')||(j.payload->'_period_profiles'->range_end::text)||
        jsonb_build_object('days',selected_days,'period_start',range_start,'period_end',range_end,
         'race_preparation',case when range_end<today_local then '[]'::jsonb else j.payload->'race_preparation' end));
     end if;
    end if;
   end if;
  end if;
  if not exists(select 1 from onflows_private.prepared_views where athlete_alias=p_alias and kind=p_kind and parameter_key=k) then
   -- Only reproducible derived variants are evicted, never athlete evidence.
   delete from onflows_private.prepared_views where (athlete_alias,kind,parameter_key) in (
    select athlete_alias,kind,parameter_key from onflows_private.prepared_views where athlete_alias=p_alias
     and not is_default and (lease_until is null or lease_until<=clock_timestamp())
     and prepared_at<clock_timestamp()-interval '7 days' order by prepared_at limit 16);
   if (select count(*) from onflows_private.prepared_views where athlete_alias=p_alias)>=128 then
    return jsonb_build_object('ready',false,'limited',true); end if;
   insert into onflows_private.prepared_views(athlete_alias,kind,parameter_key,parameters)
    values(p_alias,p_kind,k,params) on conflict do nothing;
  end if;
  -- Prioritize pages a person is currently reading without a write on every
  -- poll. This affects scheduling only, never revision/publication fences.
  update onflows_private.prepared_views set last_requested_at=clock_timestamp()
   where athlete_alias=p_alias and kind=p_kind and parameter_key=k and parameters=params
    and (last_requested_at is null or last_requested_at<clock_timestamp()-interval '30 seconds');
  -- Observe payload, source epoch and absence of pending inputs in one snapshot.
  select case when p_operation='READ' then v.payload else null::jsonb end as payload,v.prepared_at,v.evaluated_on,v.model_key,v.prepared_revision,
   active.active_generation_id as source_generation_id,
   onflows_private.prepared_view_revision(v.kind,s.model_revision,s.context_revision) as current_revision,
   (active.active_generation_id is not null and v.payload is not null
    and (p_kind not in ('energy','response') or onflows_private.hr_analysis_current(p_alias)) and v.prepared_revision=
   onflows_private.prepared_view_revision(v.kind,s.model_revision,s.context_revision)
   and v.evaluated_on=today_local and v.model_key=p_model_key
   and not exists(select 1 from onflows_private.prepared_view_events e where e.athlete_alias=p_alias
    and (e.models or onflows_private.prepared_view_revision(p_kind,0,1)=1))) as ready
   into read_state from onflows_private.prepared_views v join onflows_private.prepared_view_sources s using(athlete_alias)
   join public.onflows_athlete_analysis_state active using(athlete_alias)
   where v.athlete_alias=p_alias and v.kind=p_kind and v.parameter_key=k and v.parameters=params;
  if p_operation='STATUS' then
   return jsonb_build_object('ready',coalesce(read_state.ready,false),'prepared_at',read_state.prepared_at);
  end if;
  if read_state.ready then
   return jsonb_build_object('ready',true,'athlete_alias',p_alias,'kind',p_kind,
    'payload',read_state.payload,'prepared_at',read_state.prepared_at,
    'source_generation_id',read_state.source_generation_id,
    'preparation',jsonb_build_object('status','READY','prepared_at',read_state.prepared_at,
     'evaluated_on',read_state.evaluated_on,'reason',null));
  end if;
  -- A prior published report can be displayed with its original date during refresh.
  if (p_kind in ('management-view','management-active','energy','response')
      or (p_kind='speed' and read_state.model_key=p_model_key and read_state.evaluated_on=today_local))
   and read_state.payload is not null
   and not (read_state.payload ? 'prepared_error') and read_state.prepared_at is not null
   and read_state.evaluated_on is not null then
   return jsonb_build_object('ready',false,'saved',true,'athlete_alias',p_alias,'kind',p_kind,
    'payload',read_state.payload,'preparation',jsonb_build_object('status','UPDATING',
     'prepared_at',read_state.prepared_at,'evaluated_on',read_state.evaluated_on,
     'reason',case when read_state.prepared_revision is distinct from read_state.current_revision then 'INPUTS_CHANGED'
      when read_state.evaluated_on is distinct from today_local then 'DAY_CHANGED'
      when read_state.model_key is distinct from p_model_key then 'MODEL_CHANGED' else 'PREPARATION_PENDING' end));
  end if;
  return jsonb_build_object('ready',false,'day',today_local);
 end if;
 -- Lock the small source epoch before the queue row. Input writers append
 -- events independently; no plan/input locks are needed for publication.
 select * into src from onflows_private.prepared_view_sources where athlete_alias=p_alias for share;
 select * into j from onflows_private.prepared_views where athlete_alias=p_alias and kind=p_kind and parameter_key=k
  and parameters=params for update;
 if not found or p_token is null or j.lease_token is distinct from p_token or j.lease_until<=clock_timestamp() or j.lease_until is null then
  return jsonb_build_object('state','LOST'); end if;
 if p_operation='RENEW' then
  update onflows_private.prepared_views set lease_until=clock_timestamp()+interval '90 seconds'
   where athlete_alias=p_alias and kind=p_kind and parameter_key=k;
  return jsonb_build_object('state','RUNNING');
 elsif p_operation='FAIL' then
  update onflows_private.prepared_views set lease_token=null,lease_until=null,
   available_at=clock_timestamp()+make_interval(secs=>least(300,30*power(2,least(greatest(j.attempts-1,0),4)))::double precision),error_code='PREPARATION_DEFERRED'
   where athlete_alias=p_alias and kind=p_kind and parameter_key=k;
  return jsonb_build_object('state','DEFERRED');
 end if;
 r:=onflows_private.prepared_view_revision(p_kind,src.model_revision,src.context_revision);
 select active_generation_id into generation from public.onflows_athlete_analysis_state where athlete_alias=p_alias;
 if p_revision is distinct from r or p_revision is distinct from j.claimed_revision or p_day is distinct from today_local
  or p_day is distinct from j.claimed_day or p_model_key is distinct from j.claimed_model_key
  or generation is distinct from j.claimed_generation_id or jsonb_typeof(p_payload) is distinct from 'object'
  or octet_length(p_payload::text)>8388608 then
  update onflows_private.prepared_views set lease_token=null,lease_until=null,available_at=clock_timestamp()
   where athlete_alias=p_alias and kind=p_kind and parameter_key=k;
  return jsonb_build_object('stored',false);
 end if;
 update onflows_private.prepared_views set prepared_revision=r,evaluated_on=p_day,model_key=p_model_key,payload=p_payload,
  prepared_at=clock_timestamp(),available_at=((today_local+1)::timestamp at time zone zone),
  lease_token=null,lease_until=null,error_code=null
  where athlete_alias=p_alias and kind=p_kind and parameter_key=k
   and not exists(select 1 from onflows_private.prepared_view_events e where e.athlete_alias=p_alias
    and (e.models or onflows_private.prepared_view_revision(p_kind,0,1)=1));
 if not found then
  update onflows_private.prepared_views set lease_token=null,lease_until=null,available_at=clock_timestamp()
   where athlete_alias=p_alias and kind=p_kind and parameter_key=k;
  return jsonb_build_object('stored',false);
 end if;
 return jsonb_build_object('stored',true);
end $function$;

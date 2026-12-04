-- Extend the staged reserve RPC without changing existing data or grants.
create or replace function public.save_onflows_segment_reserve(
    p_alias text, p_key text, p_payload jsonb, p_expected_revision integer, p_actor uuid
) returns jsonb language plpgsql security invoker set search_path='' as $$
declare
    last_revision integer;
    last_payload jsonb;
begin
    if not exists (select 1 from public.onflows_user_athletes
                   where athlete_alias=p_alias and user_id=p_actor and is_owner) then
        return jsonb_build_object('forbidden',true);
    end if;
    if coalesce(regexp_replace(lower(p_payload->>'sport'), '[^a-z0-9]', '', 'g'), '') not in (
            'nordicski', 'crosscountryski', 'crosscountryskiing', 'rollerski', 'rollerskiing',
            'run', 'running', 'trailrun', 'trailrunning', 'virtualrun', 'trackrun',
            'trackrunning', 'roadrun', 'roadrunning', 'crosscountryrun', 'crosscountryrunning',
            'treadmillrun', 'treadmillrunning', 'jogging')
       or p_expected_revision is null or p_expected_revision<0
       or not (p_payload ?& array['activity_ref','source_run_key','start_s','end_s','duration_s','measured_speed_kmh','reserve_s'])
       or jsonb_typeof(p_payload->'reserve_s') not in ('number','null')
       or ((p_payload->>'reserve_s')::integer < 0
           or (p_payload->>'duration_s')::integer-(p_payload->>'reserve_s')::integer < 10) then
        raise exception 'Invalid segment reserve';
    end if;
    perform pg_advisory_xact_lock(hashtextextended(p_alias||':SEGMENT_RESERVE:'||p_key,0));
    if not exists (select 1 from public.active_onflows_activity(p_alias,p_payload->>'activity_ref') pointer
                   where pointer.shadow_run_key=p_payload->>'source_run_key'
                     and pointer.catalog_payload->>'sport'=p_payload->>'sport') then
        return jsonb_build_object('conflict',true);
    end if;
    select revision,payload into last_revision,last_payload from public.onflows_model_entries
        where athlete_alias=p_alias and kind='SEGMENT_RESERVE' and entry_key=p_key
        order by revision desc limit 1;
    last_revision:=coalesce(last_revision,0);
    if last_payload=p_payload then
        return jsonb_build_object('saved',true,'revision',last_revision);
    end if;
    if last_revision<>p_expected_revision then
        return jsonb_build_object('conflict',true,'revision',last_revision);
    end if;
    insert into public.onflows_model_entries(athlete_alias,kind,entry_key,revision,payload,actor_id)
        values(p_alias,'SEGMENT_RESERVE',p_key,last_revision+1,p_payload,p_actor);
    return jsonb_build_object('saved',true,'revision',last_revision+1);
end $$;
revoke all on function public.save_onflows_segment_reserve(text,text,jsonb,integer,uuid) from public,anon,authenticated;
grant execute on function public.save_onflows_segment_reserve(text,text,jsonb,integer,uuid) to service_role;

-- Keep one private inbox item per eligible activity. Prepared dashboard
-- publication already fences stale workers; capture only accepted projections.
begin;
set local lock_timeout='3s';

create table onflows_private.segment_reserve_inbox (
    athlete_alias text not null references public.onflows_intervals_connections(athlete_alias) on update cascade on delete cascade,
    activity_ref text not null,
    activity_day date not null,
    card jsonb not null,
    primary key(athlete_alias, activity_ref)
);
create index segment_reserve_inbox_day on onflows_private.segment_reserve_inbox(athlete_alias, activity_day desc, activity_ref desc);
alter table onflows_private.segment_reserve_inbox enable row level security;
revoke all on onflows_private.segment_reserve_inbox from public,anon,authenticated,service_role;

create function onflows_private.remember_segment_reserve_cards(p_alias text, p_cards jsonb) returns void
language sql security definer set search_path='' as $$
    insert into onflows_private.segment_reserve_inbox(athlete_alias, activity_ref, activity_day, card)
    select distinct on (item->>'activity_ref') p_alias, item->>'activity_ref', (item->>'day')::date, item
    from jsonb_array_elements(case when jsonb_typeof(p_cards)='array' then p_cards else '[]'::jsonb end) as items(item)
    where item->>'activity_ref' ~ '^act_[a-f0-9]{32}$'
      and item->>'source_run_key' ~ '^[a-f0-9]{64}$'
      and item->>'day' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
      and jsonb_typeof(item->'points')='array'
    order by item->>'activity_ref'
    on conflict(athlete_alias, activity_ref) do update set activity_day=excluded.activity_day, card=excluded.card
    where (segment_reserve_inbox.activity_day, segment_reserve_inbox.card)
          is distinct from (excluded.activity_day, excluded.card)
$$;
revoke all on function onflows_private.remember_segment_reserve_cards(text,jsonb) from public,anon,authenticated,service_role;

create function onflows_private.capture_segment_reserve_cards() returns trigger
language plpgsql security definer set search_path='' as $$
begin
    perform onflows_private.remember_segment_reserve_cards(new.athlete_alias,new.envelope->'segment_reserve_prompts');
    return new;
exception when others then
    -- Optional UI data must not roll back publication of all training models.
    raise warning 'Reserve inbox projection deferred (SQLSTATE %)', SQLSTATE;
    return new;
end
$$;
revoke all on function onflows_private.capture_segment_reserve_cards() from public,anon,authenticated,service_role;
create trigger reserve_inbox_capture after update of envelope on onflows_private.prepared_dashboards
for each row when (new.envelope is not null)
execute function onflows_private.capture_segment_reserve_cards();

-- Seed the current prepared cards without re-running the model or athlete sync.
select onflows_private.remember_segment_reserve_cards(athlete_alias,envelope->'segment_reserve_prompts')
from onflows_private.prepared_dashboards where envelope ? 'segment_reserve_prompts';

create function public.onflows_segment_reserve_inbox(p_alias text, p_actor uuid, p_page integer default 1) returns jsonb
language plpgsql stable security definer set search_path='' as $$
declare as_of_day date; result jsonb;
begin
    if not exists (select 1 from public.onflows_user_athletes
                   where athlete_alias=p_alias and user_id=p_actor and is_owner) then
        return jsonb_build_object('forbidden',true);
    end if;
    if p_page is null or p_page<1 or p_page>1000 then
        raise exception 'Invalid inbox page' using errcode='22023';
    end if;
    select evaluated_on into as_of_day from onflows_private.prepared_dashboards where athlete_alias=p_alias;
    select coalesce(jsonb_agg(
        entry.card || jsonb_build_object('editable', entry.activity_day >= coalesce(as_of_day,current_date)-59
            and exists (select 1 from public.active_onflows_activity(p_alias,entry.activity_ref) active
                        where active.shadow_run_key=entry.card->>'source_run_key'))
        order by entry.activity_day desc, entry.activity_ref desc),'[]'::jsonb) into result
    from (select activity_ref,activity_day,card from onflows_private.segment_reserve_inbox where athlete_alias=p_alias
          order by activity_day desc,activity_ref desc limit 31 offset ((p_page-1)*30)) entry;
    return jsonb_build_object('cards',result);
end
$$;
revoke all on function public.onflows_segment_reserve_inbox(text,uuid,integer) from public,anon,authenticated;
grant execute on function public.onflows_segment_reserve_inbox(text,uuid,integer) to service_role;
commit;

-- A preference belongs to the viewer and to one athlete profile, even when names match.
create table public.onflows_roster_preferences (
  viewer_id uuid not null references auth.users(id) on delete cascade,
  athlete_alias text not null references public.onflows_user_athletes(athlete_alias) on delete cascade,
  state text not null check (state in ('hidden','ended')),
  primary key (viewer_id, athlete_alias)
);
create index on public.onflows_roster_preferences(athlete_alias);
alter table public.onflows_roster_preferences enable row level security;
revoke all on public.onflows_roster_preferences from public, anon, authenticated;
revoke all on public.onflows_roster_preferences from service_role;
grant select on public.onflows_roster_preferences to authenticated, service_role;
create policy own_roster_preferences on public.onflows_roster_preferences for select to authenticated
  using (viewer_id = (select auth.uid()));

create policy respect_ended_roster_access on public.onflows_user_athletes as restrictive for select to authenticated
using (not exists (
  select 1 from public.onflows_roster_preferences p
  where p.viewer_id = (select auth.uid()) and p.athlete_alias = onflows_user_athletes.athlete_alias and p.state = 'ended'
));

-- Disclose only the provider identifier, after resolving the viewer's rights.
create function private.onflows_roster()
returns table (user_id uuid, athlete_alias text, is_owner boolean, provider_id text, hidden boolean)
language sql stable security definer set search_path = '' as $$
  select a.user_id, a.athlete_alias, a.is_owner, c.provider_athlete_id, coalesce(p.state = 'hidden', false)
  from public.onflows_user_athletes a
  left join public.onflows_roster_preferences p on p.viewer_id = (select auth.uid()) and p.athlete_alias = a.athlete_alias
  left join public.onflows_intervals_connections c on c.athlete_alias = a.athlete_alias and c.status = 'CONNECTED'
  where private.onflows_can_access_athlete(a.user_id) and p.state is distinct from 'ended';
$$;
create function public.read_onflows_roster()
returns table (user_id uuid, athlete_alias text, is_owner boolean, provider_id text, hidden boolean)
language sql stable security invoker set search_path = '' as $$ select * from private.onflows_roster(); $$;

create function private.change_onflows_roster(p_alias text, p_action text) returns boolean
language plpgsql security definer set search_path = '' as $$
declare
  viewer uuid := (select auth.uid());
  owner_id uuid;
begin
  if viewer is null or p_action is null or p_action not in ('hide','restore','end') then return false; end if;
  select a.user_id into owner_id from public.onflows_user_athletes a where a.athlete_alias = p_alias for update;
  if not found or owner_id = viewer or not private.onflows_can_access_athlete(owner_id) then return false; end if;
  if exists (select 1 from public.onflows_roster_preferences where viewer_id = viewer and athlete_alias = p_alias and state = 'ended') then
    return p_action = 'end';
  end if;
  if p_action = 'restore' then
    delete from public.onflows_roster_preferences where viewer_id = viewer and athlete_alias = p_alias and state = 'hidden';
  else
    insert into public.onflows_roster_preferences(viewer_id, athlete_alias, state)
    values (viewer, p_alias, case when p_action = 'hide' then 'hidden' else 'ended' end)
    on conflict (viewer_id, athlete_alias) do update set state = excluded.state;
    if p_action = 'end' then
      delete from public.onflows_chatgpt_athletes s using public.onflows_chatgpt_grants g
      where s.grant_id = g.id and g.actor = viewer and s.athlete_alias = p_alias;
      delete from public.onflows_chatgpt_grants where actor = viewer and athlete_alias = p_alias;
    end if;
  end if;
  return true;
end $$;
create function public.change_onflows_roster(p_alias text, p_action text) returns boolean
language sql security invoker set search_path = '' as $$ select private.change_onflows_roster(p_alias, p_action); $$;
revoke all on function private.onflows_roster(), public.read_onflows_roster(),
  private.change_onflows_roster(text,text), public.change_onflows_roster(text,text) from public, anon;
grant execute on function private.onflows_roster(), public.read_onflows_roster(),
  private.change_onflows_roster(text,text), public.change_onflows_roster(text,text) to authenticated;

-- An explicitly renewed assignment or share from another authorized person can restore access.
create function private.renew_onflows_roster_access() returns trigger
language plpgsql security definer set search_path = '' as $$
declare
  viewer uuid;
  athlete uuid;
begin
  if tg_table_name = 'onflows_sharing_grants' then
    if not (new.view_overview or new.view_training or new.view_plan or new.view_recovery) then return new; end if;
    if tg_op = 'UPDATE' then
      if not ((new.view_overview and not old.view_overview) or (new.view_training and not old.view_training)
        or (new.view_plan and not old.view_plan) or (new.view_recovery and not old.view_recovery)
        or (new.edit_plan and not old.edit_plan)) then return new; end if;
    end if;
    viewer := new.viewer_user_id;
    athlete := new.owner_user_id;
  else
    if tg_op = 'UPDATE' and old.can_edit_plan and not new.can_edit_plan then return new; end if;
    viewer := new.coach_user_id;
    athlete := new.athlete_user_id;
  end if;
  if (select auth.uid()) is not null and (select auth.uid()) <> viewer then
    delete from public.onflows_roster_preferences p using public.onflows_user_athletes a
    where p.viewer_id = viewer and p.athlete_alias = a.athlete_alias and a.user_id = athlete and p.state = 'ended';
  end if;
  return new;
end $$;
revoke all on function private.renew_onflows_roster_access() from public, anon, authenticated;
create trigger renew_roster_on_assignment after insert or update on public.onflows_coach_athlete_assignments
for each row execute function private.renew_onflows_roster_access();
create trigger renew_roster_on_sharing after insert or update on public.onflows_sharing_grants
for each row execute function private.renew_onflows_roster_access();

create or replace function onflows_private.can_edit_management(p_alias text,p_actor uuid) returns boolean
language sql stable security invoker set search_path='' as $$
 select exists(select 1 from public.onflows_user_athletes owner where owner.athlete_alias=p_alias and owner.is_owner and not exists (select 1 from public.onflows_roster_preferences p where p.viewer_id=p_actor and p.athlete_alias=p_alias and p.state='ended') and (
   owner.user_id=p_actor or exists(select 1 from public.onflows_sharing_grants g
      where g.owner_user_id=owner.user_id and g.viewer_user_id=p_actor and g.edit_plan)
   or exists(select 1 from public.onflows_organization_memberships a
      join public.onflows_organization_memberships c on c.organization_id=a.organization_id
      where a.user_id=owner.user_id and a.role='ATHLETE' and a.status='ACTIVE'
        and c.user_id=p_actor and c.status='ACTIVE' and (c.role in ('ADMIN','HEAD_COACH')
        or (c.role='COACH' and exists(select 1 from public.onflows_coach_athlete_assignments x
          where x.organization_id=a.organization_id and x.athlete_user_id=owner.user_id and x.coach_user_id=p_actor and x.can_edit_plan))))))
$$;

create or replace function public.onflows_assistant_access(p_alias text,p_actor uuid) returns jsonb
language sql stable security invoker set search_path='' as $$
 with owner as (
  select user_id from public.onflows_user_athletes where athlete_alias=p_alias and is_owner
    and not exists (select 1 from public.onflows_roster_preferences p where p.viewer_id=p_actor and p.athlete_alias=p_alias and p.state='ended')
 ), org as (
  select 1 from owner o join public.onflows_organization_memberships a on a.user_id=o.user_id
  join public.onflows_organization_memberships c on c.organization_id=a.organization_id
  where a.role='ATHLETE' and a.status='ACTIVE' and c.user_id=p_actor and c.status='ACTIVE'
  and (c.role in ('ADMIN','HEAD_COACH') or (c.role='COACH' and exists(
   select 1 from public.onflows_coach_athlete_assignments x where x.organization_id=a.organization_id
    and x.athlete_user_id=o.user_id and x.coach_user_id=p_actor)))
 ), rights as (
  select exists(select 1 from owner where user_id=p_actor) as is_owner,
   exists(select 1 from org) as org_view,
   exists(select 1 from owner o join public.onflows_sharing_grants g on g.owner_user_id=o.user_id
    where g.viewer_user_id=p_actor and g.view_plan) as shared_plan,
   exists(select 1 from owner o join public.onflows_sharing_grants g on g.owner_user_id=o.user_id
    where g.viewer_user_id=p_actor and g.view_recovery) as shared_recovery
 ) select jsonb_build_object('is_owner',is_owner,'can_view_plan',is_owner or org_view or shared_plan,
   'can_view_recovery',is_owner or org_view or shared_recovery,
   'can_edit_plan',coalesce(onflows_private.can_edit_management(p_alias,p_actor),false)) from rights
$$;

alter table public.onflows_connection_invites
  add column designated_coach_user_id uuid references public.onflows_profiles(user_id) on delete cascade,
  add constraint athlete_invite_has_team check (designated_coach_user_id is null or
    (organization_id is not null and membership_role is not distinct from 'ATHLETE'));
create index on public.onflows_connection_invites(designated_coach_user_id) where designated_coach_user_id is not null;

create function private.check_athlete_invite_staff(team uuid, inviter uuid, coach uuid) returns void
language plpgsql security definer set search_path='' as $$
begin
  perform 1 from public.onflows_organization_memberships where organization_id=team and user_id=inviter
    and status='ACTIVE' and role in ('ADMIN','HEAD_COACH') for share;
  if not found then raise exception 'inactive_inviter' using errcode='42501'; end if;
  perform 1 from public.onflows_organization_memberships where organization_id=team and user_id=coach
    and status='ACTIVE' and role in ('COACH','HEAD_COACH') for share;
  if not found then raise exception 'inactive_coach' using errcode='42501'; end if;
end $$;
revoke all on function private.check_athlete_invite_staff(uuid,uuid,uuid) from public, anon, authenticated;

create function private.create_athlete_invite(p_team uuid,p_coach uuid,p_email text) returns uuid
language plpgsql security definer set search_path='' as $$
declare
  actor uuid := (select auth.uid());
  email_address text := lower(trim(p_email));
  existing public.onflows_connection_invites%rowtype;
  invite_id uuid;
begin
  if actor is null or email_address is null or length(email_address)>254 or
    email_address !~ '^[^[:space:]@]+@[^[:space:]@]+[.][^[:space:]@]+$' then
    raise exception 'invalid_invitation' using errcode='22023';
  end if;
  perform private.check_athlete_invite_staff(p_team,actor,p_coach);
  perform pg_advisory_xact_lock(hashtextextended(actor::text || p_team::text || email_address,0));
  select * into existing from public.onflows_connection_invites where inviter_user_id=actor
    and organization_id=p_team and lower(invitee_email)=email_address and status='PENDING' for update;
  if found then
    if existing.expires_at <= now() then
      update public.onflows_connection_invites set status='EXPIRED' where id=existing.id;
    elsif existing.membership_role <> 'ATHLETE' then
      raise exception 'pending_other_role' using errcode='23505';
    elsif existing.designated_coach_user_id=p_coach then
      return existing.id;
    else
      update public.onflows_connection_invites set status='REVOKED' where id=existing.id;
    end if;
  end if;
  insert into public.onflows_connection_invites(inviter_user_id,invitee_email,organization_id,membership_role,
    designated_coach_user_id,token_hash,expires_at)
  values(actor,email_address,p_team,'ATHLETE',p_coach,encode(sha256(gen_random_uuid()::text::bytea),'hex'),now()+interval '7 days')
  returning id into invite_id;
  return invite_id;
end $$;
create function public.create_onflows_athlete_invite(p_team uuid,p_coach uuid,p_email text) returns uuid
language sql security invoker set search_path='' as $$ select private.create_athlete_invite(p_team,p_coach,p_email); $$;

create or replace function private.validate_onflows_assignment_memberships()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if not exists (
    select 1
    from public.onflows_organization_memberships m
    where m.organization_id = new.organization_id
      and m.user_id = new.coach_user_id
      and m.role in ('HEAD_COACH', 'COACH')
      and m.status = 'ACTIVE'
  ) then
    raise exception 'active_coach_membership_required';
  end if;
  if not exists (
    select 1
    from public.onflows_organization_memberships m
    where m.organization_id = new.organization_id
      and m.user_id = new.athlete_user_id
      and m.role = 'ATHLETE'
      and m.status = 'ACTIVE'
  ) then
    raise exception 'active_athlete_membership_required';
  end if;
  if new.assigned_by_user_id = (select auth.uid())
    and (select private.onflows_org_role(new.organization_id)) in ('ADMIN','HEAD_COACH') then
    return new;
  end if;
  -- The membership and signed-in recipient were verified by the invitation acceptance trigger.
  if pg_trigger_depth() < 2 or new.athlete_user_id is distinct from (select auth.uid())
    or not new.can_edit_plan or not exists (
      select 1 from public.onflows_connection_invites i
      where i.organization_id=new.organization_id and i.designated_coach_user_id=new.coach_user_id
        and i.inviter_user_id=new.assigned_by_user_id and i.accepted_by_user_id=new.athlete_user_id
        and i.status='ACCEPTED'
    ) then
    raise exception 'assignment_not_authorized' using errcode='42501';
  end if;
  return new;
end;
$$;

-- Every acceptance path, including the original account screen, must assign the agreed coach atomically.
create function private.assign_invited_athlete() returns trigger
language plpgsql security definer set search_path='' as $$
begin
  if (select auth.uid()) is distinct from new.accepted_by_user_id or not exists(
    select 1 from auth.users u where u.id=new.accepted_by_user_id and u.email_confirmed_at is not null
      and lower(u.email)=lower(new.invitee_email)) then
    raise exception 'recipient_required' using errcode='42501';
  end if;
  perform private.check_athlete_invite_staff(new.organization_id,new.inviter_user_id,new.designated_coach_user_id);
  insert into public.onflows_coach_athlete_assignments(organization_id,coach_user_id,athlete_user_id,assigned_by_user_id,can_edit_plan)
  values(new.organization_id,new.designated_coach_user_id,new.accepted_by_user_id,new.inviter_user_id,true)
  on conflict (organization_id,coach_user_id,athlete_user_id) do update
    set can_edit_plan=true, assigned_by_user_id=excluded.assigned_by_user_id;
  return new;
end $$;
revoke all on function private.assign_invited_athlete() from public,anon,authenticated;
create trigger assign_invited_athlete after update of status on public.onflows_connection_invites
for each row when (new.designated_coach_user_id is not null and old.status='PENDING' and new.status='ACCEPTED')
execute function private.assign_invited_athlete();

create function private.accept_athlete_invite(p_invite uuid,p_name text) returns uuid
language plpgsql security definer set search_path='' as $$
declare
  actor uuid := (select auth.uid());
  invite public.onflows_connection_invites%rowtype;
begin
  select i.* into invite from public.onflows_connection_invites i join auth.users u on u.id=actor
    and u.email_confirmed_at is not null and lower(u.email)=lower(i.invitee_email)
    where i.id=p_invite and i.designated_coach_user_id is not null for update of i;
  if not found then raise exception 'recipient_required' using errcode='42501'; end if;
  if invite.status='ACCEPTED' and invite.accepted_by_user_id=actor then return invite.organization_id; end if;
  if invite.status<>'PENDING' or invite.expires_at<=now() then raise exception 'unavailable' using errcode='42501'; end if;
  if not exists(select 1 from public.onflows_profiles where user_id=actor) then
    if length(coalesce(trim(p_name),'')) not between 1 and 100 then raise exception 'name_required' using errcode='22023'; end if;
    insert into public.onflows_profiles(user_id,display_name) values(actor,trim(p_name)) on conflict (user_id) do nothing;
  end if;
  return public.accept_onflows_organization_invite(p_invite);
end $$;
create function public.accept_onflows_athlete_invite(p_invite uuid,p_name text) returns uuid
language sql security invoker set search_path='' as $$ select private.accept_athlete_invite(p_invite,p_name); $$;
revoke all on function private.create_athlete_invite(uuid,uuid,text),public.create_onflows_athlete_invite(uuid,uuid,text),
  private.accept_athlete_invite(uuid,text),public.accept_onflows_athlete_invite(uuid,text) from public,anon;
grant execute on function private.create_athlete_invite(uuid,uuid,text),public.create_onflows_athlete_invite(uuid,uuid,text),
  private.accept_athlete_invite(uuid,text),public.accept_onflows_athlete_invite(uuid,text) to authenticated;

-- Pre-login previews are accessible only by the random invitation UUID. A link cannot authorize acceptance.
create schema onflows_invite_preview;
revoke all on schema onflows_invite_preview from public;
grant usage on schema onflows_invite_preview to anon,authenticated;
create function onflows_invite_preview.inspect(p_invite uuid) returns jsonb
language sql stable security definer set search_path='' as $$
  select jsonb_build_object('team',o.name,'inviter',sender.display_name,'coach',coach.display_name,
    'status',i.status,'matches',coalesce(lower(u.email)=lower(i.invitee_email) and u.email_confirmed_at is not null,false),
    'has_name',me.user_id is not null,'connected',case when i.accepted_by_user_id=u.id then exists(
      select 1 from public.onflows_user_athletes a join public.onflows_intervals_connections c using(athlete_alias)
      where a.user_id=u.id and a.is_owner and c.status='CONNECTED') else false end)
  from public.onflows_connection_invites i join public.onflows_organizations o on o.id=i.organization_id
  join public.onflows_profiles sender on sender.user_id=i.inviter_user_id
  join public.onflows_profiles coach on coach.user_id=i.designated_coach_user_id
  left join auth.users u on u.id=(select auth.uid())
  left join public.onflows_profiles me on me.user_id=u.id
  where i.id=p_invite and ((i.status='PENDING' and i.expires_at>now() and exists (
    select 1 from public.onflows_organization_memberships s where s.organization_id=i.organization_id
    and s.user_id=i.inviter_user_id and s.role in ('ADMIN','HEAD_COACH') and s.status='ACTIVE') and exists (
    select 1 from public.onflows_organization_memberships s where s.organization_id=i.organization_id
    and s.user_id=i.designated_coach_user_id and s.role in ('COACH','HEAD_COACH') and s.status='ACTIVE'))
    or (i.status='ACCEPTED' and i.accepted_by_user_id=u.id));
$$;
create function public.inspect_onflows_athlete_invite(p_invite uuid) returns jsonb
language sql stable security invoker set search_path='' as $$ select onflows_invite_preview.inspect(p_invite); $$;
revoke all on function onflows_invite_preview.inspect(uuid), public.inspect_onflows_athlete_invite(uuid) from public;
grant execute on function onflows_invite_preview.inspect(uuid), public.inspect_onflows_athlete_invite(uuid) to anon,authenticated;

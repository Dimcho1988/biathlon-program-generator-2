-- Test only new synthetic accounts. Roll back the entire fixture, even on success.
begin;
do $$
declare
  coach uuid := gen_random_uuid();
  athlete uuid := gen_random_uuid();
  outsider uuid := gen_random_uuid();
  team uuid := gen_random_uuid();
  roster_grant uuid := gen_random_uuid();
  first_alias text := 'test-' || gen_random_uuid();
  second_alias text := 'test-' || gen_random_uuid();
  provider text := 'test-' || gen_random_uuid();
  rights jsonb;
begin
  insert into auth.users(id) values (coach), (athlete), (outsider);
  insert into public.onflows_profiles(user_id,display_name) values (coach,'Roster coach'),(athlete,'Test runner'),(outsider,'Other');
  insert into public.onflows_user_athletes(user_id,athlete_alias) values (athlete,first_alias),(athlete,second_alias);
  insert into public.onflows_intervals_connections(athlete_alias,provider_athlete_id,encrypted_access_token,status)
    values (first_alias,provider,'test-only','CONNECTED');
  insert into public.onflows_organizations(id,name,slug,created_by_user_id) values(team,'Roster test','test-' || team,coach);
  insert into public.onflows_organization_memberships(organization_id,user_id,role)
    values (team,coach,'HEAD_COACH'),(team,athlete,'ATHLETE');
  insert into public.onflows_chatgpt_grants(id,actor,scopes) values(roster_grant,coach,array['plan.read']);
  insert into public.onflows_chatgpt_athletes(grant_id,athlete_alias,allow_write)
    values (roster_grant,first_alias,false),(roster_grant,second_alias,false);

  set local role authenticated;
  perform set_config('request.jwt.claim.sub', outsider::text, true);
  if exists(select from public.read_onflows_roster() where athlete_alias=first_alias)
    or public.change_onflows_roster(first_alias,'end') then raise exception 'unrelated viewer'; end if;

  perform set_config('request.jwt.claim.sub', coach::text, true);
  if not exists(select from public.read_onflows_roster() where athlete_alias=first_alias and provider_id=provider)
    or not public.change_onflows_roster(first_alias,'hide') then raise exception 'hide'; end if;
  if not exists(select from public.read_onflows_roster() where athlete_alias=first_alias and hidden)
    or not exists(select from public.read_onflows_roster() where athlete_alias=second_alias and not hidden)
    or not exists(select from public.onflows_user_athletes where athlete_alias=first_alias)
    then raise exception 'hidden roster state'; end if;
  if not public.change_onflows_roster(first_alias,'restore') then raise exception 'restore'; end if;
  if not exists(select from public.read_onflows_roster() where athlete_alias=first_alias and not hidden)
    then raise exception 'restored visibility'; end if;
  if not public.change_onflows_roster(first_alias,'end') then raise exception 'end'; end if;
  if not public.change_onflows_roster(first_alias,'end') or public.change_onflows_roster(first_alias,'restore')
    or public.change_onflows_roster(first_alias,'hide') then raise exception 'ended access was reversible by viewer'; end if;
  if exists(select from public.read_onflows_roster() where athlete_alias=first_alias)
    or exists(select from public.onflows_user_athletes where athlete_alias=first_alias)
    or not exists(select from public.read_onflows_roster() where athlete_alias=second_alias)
    then raise exception 'end/alias isolation'; end if;

  reset role;
  set local role service_role;
  rights := public.onflows_assistant_access(first_alias,coach);
  if (rights->>'can_view_plan')::boolean or (rights->>'can_edit_plan')::boolean or (rights->>'can_view_recovery')::boolean
    or onflows_private.can_edit_management(first_alias,coach)
    or not (public.onflows_assistant_access(second_alias,coach)->>'can_edit_plan')::boolean
    or exists(select from public.onflows_chatgpt_athletes where grant_id=roster_grant and athlete_alias=first_alias)
    or not exists(select from public.onflows_chatgpt_athletes where grant_id=roster_grant and athlete_alias=second_alias)
    then raise exception 'service or connector access'; end if;

  reset role;
  set local role authenticated;
  perform set_config('request.jwt.claim.sub', athlete::text, true);
  if not exists(select from public.read_onflows_roster() where athlete_alias=first_alias and not hidden)
    or public.change_onflows_roster(first_alias,'end') then raise exception 'owner'; end if;
  insert into public.onflows_sharing_grants(owner_user_id,viewer_user_id,view_plan) values (athlete,coach,true);
  perform set_config('request.jwt.claim.sub', coach::text, true);
  if not exists(select from public.read_onflows_roster() where athlete_alias=first_alias and not hidden)
    then raise exception 'new explicit authorization'; end if;
  reset role;
end $$;
select 'passed' as coach_roster_test;
rollback;

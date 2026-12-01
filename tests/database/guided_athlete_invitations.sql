-- All identities and memberships below are synthetic and rolled back.
begin;
do $$
declare
  manager uuid := gen_random_uuid();
  coach uuid := gen_random_uuid();
  beginner uuid := gen_random_uuid();
  veteran uuid := gen_random_uuid();
  other uuid := gen_random_uuid();
  team uuid := gen_random_uuid();
  newbie_email text := beginner::text || '@example.test';
  veteran_email text := veteran::text || '@example.test';
  other_email text := other::text || '@example.test';
  invitation uuid;
  second uuid;
  previous uuid;
  preview jsonb;
  alias_name text := 'test-' || gen_random_uuid();
begin
  insert into auth.users(id,email,email_confirmed_at) values
    (manager,manager::text || '@example.test',now()),(coach,coach::text || '@example.test',now()),
    (beginner,newbie_email,now()),(veteran,veteran_email,now()),(other,other_email,null);
  insert into public.onflows_profiles(user_id,display_name) values(manager,'Manager'),(coach,'Coach'),(veteran,'Original name');
  insert into public.onflows_organizations(id,name,slug,created_by_user_id) values(team,'Invite test','test-' || team,manager);
  insert into public.onflows_organization_memberships(organization_id,user_id,role)
    values(team,manager,'HEAD_COACH'),(team,coach,'COACH');
  insert into public.onflows_user_athletes(user_id,athlete_alias) values(veteran,alias_name);
  insert into public.onflows_intervals_connections(athlete_alias,provider_athlete_id,encrypted_access_token,status)
    values(alias_name,'test-' || veteran,'synthetic','CONNECTED');

  set local role authenticated;
  perform set_config('request.jwt.claim.sub',manager::text,true);
  invitation := public.create_onflows_athlete_invite(team,coach,upper(newbie_email));
  if invitation is null or public.create_onflows_athlete_invite(team,coach,newbie_email) <> invitation then
    raise exception 'idempotent creation'; end if;
  begin
    perform public.create_onflows_athlete_invite(team,veteran,newbie_email);
    raise exception 'accepted coach from outside team';
  exception when insufficient_privilege then null; end;
  perform set_config('request.jwt.claim.sub',coach::text,true);
  begin
    perform public.create_onflows_athlete_invite(team,coach,newbie_email);
    raise exception 'ordinary coach gained invitation privilege';
  exception when insufficient_privilege then null; end;
  perform set_config('request.jwt.claim.sub','',true);
  reset role;
  set local role anon;
  preview := public.inspect_onflows_athlete_invite(invitation);
  if preview->>'team' <> 'Invite test' or preview->>'coach' <> 'Coach' or preview->>'inviter' <> 'Manager'
    or (preview->>'matches')::boolean or preview::text like '%@example.test%' then raise exception 'public preview'; end if;
  reset role;
  set local role authenticated;
  perform set_config('request.jwt.claim.sub',veteran::text,true);
  begin
    perform public.accept_onflows_athlete_invite(invitation,'Wrong recipient');
    raise exception 'wrong email accepted';
  exception when insufficient_privilege then null; end;
  perform set_config('request.jwt.claim.sub',beginner::text,true);
  preview := public.inspect_onflows_athlete_invite(invitation);
  if not (preview->>'matches')::boolean or (preview->>'has_name')::boolean then raise exception 'new recipient'; end if;
  begin
    perform public.accept_onflows_athlete_invite(invitation,' ');
    raise exception 'empty new name accepted';
  exception when invalid_parameter_value then null; end;
  if public.accept_onflows_athlete_invite(invitation,'New runner') <> team
    or public.accept_onflows_athlete_invite(invitation,'Replace name') <> team then raise exception 'accept/retry'; end if;
  if (public.inspect_onflows_athlete_invite(invitation)->>'connected')::boolean
    or not exists(select from public.onflows_profiles where user_id=beginner and display_name='New runner')
    then raise exception 'new runner success'; end if;

  perform set_config('request.jwt.claim.sub',manager::text,true);
  previous := public.create_onflows_athlete_invite(team,manager,veteran_email);
  second := public.create_onflows_athlete_invite(team,coach,veteran_email);
  if previous=second or public.inspect_onflows_athlete_invite(previous) is not null then raise exception 'superseded link'; end if;
  perform set_config('request.jwt.claim.sub',veteran::text,true);
  if not (public.inspect_onflows_athlete_invite(second)->>'has_name')::boolean then raise exception 'existing name'; end if;
  perform public.accept_onflows_athlete_invite(second,'Overwrite');
  if not (public.inspect_onflows_athlete_invite(second)->>'connected')::boolean
    or not exists(select from public.onflows_profiles where user_id=veteran and display_name='Original name')
    then raise exception 'existing runner and connection'; end if;
  perform set_config('request.jwt.claim.sub',manager::text,true);
  if (select count(*) from public.onflows_coach_athlete_assignments where organization_id=team
       and coach_user_id=coach and athlete_user_id in (veteran,beginner) and can_edit_plan and assigned_by_user_id=manager) <>2
    then raise exception 'missing or duplicated assignment'; end if;
  if (select count(*) from public.onflows_organization_memberships where organization_id=team and role='ATHLETE' and status='ACTIVE')<>2
    then raise exception 'memberships'; end if;

  invitation := public.create_onflows_athlete_invite(team,coach,other_email);
  perform set_config('request.jwt.claim.sub',other::text,true);
  begin
    perform public.accept_onflows_athlete_invite(invitation,'Unconfirmed');
    raise exception 'unconfirmed email accepted';
  exception when insufficient_privilege then null; end;
  reset role;
  update auth.users set email_confirmed_at=now() where id=other;
  update public.onflows_organization_memberships set status='SUSPENDED' where organization_id=team and user_id=coach;
  set local role authenticated;
  begin
    perform public.accept_onflows_athlete_invite(invitation,'Should roll back');
    raise exception 'inactive coach accepted';
  exception when insufficient_privilege then null; end;
  reset role;
  if exists(select from public.onflows_profiles where user_id=other)
    or exists(select from public.onflows_organization_memberships where organization_id=team and user_id=other)
    or not exists(select from public.onflows_connection_invites where id=invitation and status='PENDING')
    then raise exception 'partial acceptance'; end if;
  update public.onflows_organization_memberships set status='ACTIVE' where organization_id=team and user_id=coach;
  update public.onflows_connection_invites set created_at=now()-interval '8 days',expires_at=now()-interval '1 day' where id=invitation;
  set local role authenticated;
  if public.inspect_onflows_athlete_invite(invitation) is not null then raise exception 'expired link still visible'; end if;
  begin
    perform public.accept_onflows_athlete_invite(invitation,'Expired');
    raise exception 'expired invite accepted';
  exception when insufficient_privilege then null; end;
  perform set_config('request.jwt.claim.sub',manager::text,true);
  if public.create_onflows_athlete_invite(team,coach,other_email)=invitation then raise exception 'failed reissue'; end if;
  reset role;
end $$;
select 'passed' as guided_athlete_invitation_test;
rollback;

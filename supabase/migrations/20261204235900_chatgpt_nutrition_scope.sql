alter table public.onflows_chatgpt_grants drop constraint onflows_chatgpt_grants_scopes_check,
  add constraint onflows_chatgpt_grants_scopes_check check (
    scopes <@ array['plan.read','calendar.write','nutrition.read'] and 'plan.read'=any(scopes)
  );

create function public.create_onflows_chatgpt_nutrition_roster(
  p_actor uuid, p_aliases text[], p_write boolean, p_code_hash text, p_challenge text
) returns boolean language plpgsql security invoker set search_path='' as $$
begin
  if not public.create_onflows_chatgpt_roster(p_actor,p_aliases,p_write,p_code_hash,p_challenge) then
    return false;
  end if;
  if exists (select 1 from unnest(p_aliases) as a(alias)
             where (public.onflows_assistant_access(alias,p_actor)->>'can_view_recovery')::boolean) then
    update public.onflows_chatgpt_grants set scopes=array_append(scopes,'nutrition.read')
      where code_hash=p_code_hash and actor=p_actor;
  end if;
  return true;
end $$;
revoke all on function public.create_onflows_chatgpt_nutrition_roster(uuid,text[],boolean,text,text)
  from public, anon, authenticated;
grant execute on function public.create_onflows_chatgpt_nutrition_roster(uuid,text[],boolean,text,text)
  to service_role;

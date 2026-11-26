-- Production security policy: the publicly known unlimited key is compromised.
-- Apply after 001, 002 and 003. Random customer keys and their devices survive.
begin;

alter table public.licenses drop constraint if exists licenses_universal_key_check;

update public.licenses
  set status = 'revoked', is_universal = false, updated_at = now(),
      activated_device_fingerprint = null, activation_instance_id = null
  where regexp_replace(upper(license_key), '[[:space:]-]', '', 'g') = 'ELECTRO123456789';

with released as (
  update public.license_devices d set deactivated_at = now()
    from public.licenses l
    where d.license_id = l.id and d.deactivated_at is null
      and regexp_replace(upper(l.license_key), '[[:space:]-]', '', 'g') = 'ELECTRO123456789'
    returning d.*
)
insert into public.license_activation_events(license_id, action, device_fingerprint, instance_id, user_agent)
  select license_id, 'deactivate', device_fingerprint, instance_id,
    'migration/004-public-key-revoked' from released;

-- Migration 003 allowed only the known public key to be universal. After its
-- revocation, all existing legitimate random licenses retain their two slots.
do $$
begin
  if not exists (select 1 from pg_constraint where conrelid = 'public.licenses'::regclass
                 and conname = 'licenses_no_universal_grants_check') then
    alter table public.licenses add constraint licenses_no_universal_grants_check
      check (not is_universal);
  end if;
  if not exists (select 1 from pg_constraint where conrelid = 'public.licenses'::regclass
                 and conname = 'licenses_public_key_revoked_check') then
    alter table public.licenses add constraint licenses_public_key_revoked_check
      check (regexp_replace(upper(license_key), '[[:space:]-]', '', 'g') <> 'ELECTRO123456789'
             or status = 'revoked');
  end if;
end;
$$;

create or replace function public.license_policy()
returns jsonb language sql stable security definer set search_path = public as $$
  select jsonb_build_object('schema_version', 4, 'normal_device_limit', 2, 'universal_device_limit', 0);
$$;
revoke all on function public.license_policy() from public, anon, authenticated;
grant execute on function public.license_policy() to service_role;
commit;

-- Apply after 001 and 002, including on databases where the shared key exists.
-- Normal keys: two active fingerprints. ELECTRO123456789: no device limit.
begin;

-- Keep existing shared activations while giving every key per-device sessions.
do $$
begin
  if to_regclass('public.license_devices') is null then
    alter table public.shared_license_devices rename to license_devices;
  end if;
end;
$$;
create index if not exists license_devices_active_idx
  on public.license_devices (license_id) where deactivated_at is null;
alter table public.license_devices enable row level security;
revoke all on public.license_devices from public, anon, authenticated;
grant all on public.license_devices to service_role;

-- Import the former single-device bindings. Clear those obsolete columns so
-- rerunning this migration cannot resurrect a subsequently released device.
insert into public.license_devices (
  license_id, device_fingerprint, instance_id, activated_at, last_validated_at,
  last_ip, last_user_agent
)
select id, activated_device_fingerprint, activation_instance_id,
  coalesce(activated_at, now()), coalesce(last_validated_at, activated_at, now()),
  last_validation_ip, last_user_agent
from public.licenses
where activated_device_fingerprint is not null and activation_instance_id is not null
on conflict (license_id, device_fingerprint) do nothing;
update public.licenses set activated_device_fingerprint = null, activation_instance_id = null
where activated_device_fingerprint is not null or activation_instance_id is not null;

update public.licenses
  set is_universal = (license_key = 'ELECTRO123456789'), updated_at = now()
  where is_universal is distinct from (license_key = 'ELECTRO123456789');

-- If a previously shared key becomes normal, keep its oldest two active devices.
with ranked as (
  select d.license_id, d.device_fingerprint,
    row_number() over (partition by d.license_id order by d.activated_at, d.device_fingerprint) as slot
  from public.license_devices d join public.licenses l on l.id = d.license_id
  where not l.is_universal and d.deactivated_at is null
), released as (
  update public.license_devices d set deactivated_at = now()
  from ranked r where r.slot > 2 and r.license_id = d.license_id
    and r.device_fingerprint = d.device_fingerprint returning d.*
)
insert into public.license_activation_events(license_id, action, device_fingerprint, instance_id, user_agent)
  select license_id, 'deactivate', device_fingerprint, instance_id, 'migration/003-device-limit' from released;
do $$
begin
  if not exists (select 1 from pg_constraint where conrelid = 'public.licenses'::regclass
                 and conname = 'licenses_universal_key_check') then
    alter table public.licenses add constraint licenses_universal_key_check
      check (is_universal = (license_key = 'ELECTRO123456789'));
  end if;
end;
$$;

-- Compatibility for existing admin queries. This view has no public grants.
create or replace view public.shared_license_devices as
  select d.* from public.license_devices d
  join public.licenses l on l.id = d.license_id where l.is_universal;
revoke all on public.shared_license_devices from public, anon, authenticated;
grant select on public.shared_license_devices to service_role;

create or replace function public._license_device_action(
  p_action text, p_key_hash text, p_device_fingerprint text,
  p_instance_id text, p_ip text, p_user_agent text
) returns jsonb language plpgsql security definer set search_path = public as $$
declare
  lic public.licenses%rowtype;
  device public.license_devices%rowtype;
  device_exists boolean;
  active_count integer;
  failure text;
begin
  if p_action is null or p_action not in ('activate', 'validate', 'deactivate') then
    raise exception 'Unknown license action';
  end if;
  -- Every activation/deactivation takes this lock before counting active devices.
  -- Concurrent requests for the last slot cannot both consume it.
  select * into lic from public.licenses where key_hash = p_key_hash for update;
  if not found then return jsonb_build_object('ok', false, 'code', 'NOT_FOUND'); end if;
  if p_device_fingerprint is null or p_device_fingerprint !~ '^[a-f0-9]{64}$'
      or p_instance_id is null or length(p_instance_id) not between 8 and 128 then
    return jsonb_build_object('ok', false, 'code', 'INSTANCE_MISMATCH');
  end if;
  if p_action <> 'deactivate' then
    if lic.status = 'revoked' then failure := 'REVOKED';
    elsif lic.status = 'expired' or lic.expires_at <= now() then
      failure := 'EXPIRED';
      update public.licenses set status = 'expired', updated_at = now() where id = lic.id;
    end if;
  end if;
  select * into device from public.license_devices
    where license_id = lic.id and device_fingerprint = p_device_fingerprint;
  device_exists := found;
  select count(*) into active_count from public.license_devices
    where license_id = lic.id and deactivated_at is null;

  if failure is null then
    if p_action = 'activate' then
      -- Reinstall/reactivation on the same fingerprint occupies the same slot.
      if not lic.is_universal and active_count >= 2
          and (not device_exists or device.deactivated_at is not null) then
        failure := 'DEVICE_LIMIT_REACHED';
      end if;
    elsif not device_exists or device.deactivated_at is not null then
      failure := 'DEVICE_MISMATCH';
    elsif device.instance_id is distinct from p_instance_id then
      failure := 'INSTANCE_MISMATCH';
    end if;
  end if;
  if failure is not null then
    insert into public.license_activation_events(license_id, action, device_fingerprint, instance_id, ip, user_agent)
      values (lic.id, 'reject', p_device_fingerprint, p_instance_id, nullif(p_ip, '')::inet, p_user_agent);
    return jsonb_build_object('ok', false, 'code', failure);
  end if;
  if p_action = 'activate' then
    insert into public.license_devices(license_id, device_fingerprint, instance_id, last_ip, last_user_agent)
      values (lic.id, p_device_fingerprint, p_instance_id, nullif(p_ip, '')::inet, p_user_agent)
      on conflict (license_id, device_fingerprint) do update set
        instance_id = excluded.instance_id, activated_at = now(), last_validated_at = now(),
        deactivated_at = null, last_ip = excluded.last_ip, last_user_agent = excluded.last_user_agent
      returning * into device;
  elsif p_action = 'validate' then
    update public.license_devices set last_validated_at = now(),
      last_ip = nullif(p_ip, '')::inet, last_user_agent = p_user_agent
      where license_id = lic.id and device_fingerprint = p_device_fingerprint returning * into device;
  else
    update public.license_devices set deactivated_at = now()
      where license_id = lic.id and device_fingerprint = p_device_fingerprint returning * into device;
  end if;
  update public.licenses set updated_at = now() where id = lic.id;
  insert into public.license_activation_events(license_id, action, device_fingerprint, instance_id, ip, user_agent)
    values (lic.id, p_action, p_device_fingerprint, p_instance_id, nullif(p_ip, '')::inet, p_user_agent);
  select count(*) into active_count from public.license_devices
    where license_id = lic.id and deactivated_at is null;
  return jsonb_build_object('ok', true, 'license', public._license_payload(lic) || jsonb_build_object(
    'is_universal', lic.is_universal, 'device_limit', case when lic.is_universal then null else 2 end,
    'active_devices', active_count, 'activated_at', device.activated_at, 'last_validated_at', device.last_validated_at));
end;
$$;
revoke all on function public._license_device_action(text,text,text,text,text,text) from public, anon, authenticated;

create or replace function public.activate_license(
  p_key_hash text, p_device_fingerprint text, p_instance_id text,
  p_ip text default null, p_user_agent text default null
) returns jsonb language sql security definer set search_path = public as $$
  select public._license_device_action('activate', p_key_hash, p_device_fingerprint, p_instance_id, p_ip, p_user_agent);
$$;
create or replace function public.validate_license(
  p_key_hash text, p_device_fingerprint text, p_instance_id text,
  p_ip text default null, p_user_agent text default null
) returns jsonb language sql security definer set search_path = public as $$
  select public._license_device_action('validate', p_key_hash, p_device_fingerprint, p_instance_id, p_ip, p_user_agent);
$$;
create or replace function public.deactivate_license(
  p_key_hash text, p_device_fingerprint text, p_instance_id text,
  p_ip text default null, p_user_agent text default null
) returns jsonb language sql security definer set search_path = public as $$
  select public._license_device_action('deactivate', p_key_hash, p_device_fingerprint, p_instance_id, p_ip, p_user_agent);
$$;
revoke all on function public.activate_license(text,text,text,text,text) from public, anon, authenticated;
revoke all on function public.validate_license(text,text,text,text,text) from public, anon, authenticated;
revoke all on function public.deactivate_license(text,text,text,text,text) from public, anon, authenticated;
grant execute on function public.activate_license(text,text,text,text,text) to service_role;
grant execute on function public.validate_license(text,text,text,text,text) to service_role;
grant execute on function public.deactivate_license(text,text,text,text,text) to service_role;
drop function if exists public._shared_license_action(text,text,text,text,text,text);

create or replace function public.license_policy()
returns jsonb language sql stable security definer set search_path = public as $$
  select jsonb_build_object('schema_version', 3, 'normal_device_limit', 2, 'universal_device_limit', null);
$$;
revoke all on function public.license_policy() from public, anon, authenticated;
grant execute on function public.license_policy() to service_role;
commit;

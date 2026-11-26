-- Run after 001_license_schema.sql. Shared keys retain separate device sessions.
begin;
alter table public.licenses add column if not exists is_universal boolean not null default false;
create table if not exists public.shared_license_devices (
  license_id uuid not null references public.licenses(id) on delete cascade,
  device_fingerprint text not null check (device_fingerprint ~ '^[a-f0-9]{64}$'),
  instance_id text not null,
  activated_at timestamptz not null default now(),
  last_validated_at timestamptz not null default now(),
  deactivated_at timestamptz,
  last_ip inet,
  last_user_agent text,
  primary key (license_id, device_fingerprint)
);
alter table public.shared_license_devices enable row level security;
revoke all on public.shared_license_devices from public, anon, authenticated;
grant all on public.shared_license_devices to service_role;
grant all on public.licenses, public.license_activation_events to service_role;
grant usage, select on sequence public.license_activation_events_id_seq to service_role;

create or replace function public._shared_license_action(
  p_action text, p_key_hash text, p_device_fingerprint text,
  p_instance_id text, p_ip text, p_user_agent text
) returns jsonb language plpgsql security definer set search_path = public as $$
declare
  lic public.licenses%rowtype;
  device public.shared_license_devices%rowtype;
  failure text;
begin
  select * into lic from public.licenses where key_hash = p_key_hash for update;
  -- NULL delegates ordinary licenses to their existing device-lock functions.
  if not found or not lic.is_universal then return null; end if;
  if p_action not in ('activate', 'validate', 'deactivate') then
    raise exception 'Unknown license action';
  end if;
  if p_device_fingerprint is null or p_device_fingerprint !~ '^[a-f0-9]{64}$'
      or p_instance_id is null or length(p_instance_id) < 8 then
    return jsonb_build_object('ok', false, 'code', 'INSTANCE_MISMATCH');
  end if;
  if p_action <> 'deactivate' then
    if lic.status = 'revoked' then failure := 'REVOKED';
    elsif lic.status = 'expired' or lic.expires_at <= now() then
      failure := 'EXPIRED';
      update public.licenses set status = 'expired', updated_at = now() where id = lic.id;
    end if;
  end if;
  select * into device from public.shared_license_devices
    where license_id = lic.id and device_fingerprint = p_device_fingerprint;
  if p_action <> 'activate' and failure is null then
    if not found or device.deactivated_at is not null then failure := 'DEVICE_MISMATCH';
    elsif device.instance_id is distinct from p_instance_id then failure := 'INSTANCE_MISMATCH';
    end if;
  end if;
  if failure is not null then
    insert into public.license_activation_events(license_id, action, device_fingerprint, instance_id, ip, user_agent)
      values (lic.id, 'reject', p_device_fingerprint, p_instance_id, nullif(p_ip, '')::inet, p_user_agent);
    return jsonb_build_object('ok', false, 'code', failure);
  end if;
  if p_action = 'activate' then
    insert into public.shared_license_devices(license_id, device_fingerprint, instance_id, last_ip, last_user_agent)
      values (lic.id, p_device_fingerprint, p_instance_id, nullif(p_ip, '')::inet, p_user_agent)
      on conflict (license_id, device_fingerprint) do update
      set instance_id = excluded.instance_id, activated_at = now(), last_validated_at = now(),
          deactivated_at = null, last_ip = excluded.last_ip, last_user_agent = excluded.last_user_agent
      returning * into device;
  elsif p_action = 'validate' then
    update public.shared_license_devices set last_validated_at = now(),
      last_ip = nullif(p_ip, '')::inet, last_user_agent = p_user_agent
      where license_id = lic.id and device_fingerprint = p_device_fingerprint returning * into device;
  else
    update public.shared_license_devices set deactivated_at = now()
      where license_id = lic.id and device_fingerprint = p_device_fingerprint returning * into device;
  end if;
  update public.licenses set updated_at = now() where id = lic.id;
  insert into public.license_activation_events(license_id, action, device_fingerprint, instance_id, ip, user_agent)
    values (lic.id, p_action, p_device_fingerprint, p_instance_id, nullif(p_ip, '')::inet, p_user_agent);
  return jsonb_build_object('ok', true, 'license', public._license_payload(lic) || jsonb_build_object(
    'is_universal', true, 'activated_at', device.activated_at, 'last_validated_at', device.last_validated_at));
end;
$$;
revoke all on function public._shared_license_action(text,text,text,text,text,text) from public, anon, authenticated;

-- Public RPC definitions follow; only the service role can call them.

create or replace function public.activate_license(
  p_key_hash text,
  p_device_fingerprint text,
  p_instance_id text,
  p_ip text default null,
  p_user_agent text default null
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  license_row public.licenses%rowtype;
  shared_result jsonb;
begin
  shared_result := public._shared_license_action('activate', p_key_hash, p_device_fingerprint, p_instance_id, p_ip, p_user_agent);
  if shared_result is not null then return shared_result; end if;
  select * into license_row from public.licenses where key_hash = p_key_hash for update;
  if not found then
    return jsonb_build_object('ok', false, 'code', 'NOT_FOUND');
  end if;
  if license_row.status = 'revoked' then
    insert into public.license_activation_events (license_id, action, device_fingerprint, instance_id, ip, user_agent)
      values (license_row.id, 'reject', p_device_fingerprint, p_instance_id, nullif(p_ip, '')::inet, p_user_agent);
    return jsonb_build_object('ok', false, 'code', 'REVOKED');
  end if;
  if license_row.status = 'expired' then
    return jsonb_build_object('ok', false, 'code', 'EXPIRED');
  end if;
  if license_row.expires_at is not null and license_row.expires_at <= now() then
    update public.licenses set status = 'expired', updated_at = now() where id = license_row.id;
    return jsonb_build_object('ok', false, 'code', 'EXPIRED');
  end if;
  if license_row.activated_device_fingerprint is not null and license_row.activated_device_fingerprint <> p_device_fingerprint then
    insert into public.license_activation_events (license_id, action, device_fingerprint, instance_id, ip, user_agent)
      values (license_row.id, 'reject', p_device_fingerprint, p_instance_id, nullif(p_ip, '')::inet, p_user_agent);
    return jsonb_build_object('ok', false, 'code', 'DEVICE_MISMATCH');
  end if;
  update public.licenses
    set activated_device_fingerprint = p_device_fingerprint,
        activation_instance_id = p_instance_id,
        activated_at = coalesce(activated_at, now()),
        last_validated_at = now(),
        last_validation_ip = nullif(p_ip, '')::inet,
        last_user_agent = p_user_agent,
        deactivated_at = null,
        updated_at = now()
    where id = license_row.id
    returning * into license_row;
  insert into public.license_activation_events (license_id, action, device_fingerprint, instance_id, ip, user_agent)
    values (license_row.id, 'activate', p_device_fingerprint, p_instance_id, nullif(p_ip, '')::inet, p_user_agent);
  return jsonb_build_object('ok', true, 'license', public._license_payload(license_row));
end;
$$;
revoke all on function public.activate_license(text,text,text,text,text) from public, anon, authenticated;
grant execute on function public.activate_license(text,text,text,text,text) to service_role;

create or replace function public.validate_license(
  p_key_hash text,
  p_device_fingerprint text,
  p_instance_id text,
  p_ip text default null,
  p_user_agent text default null
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  license_row public.licenses%rowtype;
  shared_result jsonb;
begin
  shared_result := public._shared_license_action('validate', p_key_hash, p_device_fingerprint, p_instance_id, p_ip, p_user_agent);
  if shared_result is not null then return shared_result; end if;
  select * into license_row from public.licenses where key_hash = p_key_hash for update;
  if not found then return jsonb_build_object('ok', false, 'code', 'NOT_FOUND'); end if;
  if license_row.status = 'revoked' then return jsonb_build_object('ok', false, 'code', 'REVOKED'); end if;
  if license_row.status = 'expired' then return jsonb_build_object('ok', false, 'code', 'EXPIRED'); end if;
  if license_row.expires_at is not null and license_row.expires_at <= now() then
    update public.licenses set status = 'expired', updated_at = now() where id = license_row.id;
    return jsonb_build_object('ok', false, 'code', 'EXPIRED');
  end if;
  if license_row.activated_device_fingerprint is null then return jsonb_build_object('ok', false, 'code', 'DEVICE_MISMATCH'); end if;
  if license_row.activated_device_fingerprint <> p_device_fingerprint then return jsonb_build_object('ok', false, 'code', 'DEVICE_MISMATCH'); end if;
  if license_row.activation_instance_id is distinct from p_instance_id then return jsonb_build_object('ok', false, 'code', 'INSTANCE_MISMATCH'); end if;
  update public.licenses set last_validated_at = now(), last_validation_ip = nullif(p_ip, '')::inet, last_user_agent = p_user_agent, updated_at = now() where id = license_row.id returning * into license_row;
  insert into public.license_activation_events (license_id, action, device_fingerprint, instance_id, ip, user_agent)
    values (license_row.id, 'validate', p_device_fingerprint, p_instance_id, nullif(p_ip, '')::inet, p_user_agent);
  return jsonb_build_object('ok', true, 'license', public._license_payload(license_row));
end;
$$;
revoke all on function public.validate_license(text,text,text,text,text) from public, anon, authenticated;
grant execute on function public.validate_license(text,text,text,text,text) to service_role;

create or replace function public.deactivate_license(
  p_key_hash text,
  p_device_fingerprint text,
  p_instance_id text,
  p_ip text default null,
  p_user_agent text default null
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  license_row public.licenses%rowtype;
  shared_result jsonb;
begin
  shared_result := public._shared_license_action('deactivate', p_key_hash, p_device_fingerprint, p_instance_id, p_ip, p_user_agent);
  if shared_result is not null then return shared_result; end if;
  select * into license_row from public.licenses where key_hash = p_key_hash for update;
  if not found then return jsonb_build_object('ok', false, 'code', 'NOT_FOUND'); end if;
  if license_row.activated_device_fingerprint is null
     or license_row.activation_instance_id is null
     or license_row.activated_device_fingerprint <> p_device_fingerprint
     or license_row.activation_instance_id is distinct from p_instance_id then
    return jsonb_build_object('ok', false, 'code', 'DEVICE_MISMATCH');
  end if;
  update public.licenses
    set activated_device_fingerprint = null,
        activation_instance_id = null,
        activated_at = null,
        deactivated_at = now(),
        updated_at = now()
    where id = license_row.id
    returning * into license_row;
  insert into public.license_activation_events (license_id, action, device_fingerprint, instance_id, ip, user_agent)
    values (license_row.id, 'deactivate', p_device_fingerprint, p_instance_id, nullif(p_ip, '')::inet, p_user_agent);
  return jsonb_build_object('ok', true, 'license', public._license_payload(license_row));
end;
$$;
revoke all on function public.deactivate_license(text,text,text,text,text) from public, anon, authenticated;
grant execute on function public.deactivate_license(text,text,text,text,text) to service_role;

commit;

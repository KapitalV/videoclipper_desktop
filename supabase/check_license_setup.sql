-- Read-only: paste into the Supabase SQL editor to check manual setup.
select
  to_regclass('public.licenses') is not null as licenses_table_exists,
  to_regclass('public.license_activation_events') is not null as audit_table_exists,
  to_regclass('public.license_devices') is not null as devices_table_exists,
  to_regprocedure('public.activate_license(text,text,text,text,text)') is not null as activation_rpc_exists,
  to_regprocedure('public.validate_license(text,text,text,text,text)') is not null as validation_rpc_exists,
  to_regprocedure('public.deactivate_license(text,text,text,text,text)') is not null as deactivation_rpc_exists,
  to_regprocedure('public._license_device_action(text,text,text,text,text,text)') is not null as device_limit_rpc_exists,
  to_regprocedure('public.license_policy()') is not null as policy_rpc_exists,
  exists (select 1 from pg_constraint where conrelid = to_regclass('public.licenses')
    and conname = 'licenses_public_key_revoked_check') as public_key_revocation_policy_exists,
  exists (select 1 from pg_constraint where conrelid = to_regclass('public.licenses')
    and conname = 'licenses_no_universal_grants_check') as unlimited_grants_disabled;

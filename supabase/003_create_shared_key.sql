-- Obsolete shared-key seed: intentionally disabled for commercial releases.
-- Apply migrations through 004_revoke_public_shared_key.sql, then issue unique
-- random keys through the admin-authenticated /v1/licenses/generate endpoint.
do $$
begin
  raise exception 'Public shared-license provisioning is disabled. Apply migration 004 and issue unique random customer keys through /v1/licenses/generate.';
end;
$$;

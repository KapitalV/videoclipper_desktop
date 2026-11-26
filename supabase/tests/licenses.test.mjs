// Test with: node --test supabase/tests/licenses.test.mjs
// Test dependency: npm install --prefix build/license-sql-tests @electric-sql/pglite
import { PGlite } from '../../build/license-sql-tests/node_modules/@electric-sql/pglite/dist/index.js';
import { pgcrypto } from '../../build/license-sql-tests/node_modules/@electric-sql/pglite/dist/contrib/pgcrypto.js';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import assert from 'node:assert/strict';

test('legacy migration 002 enforces ordinary locks and independent shared activations', async () => {
  const db = new PGlite({ extensions: { pgcrypto } });
  try {
    await db.exec('create role anon; create role authenticated; create role service_role;');
    const initial = await readFile(new URL('../migrations/001_license_schema.sql', import.meta.url), 'utf8');
    const shared = await readFile(new URL('../migrations/002_shared_licenses.sql', import.meta.url), 'utf8');
    await db.exec(initial);
    await db.exec(shared);
    await db.exec(shared); // upgrade is safe to reapply
    await db.query(`insert into licenses(license_key,key_hash,key_last4,customer_name,customer_email,is_universal)
      values ('ELECTRO123456789','shared','6789','Test owner','test@example.com',true),
      ('ABCD-2345-EFGH-JKLM','ordinary','JKLM','Test owner','test@example.com',false)`);
    const a = 'a'.repeat(64), b = 'b'.repeat(64);
    const rpc = async (action, hash, fingerprint, instance) =>
      (await db.query(`select public.${action}_license($1,$2,$3,'127.0.0.1','test') as result`,
        [hash, fingerprint, instance])).rows[0].result;
    assert.equal((await rpc('activate','ordinary',a,'instance-a')).ok, true);
    assert.equal((await rpc('activate','ordinary',b,'instance-b')).code, 'DEVICE_MISMATCH');
    assert.equal((await rpc('activate','shared',a,'instance-a')).ok, true);
    assert.equal((await rpc('activate','shared',b,'instance-b')).ok, true);
    assert.equal((await rpc('validate','shared',a,'instance-a')).ok, true);
    assert.equal((await rpc('validate','shared',b,'instance-a')).code, 'INSTANCE_MISMATCH');
    assert.equal((await rpc('deactivate','shared',a,'instance-a')).ok, true);
    assert.equal((await rpc('validate','shared',a,'instance-a')).code, 'DEVICE_MISMATCH');
    assert.equal((await rpc('validate','shared',b,'instance-b')).ok, true);
    await db.exec("update licenses set status='revoked' where key_hash='shared'");
    assert.equal((await rpc('activate','shared',a,'instance-a')).code, 'REVOKED');
    assert.equal((await rpc('validate','shared',b,'instance-b')).code, 'REVOKED');
    await db.exec("update licenses set status='active',expires_at=now()-interval '1 day' where key_hash='shared'");
    assert.equal((await rpc('validate','shared',b,'instance-b')).code, 'EXPIRED');
    assert.equal((await rpc('activate','shared',a,'instance-a')).code, 'EXPIRED');
    assert.equal((await rpc('activate','missing',a,'instance-a')).code, 'NOT_FOUND');
    const count = (await db.query('select count(*)::int as n from shared_license_devices')).rows[0].n;
    assert.equal(count, 2);
    await db.exec('set role anon');
    await assert.rejects(() => db.query('select * from licenses'), /permission denied/);
    await assert.rejects(() => rpc('activate','shared',a,'instance-a'), /permission denied/);
    await db.exec('reset role; set role service_role');
    assert.equal((await rpc('validate','ordinary',a,'instance-a')).ok, true);
  } finally { await db.close(); }
});

test('migration 003 preserves sessions, limits normal keys to two, and leaves universal keys unlimited', async () => {
  const db = new PGlite({ extensions: { pgcrypto } });
  try {
    await db.exec('create role anon; create role authenticated; create role service_role;');
    for (const file of ['001_license_schema.sql', '002_shared_licenses.sql']) {
      await db.exec(await readFile(new URL('../migrations/' + file, import.meta.url), 'utf8'));
    }
    await db.query(`insert into licenses(license_key,key_hash,key_last4,customer_name,customer_email,is_universal)
      values ('ELECTRO123456789','shared','6789','Test owner','test@example.com',true),
      ('ABCD-2345-EFGH-JKLM','ordinary','JKLM','Test owner','test@example.com',false),
      ('ABCD-2345-EFGH-JKLN','second','JKLN','Test owner','test@example.com',false),
      ('ABCD-2345-EFGH-JKLP','formerly-shared','JKLM','Test owner','test@example.com',true)`);
    const a = 'a'.repeat(64), b = 'b'.repeat(64), c = 'c'.repeat(64);
    const rpc = async (action, hash, fingerprint, instance) =>
      (await db.query(`select public.${action}_license($1,$2,$3,'127.0.0.1','test') as result`,
        [hash, fingerprint, instance])).rows[0].result;
    const count = async hash => (await db.query(`select count(*)::int n from license_devices d
      join licenses l on l.id=d.license_id where l.key_hash=$1 and d.deactivated_at is null`, [hash])).rows[0].n;
    // Seed real pre-upgrade bindings, including an older shared key that becomes normal.
    assert.equal((await rpc('activate','ordinary',a,'instance-a')).ok, true);
    assert.equal((await rpc('activate','shared',a,'instance-a')).ok, true);
    for (const fingerprint of [a,b,c]) {
      assert.equal((await rpc('activate','formerly-shared',fingerprint,'instance-old')).ok, true);
    }
    const upgrade = await readFile(new URL('../migrations/003_device_limits.sql', import.meta.url), 'utf8');
    await db.exec(upgrade);
    await db.exec(upgrade);
    assert.equal(await count('formerly-shared'), 2);
    assert.equal((await rpc('validate','ordinary',a,'instance-a')).ok, true);
    assert.equal((await rpc('validate','shared',a,'instance-a')).ok, true);
    assert.equal((await rpc('activate','ordinary',b,'instance-b')).ok, true);
    assert.equal((await rpc('activate','ordinary',c,'instance-c')).code, 'DEVICE_LIMIT_REACHED');
    assert.equal((await rpc('validate','ordinary',c,'instance-c')).code, 'DEVICE_MISMATCH');
    assert.equal(await count('ordinary'), 2);
    // Same physical device gets a new session after reinstall, without another slot.
    const repeated = await rpc('activate','ordinary',a,'instance-reinstall');
    assert.equal(repeated.ok, true);
    assert.equal(repeated.license.device_limit, 2);
    assert.equal(repeated.license.active_devices, 2);
    assert.equal((await rpc('validate','ordinary',a,'instance-a')).code, 'INSTANCE_MISMATCH');
    assert.equal((await rpc('deactivate','ordinary',a,'instance-a')).code, 'INSTANCE_MISMATCH');
    assert.equal(await count('ordinary'), 2);
    assert.equal((await rpc('deactivate','ordinary',a,'instance-reinstall')).ok, true);
    assert.equal((await rpc('activate','ordinary',c,'instance-c')).ok, true);
    assert.equal((await rpc('validate','ordinary',b,'instance-b')).ok, true);
    assert.equal((await rpc('activate','ordinary',a,'instance-new')).code, 'DEVICE_LIMIT_REACHED');
    // Rerun must not resurrect the former single-device binding after its release.
    await db.exec(upgrade);
    assert.equal((await rpc('validate','ordinary',a,'instance-reinstall')).code, 'DEVICE_MISMATCH');
    assert.equal(await count('ordinary'), 2);
    // Activation bursts still admit only two devices for each independent normal key.
    const burst = await Promise.all([a,b,c].map(fp => rpc('activate','second',fp,'instance-other')));
    assert.equal(burst.filter(result => result.ok).length, 2);
    assert.equal(burst.filter(result => result.code === 'DEVICE_LIMIT_REACHED').length, 1);
    assert.equal(await count('second'), 2);
    for (let n = 0; n < 25; n++) {
      const fp = n.toString(16).padStart(64, '0');
      const result = await rpc('activate','shared',fp,'instance-universal');
      assert.equal(result.ok, true);
      assert.equal(result.license.device_limit, null);
      assert.equal(result.license.is_universal, true);
      assert.equal((await rpc('validate','shared',fp,'instance-universal')).ok, true);
      assert.equal('license_key' in result.license, false);
      assert.equal('key_hash' in result.license, false);
    }
    assert.equal(await count('shared'), 26);
    assert.equal((await rpc('deactivate','shared',a,'instance-a')).ok, true);
    assert.equal(await count('shared'), 25);
    for (const hash of ['ordinary', 'shared']) {
      await db.query("update licenses set status='revoked' where key_hash=$1", [hash]);
      assert.equal((await rpc('activate',hash,a,'instance-revoked')).code, 'REVOKED');
      assert.equal((await rpc('validate',hash,b,'instance-b')).code, 'REVOKED');
      await db.query("update licenses set status='active', expires_at=now()-interval '1 day' where key_hash=$1", [hash]);
      assert.equal((await rpc('activate',hash,a,'instance-expired')).code, 'EXPIRED');
      assert.equal((await rpc('validate',hash,b,'instance-b')).code, 'EXPIRED');
    }
    await assert.rejects(() => db.query("update licenses set is_universal=true where key_hash='ordinary'"), /licenses_universal_key_check/);
    await db.exec('set role anon');
    await assert.rejects(() => db.query('select * from license_devices'), /permission denied/);
    await assert.rejects(() => db.query('select * from shared_license_devices'), /permission denied/);
    await assert.rejects(() => rpc('activate','shared',a,'instance-a'), /permission denied/);
    await assert.rejects(() => db.query("select _license_device_action('activate','shared',$1,'instance-a','','')",[a]), /permission denied/);
    await db.exec('reset role; set role authenticated');
    await assert.rejects(() => db.query('select * from license_devices'), /permission denied/);
    await db.exec('reset role; set role service_role');
    assert.equal((await rpc('validate','second',a,'instance-other')).ok, true);
    const policy = (await db.query('select license_policy() policy')).rows[0].policy;
    assert.deepEqual(policy, {schema_version:3, normal_device_limit:2, universal_device_limit:null});
  } finally { await db.close(); }
});

test('obsolete manual shared-key seeds fail closed without creating grants', async () => {
  const db = new PGlite({ extensions: { pgcrypto } });
  try {
    await db.exec('create role anon; create role authenticated; create role service_role;');
    for (const file of ['001_license_schema.sql', '002_shared_licenses.sql', '003_device_limits.sql']) {
      await db.exec(await readFile(new URL('../migrations/' + file, import.meta.url), 'utf8'));
    }
    for (const file of ['003_create_shared_key.sql', 'shared_key_ready.sql']) {
      const template = await readFile(new URL('../' + file, import.meta.url), 'utf8');
      await assert.rejects(() => db.exec(template), /shared-license provisioning is disabled/);
      assert.equal((await db.query('select count(*)::int n from licenses')).rows[0].n, 0);
    }
  } finally { await db.close(); }
});

test('migration 004 revokes public grants, preserves random licenses, and prevents resurrection', async () => {
  const db = new PGlite({ extensions: { pgcrypto } });
  try {
    await db.exec('create role anon; create role authenticated; create role service_role;');
    for (const file of ['001_license_schema.sql', '002_shared_licenses.sql', '003_device_limits.sql']) {
      await db.exec(await readFile(new URL('../migrations/' + file, import.meta.url), 'utf8'));
    }
    await db.query(`insert into licenses(license_key,key_hash,key_last4,customer_name,customer_email,is_universal)
      values ('ELECTRO123456789','public-grant','6789','Former owner','owner@example.com',true),
      ('ABCD-2345-EFGH-JKLM','random-grant','JKLM','Customer','customer@example.com',false)`);
    const a = 'a'.repeat(64), b = 'b'.repeat(64), c = 'c'.repeat(64);
    const rpc = async (action, hash, fingerprint, instance) =>
      (await db.query(`select public.${action}_license($1,$2,$3,'127.0.0.1','test') as result`,
        [hash, fingerprint, instance])).rows[0].result;
    assert.equal((await rpc('activate','random-grant',a,'customer-instance')).ok, true);
    assert.equal((await rpc('activate','public-grant',a,'public-instance-a')).ok, true);
    assert.equal((await rpc('activate','public-grant',b,'public-instance-b')).ok, true);
    const randomBefore = (await db.query("select * from licenses where key_hash='random-grant'")).rows[0];
    const deviceBefore = (await db.query("select d.* from license_devices d join licenses l on d.license_id=l.id where l.key_hash='random-grant'")).rows[0];
    const upgrade = await readFile(new URL('../migrations/004_revoke_public_shared_key.sql', import.meta.url), 'utf8');
    await db.exec(upgrade);
    await db.exec(upgrade);
    assert.deepEqual((await db.query("select * from licenses where key_hash='random-grant'")).rows[0], randomBefore);
    assert.deepEqual((await db.query("select d.* from license_devices d join licenses l on d.license_id=l.id where l.key_hash='random-grant'")).rows[0], deviceBefore);
    const grant = (await db.query("select status,is_universal from licenses where key_hash='public-grant'")).rows[0];
    assert.deepEqual(grant, {status:'revoked', is_universal:false});
    assert.equal((await rpc('activate','public-grant',c,'public-instance-c')).code, 'REVOKED');
    assert.equal((await rpc('validate','public-grant',a,'public-instance-a')).code, 'REVOKED');
    const publicDevices = (await db.query("select count(*)::int n from license_devices d join licenses l on d.license_id=l.id where l.key_hash='public-grant' and d.deactivated_at is null")).rows[0].n;
    assert.equal(publicDevices, 0);
    const auditEvents = (await db.query("select count(*)::int n from license_activation_events where user_agent='migration/004-public-key-revoked'")).rows[0].n;
    assert.equal(auditEvents, 2); // rerunning does not add duplicate releases
    assert.equal((await rpc('validate','random-grant',a,'customer-instance')).ok, true);
    assert.equal((await rpc('activate','random-grant',b,'customer-instance-b')).ok, true);
    assert.equal((await rpc('activate','random-grant',c,'customer-instance-c')).code, 'DEVICE_LIMIT_REACHED');
    await assert.rejects(() => db.query("update licenses set status='active' where key_hash='public-grant'"), /licenses_public_key_revoked_check/);
    await assert.rejects(() => db.query("update licenses set is_universal=true where key_hash='random-grant'"), /licenses_no_universal_grants_check/);
    assert.deepEqual((await db.query('select license_policy() policy')).rows[0].policy,
      {schema_version:4, normal_device_limit:2, universal_device_limit:0});
    await db.exec('set role anon');
    await assert.rejects(() => rpc('activate','random-grant',c,'customer-instance-c'), /permission denied/);
  } finally { await db.close(); }
});

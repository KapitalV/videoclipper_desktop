# Manual production configuration checklist

The current audit installer is unsigned and has no production license/update
trust values. The replacement Supabase database passed an earlier readiness
check, but its hostname fails DNS lookup as of 2026-10-17. Resume or correct
the project before repeating that check. Receipt signing, private API deployment
and release signing remain pending.
Use this checklist later from `D:\electroshorts`; commands are future manual
steps. Full Windows test matrix: [RELEASE.md](RELEASE.md).

## 1. Prepare the license database and API

Current local status: Supabase credentials are saved in the protected
`license_server/.env`. The earlier successful policy version 4 check is in
`build/supabase-connection-check.json`. The latest 2026-10-17 check could not
connect: both Google and Cloudflare DNS return NXDOMAIN for the configured
project hostname. See `build/dev-network/database-check.json`. Confirm the
project reference in the dashboard and resume the project if paused, then
rerun `python -m license_server.manage check`. No customer license was created.
Receipt signing and private API deployment still require configuration.

- [ ] Back up an existing Supabase database and record which migrations were
  applied. A new database needs `001_license_schema.sql`,
  `002_shared_licenses.sql`, `003_device_limits.sql`, then
  `004_revoke_public_shared_key.sql`, in that order, from `supabase/migrations/`.
  Existing databases apply only missing migrations. Never rerun historical
  migrations after 004 or run the old shared-key seed templates.
  For a new empty project, `supabase/fresh_setup.sql` runs all four migrations
  in one transaction and finishes with readiness/policy results. It refuses
  an existing license database and seeds no licenses. Deleted customer records
  require a backup import; recreating the schema does not recover them.
- [ ] Deploy 004 and the updated API together. Migration 004 revokes the known
  public shared grant and its active device registrations, while preserving
  legitimate random customer licenses, expiry/status, instances and devices.
  Keep the existing `LICENSE_KEY_HASH_PEPPER`; changing it breaks existing hashes.
- [ ] On the private API host, provision the variables documented in
  [license_server/.env.example](license_server/.env.example): `SUPABASE_URL`,
  `SUPABASE_SECRET_KEY`, `LICENSE_ADMIN_TOKEN`, `LICENSE_KEY_HASH_PEPPER`,
  and `LICENSE_RECEIPT_PRIVATE_KEY`. Store secrets in protected server settings
  or a protected env file, never client resources or public release metadata.
  Use the new server-only `sb_secret_` key; the API also supports a legacy
  `SUPABASE_SERVICE_ROLE_KEY` JWT when the preferred secret variable is blank.
  Neither server key belongs in the desktop public release configuration.
- [ ] Generate the receipt signing pair in a trusted administrative environment.
  The server expects base64 of **32 raw Ed25519 private-key bytes**; the client
  expects base64 of the matching **32 raw public-key bytes**. These are separate
  from Tauri/minisign and Authenticode keys. Retain secure backups; do not rotate
  trust keys casually for existing customers.
- [ ] Deploy `license_server/`, its requirements and synchronized
  `backend/version.py`, with their parent as the working directory. Run Uvicorn
  behind your own trusted HTTPS endpoint. Example command structure, after
  selecting a real protected env-file path in `ELECTRO_LICENSE_SERVER_ENV`:

  ```powershell
  .\.venv\Scripts\python.exe -m uvicorn license_server.app:app --env-file $env:ELECTRO_LICENSE_SERVER_ENV --host 0.0.0.0 --port 8787
  .\.venv\Scripts\python.exe -m license_server.manage --env-file $env:ELECTRO_LICENSE_SERVER_ENV check
  ```

  Expect `schema_version: 4`, `normal_device_limit: 2`,
  `universal_device_limit: 0`, and ready RPCs. Also review the read-only
  `supabase/check_license_setup.sql`. Missing server signing material makes
  activation fail closed with 503; a successful database check alone does not
  prove receipt signing. Issue a unique staging/customer key using the
  admin-authenticated `/v1/licenses/generate` endpoint, then test activation and
  signed validation. `manage seed`, `seed-sql` and universal shared provisioning
  remain disabled. See [license_server/README.md](license_server/README.md).

## 2. Fill only the four public desktop fields

- [ ] Edit [backend/release-config.json](backend/release-config.json). It accepts
  exactly these four string fields; do not add secrets or extra fields.

| Field | Manually supplied value |
|---|---|
| `license_api_url` | Your deployed HTTPS license API base URL |
| `license_public_key` | Base64 of the matching raw 32-byte Ed25519 public key |
| `updater_endpoint` | Your trusted HTTPS update metadata URL; supported Tauri placeholders are permitted |
| `updater_public_key` | The outer-base64 Tauri/minisign public key produced by the signer, not a raw Ed25519 license key |

- [ ] Use owned HTTPS endpoints without URL credentials, fragments, development hosts or
  placeholders such as `example.com`. Packaged builds use this immutable bundled
  file and ignore editable license settings and development endpoint overrides.
- [ ] Ensure `src-tauri/tauri.conf.json` `plugins.updater.pubkey` matches
  `updater_public_key` by copying the same public value there manually. Do not
  add leading/trailing whitespace to any of the four public fields. The runtime
  reads the bundled value, but Tauri's bundler also needs its matching public key
  to create updater artifacts. The production validator rejects mismatch and
  blank configuration; no configuration is filled automatically.

## 3. Set up both forms of release signing

- [ ] Use a protected signing machine/secret store and an updater key path
  outside the repository, build artifacts and application data. For a new
  product/channel, the installed CLI supports the following manual command once
  `ELECTRO_UPDATER_KEY_PATH` names that protected external path:

  ```powershell
  npx tauri signer generate --write-keys $env:ELECTRO_UPDATER_KEY_PATH
  ```

  It prompts for a password and writes the encoded private key plus `.pub`.
  Put only the public value in the two matching public configuration locations.
  Reuse existing release keys if customers already trust them. Never use
  `--force` to replace such keys inadvertently.
- [ ] Supply `TAURI_SIGNING_PRIVATE_KEY` as the protected path or encoded key
  through the release process environment, and
  `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` through the secret store. A project `.env`
  is not the Tauri build signing environment. Do not echo these values or put
  them in command arguments, source files, logs or release metadata.
- [ ] Obtain/configure the real Windows code-signing identity. In
  `bundle.windows`, set the certificate's `certificateThumbprint`,
  `digestAlgorithm: "sha256"`, and the certificate provider's real
  `timestampUrl`/`tsp`; alternatively use a tested `signCommand` with `%1` as the
  binary-path placeholder. Keep certificate private material on the signing
  host/provider. Confirm `bundle.publisher` matches the intended legal identity.
- [ ] Resolve the signed-version tooling gate before publication. Installed
  CLI **2.11.4** exposes `signer sign` but its signing helper writes only
  `timestamp` and `file` in the authenticated trusted comment. Updater **2.12.0**
  with `requireSignedVersion: true` also requires `version:MAJOR.MINOR.PATCH`.
  Generic CLI signatures alone are insufficient. The supported PowerShell build
  pipeline runs `node scripts/sign-updates.mjs --bundle-dir` with the actual MSI
  bundle directory to produce/verify version-bound signatures after bundling.
  Keep that step successful; never disable `requireSignedVersion`
  or edit a signature comment after signing. The [pinned CLI signing source](https://raw.githubusercontent.com/tauri-apps/tauri/tauri-cli-v2.11.4/crates/tauri-cli/src/helpers/updater_signature.rs)
  confirms why the post-build step is needed. To rebuild and recheck final
  signatures later, use the supported build again with a current sidecar:

  ```powershell
  .\scripts\build-desktop.ps1 -SkipSidecarBuild
  ```

## 4. Synchronize version and rebuild the engine

- [ ] Choose the release `MAJOR.MINOR.PATCH` in root `package.json`; do not reuse
  a published version. MSI major/minor must be at most 255 and patch at most
  65,535. Keep the existing MSI upgrade code and transaction/refusal template.
- [ ] Clear audit-mode selection for production validation, then synchronize
  and check the complete version set and public configuration:

  ```powershell
  $env:ELECTRO_AUDIT_BUILD = '0'
  npm run version:sync
  npm run version:check
  node scripts/release-check.mjs --config-only
  ```

- [ ] Rebuild after any public-config, backend-source or version change:

  ```powershell
  .\.venv\Scripts\python.exe backend/build_sidecar.py --skip-deps
  node scripts/stage-runtime.mjs
  npm run test:release
  .\scripts\build-desktop.ps1 -SkipSidecarBuild
  ```

  Use the build script's documented SDK overrides only when needed. Do not use
  `-AuditBuild`. Full production preflight runs inside this script; direct
  `npm run build`/full `release:check` outside the supported pipeline is refused.
  The script sets/restores its `ELECTRO_RELEASE_PIPELINE` guard and performs the
  required post-build signing checks. Do not manually bypass that guard.
  The strict manifest rejects stale bundled config/source/version;
  copying JSON into an old bundle or altering the manifest is not a rebuild.
  Missing/invalid public values, signing environment/certificate configuration,
  x64 runtime files, MSI guards or matching manifest must stop preflight.

## 5. Validate and stage immutable release files

- [ ] Collect the exact MSI and updater signature names produced under
  `build\cargo\x86_64-pc-windows-msvc\release\bundle\msi\`. Complete
  Authenticode signing first, then sign the final unchanged MSI for the updater.
  Verify both signatures with the intended identities; record SHA-256 after all
  signing. Use the same bytes for staging, VM testing and publication.

  ```powershell
  Get-AuthenticodeSignature -LiteralPath $env:ELECTRO_RELEASE_MSI
  Get-FileHash -LiteralPath $env:ELECTRO_RELEASE_MSI -Algorithm SHA256
  ```

  `ELECTRO_RELEASE_MSI` is the exact artifact path you select. Authenticode must
  report `Valid`; updater verification must independently prove artifact and
  trusted-comment version match the configured key/release version.
- [ ] Publish staging metadata with the same plain version, release notes,
  optional ISO-8601 publication date, and `platforms.windows-x86_64` containing
  the trusted HTTPS **raw MSI** `url` and the outer-base64 `.sig` contents as
  `signature`. Do not point this channel at NSIS or ZIP payloads. The signature's
  authenticated `version:` must equal metadata and the actual app/MSI version.
  [Tauri documents the metadata format](https://v2.tauri.app/plugin/updater/).
- [ ] Serve MSI HEAD requests with a positive correct `Content-Length` up to
  2 GiB, followed by GET of exactly those same bytes; keep redirects HTTPS only.
  Test no-update, offline, timeout, size change, corrupt bytes, missing/invalid
  signature and mismatched signed version. Preserve the current installation on
  refusal/failure; retain artifacts/hashes for release records.

## 6. Complete the clean Windows two-version gate

- [ ] In fresh disposable Windows 10/11 x64 VMs without development tools or
  WebView2, install the final signed first-version MSI offline. Test packaged
  engine readiness, protected work, shutdown/crash cleanup, and activation with
  a legitimate staging license. Preserve the same Windows user and activation
  vault for the upgrade; do not copy a DPAPI vault to another user/machine.
- [ ] Build/sign a strictly newer version with the same trust keys and MSI
  upgrade code. Stage it, test Later/Now and job blocking, then perform the real
  signed update. Expect saved-key License Verification once, no repurchase or
  key entry, and no repeated version verification on the next launch.
- [ ] Test new-version offline verification/retry, expiry/revocation and device
  limits; failure must preserve legitimate saved activation until an
  authoritative invalidation and must not mark the new version verified.
- [ ] Inject installation failure/cancellation after previous-MSI removal and
  confirm actual rollback/reopen plus activation/projects/settings preservation.
  Test UAC denial, low disk, rollback-disabled refusal, both legacy NSIS scopes
  and registry views, reinstall and uninstall. MSI does not implicitly migrate
  NSIS; external WebView2 and post-commit startup are outside app-file rollback.
  Record OS builds, hashes, signatures and outcomes against [RELEASE.md](RELEASE.md).
- [ ] Approve publication only after these gates and third-party distribution
  notices/model policy are complete. Remove release signing secrets from the
  process environment after the run.

**Pending:** REQUIRES_PRODUCTION_CONFIG for real API/database trust, public
values, signing identities and release hosting; IMPLEMENTED_NOT_VERIFIED for
the version-bound production signing workflow until independently exercised;
REQUIRES_WINDOWS_TEST for clean installation, signed two-version update,
license preservation and injected recovery. No production completion is claimed.

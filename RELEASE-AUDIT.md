# ARCHITECTURE

**VERIFIED** — The existing Tauri 2/Rust desktop, React/Vite frontend, FastAPI/Python PyInstaller onedir engine, bundled FFmpeg/FFProbe, and separate Supabase-backed license server remain in place. The application version is **1.0.0** throughout; this audit does not publish a new release.

Estimated completion of the full requested commercial-release plan is **80%**. This is a work estimate, not measured test coverage: repository fixes, host tests, MSI artifact validation and exact packaged-EXE lifecycle checks are complete. The remaining approximately **20%** includes deferred production trust/signing/deployment, real signed updates, actual installation recovery and clean Windows acceptance.

**VERIFIED** — The engine, production frontend and desktop MSI were rebuilt on 18 October 2026 (Asia/Calcutta), including the portrait solo-crop height fix. Current source/configuration freshness, nine frozen-runtime cases, eight MSI table checks and all 5,002 payload files passed verification. Development-only serial handling remains outside the packaged license flow. See [DESKTOP-BUILD.md](DESKTOP-BUILD.md) for the current artifact and evidence; earlier desktop lifecycle tests remain historical.

Licensing already belongs to the backend, so the preserved startup order is desktop runtime → owned local engine → authenticated readiness → activation/license verification → studio and update check. Protected work is unavailable before licensing succeeds. Moving licensing ahead of engine creation would require an unnecessary architecture change.

# CRITICAL ISSUES

**VERIFIED** — The audit found unsafe engine discovery/fallbacks, readiness that did not establish engine identity, incomplete child cleanup, unauthenticated local APIs, editable license trust settings, locally trusted activation flags, insecure Windows vault fallback, missing once-per-version verification, absent trusted update integration, inconsistent version sources, and insufficient release/resource validation. Those paths have been replaced or constrained.

**VERIFIED** — A publicly known shared activation key granted unlimited devices. It is now rejected by the server and frontend; a new database migration revokes only that grant and blocks its reactivation. Ordinary random customer licenses are preserved in migration tests.

**REQUIRES_PRODUCTION_CONFIG** — The deployed license server must receive the receipt-signing configuration. The replacement Supabase database now passes policy version 4 readiness checks; any other existing remote deployment still needs migration `004_revoke_public_shared_key.sql`. Fixing repository code alone does not revoke a grant on a remote server.

**IMPLEMENTED_NOT_VERIFIED** — Production packaging now uses MSI. A pinned WiX template schedules old MSI removal after `InstallInitialize`, inside the rollback transaction, and refuses rollback-disabled policies and known legacy NSIS installations. Native update guards require both an MSI-origin installation and a signature-verified raw MSI payload. This closes the earlier direct NSIS replacement path. Actual interrupted/failed upgrade restoration remains a commercial release blocker. [WiX upgrade scheduling](https://docs.firegiant.com/wix3/xsd/wix/majorupgrade/), [Windows Installer rollback](https://learn.microsoft.com/en-us/windows/win32/msi/rollback-installation).

# FIXES MADE

**VERIFIED** — Native engine supervision uses exact installed paths, a random per-launch capability, hidden process creation, authenticated HTTP readiness, version/identity checks, startup cancellation and timeout, retained errors, serialized restart/shutdown, single-instance handling, and Windows Job Object ownership of descendants. Port conflicts cannot turn another listener into a trusted engine.

**VERIFIED** — The engine binds to `127.0.0.1`, rejects missing capabilities and untrusted browser origins, disables debug API documentation in packaged builds, and fails closed without a native launch token. Production media tools have no developer PATH fallback.

**VERIFIED** — Server-signed Ed25519 license receipts bind the activation, device, instance, application version, expiry, and bounded offline lease. Windows vaults require real user-bound DPAPI. Encrypted saves are atomic and synchronized. Local flags and editable verification markers do not grant access.

**VERIFIED** — Release scripts enforce a single semantic version, current sidecar source/config manifests, x64 PE resources, Python/native wheel and VC runtime presence, exact media tools, immutable public trust configuration, identical updater public keys for runtime/bundler, canonical values, HTTPS without credentials/fragments, and production signing prerequisites. The two VC runtime DLLs are staged as distinct sources for desktop-root installation, avoiding Tauri source deduplication with the engine-internal copies; byte equality is enforced. WebView2 uses the offline installer bundle setting.

**VERIFIED** — The build script handles ordinary native stderr correctly under Windows PowerShell 5 while rejecting nonzero process exits. Both behaviors were exercised on the actual build host; required SDK/resource checks remain enforced.

**IMPLEMENTED_NOT_VERIFIED** — The updater uses compiled trust roots, HTTPS, signed artifact and signed version verification, newer-version checks, bounded downloads, disk-space preflight, and engine cleanup before installer launch. Real signed installation and recovery require production services and Windows tests.

**VERIFIED** — Installed Tauri CLI 2.11.4 omits the application version from its signed trusted comment. A separate Rust/minisign build helper now signs the final MSI with timestamp/file/version, reads its real ProductVersion through Windows Installer, and independently verifies the signature with the updater's decoder. Four ephemeral cryptographic tests reject version/data/comment tampering, missing signed version, wrong keys, non-MSI payloads and wrong key passwords. Production full preflight requires the PowerShell pipeline that runs this helper after Authenticode/bundling. Actual production keys were not generated or configured. [Pinned CLI signing source](https://raw.githubusercontent.com/tauri-apps/tauri/tauri-cli-v2.11.4/crates/tauri-cli/src/helpers/updater_signature.rs).

**VERIFIED** — Rotated, redacted logs cover APP_START, APP_VERSION, LICENSE_VALID/INVALID, ENGINE_STARTING/READY/FAILED, UPDATE_CHECK/AVAILABLE/INSTALLED/FAILED, and APP_SHUTDOWN. UPDATE_INSTALLED is recorded only on a subsequent startup whose installed version matches the pending update marker. Packaged smoke tests confirm the launch token is absent from engine logs.

# FILES MODIFIED

Files edited or generated for this release audit are grouped below. The workspace has no Git repository, so this is an edit inventory, not a Git diff against a known commit. Existing unrelated reliability changes were preserved.

- Desktop: `src-tauri/src/lib.rs`, new `src-tauri/src/engine.rs`, new `src-tauri/src/updater.rs`, `src-tauri/Cargo.toml`, `src-tauri/Cargo.lock`, `src-tauri/tauri.conf.json`, new `src-tauri/tauri.audit.conf.json`, new `src-tauri/installer/main.wxs`.
- Backend runtime: `backend/app.py`, `backend/config.py`, `backend/build_sidecar.py`, new `backend/version.py`, new `backend/release-config.json`, `backend/utils/ffmpeg_locator.py`, new `backend/utils/release_logging.py`, `backend/utils/security.py`, `backend/services/licensing_service.py`.
- Frontend: `frontend/src/App.tsx`, `frontend/src/lib/api.ts`, `frontend/src/lib/licenseKey.ts`, `frontend/src/stores/useLicenseStore.ts`, `frontend/src/types.ts`, `frontend/src/components/licensing/LicenseGate.tsx`, new `frontend/src/components/layout/UpdateNotice.tsx`, new `frontend/src/generated/version.ts`, `frontend/scripts/run_tests.mjs`, `frontend/tests/reliability.test.tsx`.
- Tests: `backend/tests/test_licensing_service.py`, `backend/tests/test_license_server.py`, new `backend/tests/test_supabase_client.py`, `backend/tests/test_security.py`, new `backend/tests/test_release_security.py`, new `backend/tests/smoke_release_runtime.py`, `backend/tests/smoke_packaged_pipeline.py`.
- Build/version/documentation: `package.json`, `package-lock.json`, `frontend/package.json`, `frontend/package-lock.json`, new `scripts/version.mjs`, new `scripts/release-check.mjs`, new `scripts/release-check.test.mjs`, new `scripts/stage-runtime.mjs`, new `scripts/sign-updates.mjs`, new isolated `scripts/update-signer/Cargo.toml`, `Cargo.lock`, `src/main.rs`, `scripts/build-desktop.ps1`, `.gitignore`, `README.md`, new `RELEASE.md`, new `RELEASE-CONFIG-CHECKLIST.md`, this `RELEASE-AUDIT.md`, `src-tauri/binaries/README.md`.
- License server: `license_server/app.py`, new `license_server/receipts.py`, `license_server/key_utils.py`, `license_server/supabase_client.py`, `license_server/manage.py`, `license_server/requirements.txt`, `license_server/.env.example`, `license_server/README.md`.
- Database policy: new `supabase/migrations/004_revoke_public_shared_key.sql`, new `supabase/fresh_setup.sql`, `supabase/check_license_setup.sql`, `supabase/003_create_shared_key.sql`, `supabase/shared_key_ready.sql`, `supabase/tests/licenses.test.mjs`. Historical migrations 001–003 were preserved.
- Generated artifacts: rebuilt engine onedir under `src-tauri/binaries/electro-engine-x86_64-pc-windows-msvc/`, rebuilt frontend under `frontend/dist/`, and build evidence under `build/`. Media binaries were validated and packaged, rather than replaced with a different media architecture.
- Development browser testing follow-up: `frontend/vite.config.ts`, new `scripts/dev_engine.py`, new `backend/tests/test_dev_serial_runner.py`, and new `frontend/tests/dev-serial.test.tsx`. The explicit test launcher outside the packaged backend accepts the requested serial only in an authenticated, isolated source session. Frontend acceptance also requires a development build and its explicit flag. Production build checks exclude the serial; live test evidence is in `build/dev-network/serial-verification.json`. This is a development aid, not evidence of production license activation or the full licensed media pipeline.
- 2026-10-17 fixes and checks: new durable `scripts/dev-network.mjs`, new `scripts/dev-network.test.mjs`, new `scripts/smoke-dev-network.py`, `backend/services/video_renderer.py`, new `backend/tests/test_solo_portrait_render.py`, and expanded `frontend/src/components/licensing/LicenseGate.tsx` / `frontend/tests/dev-serial.test.tsx`. A real development pipeline found an undefined `source_h` in solo portrait cropping; the source now loads height alongside width. The expired development-session UI now allows the same test serial to be entered again. Production license verification is unchanged.

# LICENSE FLOW

**REQUIRES_PRODUCTION_CONFIG** — On 2026-10-17 the configured replacement Supabase hostname returned NXDOMAIN from Google and Cloudflare DNS. The remote database could not be reached; its earlier successful check below is historical. The project must be resumed or its reference corrected before rechecking remote readiness. Current evidence: `build/dev-network/database-check.json`. Local development serial activation is independent of the remote database and is not proof of production licensing.

**VERIFIED** — The replacement Supabase project's credentials were saved only in the local private API environment, with file access limited to the current user, SYSTEM and Administrators. A real `license_server.manage check` passed: connected, schema/RPCs ready, schema version 4, two devices per normal license and zero universal grants. No license was created. Credential-free evidence is in `build/supabase-connection-check.json`. Receipt signing remains unconfigured, and private API deployment has not been verified; this does not establish production activation readiness.

**VERIFIED** — Missing activation opens the Activation page and protected backend work returns a license-required error. An already valid current-version signed receipt permits normal startup, including its bounded offline grace period. Online validation can renew it; expiry and clock sanity are rechecked during the session.

**VERIFIED** — For a new application version, the existing activation is retained and the License Verification page renders before verification. Only a valid server-signed receipt for the current version updates `last_license_verified_app_version`. Successful verification opens the studio; the next startup at that version skips the page. Temporary network/proxy errors retain the activation and expose Retry. Authoritative invalid/revoked/expired results return to activation. Tests exercise the v1.0.0/v1.0.1 state transition, UI page selection, cryptographic tampering, and real Windows DPAPI; an actual installed two-version upgrade has not been run.

**REQUIRES_PRODUCTION_CONFIG** — Supply the HTTPS license API and raw Ed25519 public key in `backend/release-config.json`, and deploy the server-only private receipt key securely. Client bundles contain no license-server private key or Supabase service-role credential. Deploy the updated server and migrations before customer rollout.

# UPDATE FLOW

**IMPLEMENTED_NOT_VERIFIED** — After a licensed studio opens, the native updater checks its compiled HTTPS endpoint. A newer version offers Update Now/Later; active processing disables the install button. The frontend supplies neither executable URLs nor installer arguments. Tauri verifies the minisign artifact and its signed version; unsigned downloads and downgrades are rejected. HEAD size, streamed size, positive size limit, disk space, timeouts, and raw MSI format are checked before writing pending update state or stopping the engine. Installer launch failure restarts the owned engine. The installer requests restart and the next version runs the license-verification flow.

**VERIFIED** — The updater refuses NSIS/unknown installation origins before requesting metadata and independently rechecks before download. The UI provides manual migration guidance. A signed NSIS/ZIP payload is also refused on an MSI installation; the format check supplements signature verification and does not replace full Windows Installer package validation. Native tests cover both guards. Existing NSIS customers require a separately validated migration procedure; automatic migration is not implemented.

**VERIFIED** — Native tests cover insecure locations, incorrect/missing/excessive HEAD sizes, download size changes, cancellation, and propagation of signature failures. Network/offline check failures allow the current application to continue. These tests do not constitute a real signed update installation.

**REQUIRES_PRODUCTION_CONFIG** — Configure the trusted metadata endpoint, Tauri/minisign public key, external updater signing key, Authenticode certificate/signing command, and signed-version metadata. All four public trust fields are currently intentionally blank; the production build guard refuses this configuration. Audit mode relaxes build configuration/signing checks only and does not grant a license.

**REQUIRES_PRODUCTION_CONFIG** — Production configuration is deferred at the user's request. `RELEASE-CONFIG-CHECKLIST.md` is the manual plan for filling public values, deploying server secrets/migrations, signing, rebuilding the sidecar, publishing immutable signed bytes and performing the two-version Windows gate. No real services, private release keys or certificate identities were invented or changed.

**REQUIRES_WINDOWS_TEST** — Test v1.0.0 → v1.0.1, no-update/offline behavior, interrupted/corrupt/signature-invalid downloads, UAC refusal, disk exhaustion, installer/restart failure, rollback-disabled refusal, legacy NSIS refusal, and MSI failure after previous-version removal in disposable VMs. The rollback scope is MSI-managed application files/registry before commit. External WebView2 installation and post-commit application failure are separate; automatic restart of the rolled-back version is not guaranteed. Do not claim demonstrated recovery until it passes these tests.

# ENGINE STARTUP FLOW

**VERIFIED** — The single desktop instance resolves the exact resource executable, finds a free loopback port, launches it with CREATE_NO_WINDOW and a per-launch token, assigns a kill-on-close Job Object, and polls actual HTTP readiness with bounded requests. Readiness requires HTTP 200, correct engine identity/version/token and bundled media availability. Failures persist for late UI subscriptions; the UI shows Retry Engine. Restart/shutdown are serialized. Normal exit, early failure, and Job Object closure terminate owned processes; tests prove a running descendant is terminated too.

**REQUIRES_WINDOWS_TEST** — Installed GUI/visible-window behavior, duplicate launch and forced termination on clean systems, suspend/resume, antivirus interaction, and cold slow startup need clean Windows tests. Host EXE lifecycle checks passed as recorded below. There is a small spawn-to-Job-Object-assignment interval that must be included in crash testing.

# WINDOWS COMPATIBILITY

**VERIFIED** — Host validation ran on Windows 11 x64 (10.0.26200), with Python 3.12.10 and the MSVC x64 Rust target. A real frozen engine started using a system-only PATH without developer runtimes. Bundled CPU video encoding/probing and MediaPipe/import startup succeeded. This host is a development machine, not a clean VM.

**VERIFIED** — The exact executable extracted from the finished MSI passed five lifecycle smoke cases on this host: automatic authenticated engine startup with a system-only PATH, unauthenticated health rejection, a second desktop launch exiting without another engine, normal window-close cleanup, and forced desktop termination killing its engine. It was staged with byte-identical root DLL/media links and an engine-resource junction to the validated build payload. The run reused only the earlier smoke-created empty database after read-only validation; no license/settings vault was present. Evidence records the packaged EXE's SHA-256. The loose build EXE also passed separately. These are actual EXE tests; they do not establish fresh installer or visual UI compatibility on clean VMs.

| Evidence | Result | Location |
|---|---|---|
| Python regression/security suite | 85 passed | `build/python-release-tests.log` |
| Current source backend regression suite, 2026-10-17 | 103 passed, including real portrait encode/decode | `build/dev-network/backend-regression-tests.log` |
| Current frontend regression suite, 2026-10-17 | 26 passed, including expired test-session recovery and production gates | `build/dev-network/frontend-regression-tests.log` |
| Durable network launcher | 5 passed; actual engine/proxy readiness checked | `scripts/dev-network.test.mjs`, `build/dev-network/processes.json` |
| Source development API/media end-to-end test, 2026-10-17 | Passed in 108.11s; one real ready 1080x1920 clip, 112 replayed SSE events, full decode/media/SQLite checks | `build/dev-network/e2e-report.json`, `DEVELOPMENT-TEST-REPORT.md` |
| Current sidecar freshness guard | Passed after 18 October rebuild; earlier stale-engine rejection retained | `build/desktop-build-20261017/release-check.log`, `build/dev-network/stale-sidecar-guard.log` |
| Private API and modern Supabase server-key tests | 21 passed in focused follow-up run; no remote service used | `build/supabase-server-key-tests.log` |
| One-transaction fresh database setup | 3 passed, including rerun refusal and rollback | `build/fresh-setup-tests.log`, rerunnable source `build/fresh-setup.test.mjs` |
| Native Windows engine/updater tests | 22 passed | `build/rust-msi-release-tests.log` |
| Frontend reliability/license/startup tests | 9 passed | `build/frontend-release-tests.log` |
| Version/release guard tests | Version consistent; 11 passed | `build/msi-release-guard-tests.log` |
| Version-bound signing compatibility | 4 passed, ephemeral test keys only | `build/update-signer-tests.log` |
| Windows PowerShell 5 native command handling | Stderr-success and nonzero-exit rejection passed | `build/build-command-check.log` |
| Current packaged runtime smoke | 9 cases passed after rebuild | `build/desktop-build-20261017/runtime-smoke.log`, `build/runtime-release-f7_xmayz/results.json` |
| Historical packaged MSI-origin desktop lifecycle smoke | 5 cases passed on the earlier executable; not rerun on current build | `build/desktop-launch-smoke-msi.json`, `build/desktop-launch-smoke-msi.log` |
| Historical loose build desktop lifecycle smoke | 5 cases passed on the earlier executable | `build/desktop-launch-smoke.json` |
| Disposable database policy/migration tests | 4 passed | `build/sql-release-tests.log` (`node --test supabase/tests/licenses.test.mjs`) |
| Current sidecar build/import smoke | Passed | `build/desktop-audit-build-20261017.log`, sidecar `release-build.json` |
| Current desktop/MSI audit build | Completed unsigned audit artifact after verified WebView2 download recovery | `build/desktop-build-20261017/bundle-resume.log`, `build/desktop-build-20261017/build-result.json` |
| Current MSI/CAB validation | 5,002 files; eight table checks, integrity and all payload hashes passed | `build/desktop-build-20261017/installer-msi-table-verification.json`, `build/desktop-build-20261017/payload-hashes.json` |
| Historical NSIS archive contents/integrity | Listing and full archive test passed; 5,008 files | `build/installer-archive-nsis-list.log`, `build/installer-archive-nsis-test.log` |

**REQUIRES_WINDOWS_TEST** — Clean Windows 10 x64 and Windows 11 x64 fresh install, offline WebView2 installation, actual UI/CSP behavior, complete licensed media pipeline, GPU/CPU paths, upgrade/reinstall/uninstall, shortcuts/icon/publisher, and user/license data preservation remain untested. See `RELEASE.md` for the acceptance matrix. The full licensed pipeline smoke script now requires a genuine configured test license rather than a development bypass; it was not run without one.

**VERIFIED** — Installer-template review shows engine license/settings/database/projects under the user's `ElectroShorts` folders are outside MSI-managed installation resources. The MSI template does not add customer-data removal actions. Actual install/upgrade/uninstall preservation still requires Windows VM validation.

# REMAINING RISKS

- **REQUIRES_PRODUCTION_CONFIG** — Deploy license signing and migration 004; configure trusted update services and signing. Confirm the legal publisher and third-party binary/model redistribution notices. Do not distribute an audit artifact commercially.
- **REQUIRES_WINDOWS_TEST** — Demonstrate MSI restoration after failed/cancelled upgrades and validate the separate legacy NSIS migration procedure. Complete the clean Windows acceptance matrix and critical two-version license/update test.
- **REQUIRES_PRODUCTION_CONFIG** — Whisper model weights are not bundled. A cold transcription cache needs model provisioning/download; cloud features need the user's configured provider credentials and connectivity. Existing model caches are preserved.
- **REQUIRES_WINDOWS_TEST** — DPAPI is bound to the Windows user/machine. A copied vault or weak legacy AES vault is rejected and may require normal activation recovery. Verify legitimate same-user upgrade/reinstall preservation on the signed installer.
- **IMPLEMENTED_NOT_VERIFIED** — Build guards and focused security tests do not establish a complete native dependency vulnerability audit or a penetration test of deployed services.

# BUILD/INSTALLER LOCATION

**VERIFIED** — Rebuilt engine: `D:/electroshorts/src-tauri/binaries/electro-engine-x86_64-pc-windows-msvc/electro-engine-x86_64-pc-windows-msvc.exe`. Its manifest binds version/config/source hash and is checked before desktop packaging.

**VERIFIED** — Current audit installer: `D:/electroshorts/build/cargo/x86_64-pc-windows-msvc/release/bundle/msi/ElectroShorts Audit_1.0.0_x64_en-US.msi`.

- Rebuilt and verified: **18 October 2026 (Asia/Calcutta)**; full report in [DESKTOP-BUILD.md](DESKTOP-BUILD.md).
- Size: **738,207,879 bytes** (approximately 704 MiB).
- SHA-256: `FFD1724A2B81CC6EAB262B34129F92BEF4C34B840CE87FB7E7FC3888C20D7F61`.
- Authenticode: **NotSigned**, expected for the explicit audit build.
- Product/version/publisher: **ElectroShorts Audit / 1.0.0 / ElectroShorts**.
- Actual MSI tables: **5,002** file rows, including all **4,997** engine destinations, root/runtime/media files and desktop. Summary identifies x64/per-machine. Actual execute sequence is `InstallInitialize` **1500** → `RemoveExistingProducts` **1501** → `InstallFinalize` **6600**. Rollback-disabled/legacy NSIS launch conditions and all eight registry searches are present. Outer MSI integrity and full CAB streaming decode/hash checks passed; all engine, media and CRT payload hashes match current staged sources. Packaged desktop/source equivalence is explained below.
- Embedded offline WebView2 installer: **214,156,024 bytes**, valid Microsoft Authenticode signature and bytes matching the verified official download. Application CAB: **521,851,444 bytes**. Installer verification extracted these only as data; the installer was not run as an installation on this host.

**VERIFIED** — Current loose build executable: `D:/electroshorts/build/cargo/x86_64-pc-windows-msvc/release/electroshorts.exe`, **5,037,568 bytes**, SHA-256 `13C9B72BA46368C0144D157893CC38AFE6CB439D923CC4866A33D1AB33776171`. Its packaged counterpart has SHA-256 `59B721D672E55813B5E98F1244A50123F1847BFBF27122181D1B6A2011A40671`. They differ only by Tauri's three-byte `UNK` → `MSI` installation-origin marker; all other bytes are identical. Current proof is in `build/desktop-build-20261017/payload-hashes.json`.

**IMPLEMENTED_NOT_VERIFIED** — Desktop window lifecycle tests were not rerun on this rebuilt executable. The earlier five-case packaged/loose lifecycle results remain historical. The prior report and MSI table evidence are preserved under `build/desktop-build-20261017/RELEASE-AUDIT-before-rebuild.md` and `previous-msi-tables/`.

**VERIFIED** — The historical NSIS audit artifact and its verification evidence remain under `build/` for diagnostics. They are not the current release installer. Production packaging and automated updates now require MSI.

**REQUIRES_PRODUCTION_CONFIG** — No commercially signed/configured installer or published release has been produced by this audit.

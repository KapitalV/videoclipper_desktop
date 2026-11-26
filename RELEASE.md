# Windows x64 release procedure

The supported release target is `x86_64-pc-windows-msvc` on Windows 10/11 x64.
This repository is not configured for commercial distribution until the public
license/updater trust configuration and external release signing are supplied.
An **ElectroShorts Audit** artifact is for local validation only.
Follow [RELEASE-CONFIG-CHECKLIST.md](RELEASE-CONFIG-CHECKLIST.md) when filling
the deferred production configuration manually.

## Version and trust configuration

1. Set `version` in the root `package.json` to `MAJOR.MINOR.PATCH`.
2. Run `npm run version:sync`, then `npm run version:check`. The frontend,
   both npm lockfiles, Cargo package, Tauri installer, and generated backend/UI
   version modules must agree. Release metadata must use that same version.
   MSI supports major/minor values up to 255 and patch values up to 65,535;
   keep release versions within those limits. Do not reuse a release version.
3. Fill `backend/release-config.json` with public values only:
   - `license_api_url`: the deployed, trusted HTTPS license API base URL.
   - `license_public_key`: base64 encoding of the raw 32-byte Ed25519 public key
     used to verify signed license leases issued by that server.
   - `updater_endpoint`: the trusted HTTPS Tauri update metadata URL. Tauri
     endpoint placeholders may be included if the release service needs them.
   - `updater_public_key`: the base64 Tauri/minisign public key that verifies
     updater signatures. Metadata is configured to require the signed version.
   Copy this same public value to `plugins.updater.pubkey` in the Tauri config;
   preflight refuses a mismatch. Use canonical values without outer whitespace.
4. Configure `bundle.windows.certificateThumbprint` or `signCommand` in the
   Tauri configuration with the commercial Windows Authenticode signing setup.
   `bundle.publisher` currently says `ElectroShorts`; confirm its legal identity
   and certificate match before shipping.
5. Supply `TAURI_SIGNING_PRIVATE_KEY` and, if needed,
   `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` through the protected build environment.
   Do not put private signing keys, Supabase service-role keys, API credentials,
   or customer license keys into the client configuration or source tree.

The release validator checks HTTPS URLs and public-key formats, but it cannot
prove that the configured domain/key belongs to the business. Establish that
trust out of band and retain signing-key backups securely.

## Build

Build-machine prerequisites are Node/npm, Rust MSVC, Visual Studio C++ tools
with a Windows SDK, and x64 Python with `backend/requirements.txt` installed.
They are not end-user prerequisites.

Place x64 static FFmpeg and FFProbe at the exact names under
`src-tauri/binaries`. Respect their applicable distribution licenses and retain
third-party notices/source obligations. Then run:

```powershell
npm ci
npm ci --prefix frontend
npm run version:sync
.\scripts\build-desktop.ps1
```

The script selects Visual Studio via `vswhere`, discovers the installed SDK,
uses the local `.venv\Scripts\python.exe` when available, and builds the sidecar
without installing packages. An extracted Microsoft SDK can be selected with
`-SdkRoot <sdk-directory>` and optionally `-SdkVersion <version>`.
`-TargetDir`, `-TempDir`, and `-PythonExe` are optional build-worker overrides.
`-SkipSidecarBuild` is accepted only when the packaged source/config/version
manifest still matches the current sources.

Default output is:
`build\cargo\x86_64-pc-windows-msvc\release\bundle\msi\`.
Tauri's production build creates signed updater artifacts in addition to MSI.
The supported PowerShell build then uses `scripts/sign-updates.mjs` and its
isolated Rust/minisign helper to sign and independently verify the final MSI's
version in the trusted comment. Installed CLI 2.11.4's generic signatures omit
that version and cannot satisfy the runtime contract. Production builds must
use this PowerShell pipeline; direct `npm run build` is refused by preflight.
Verify the installer Authenticode signature and each `.sig`, and publish only
after the validation below. Use the exact final artifact names reported by
the bundler when generating release metadata.

For this unconfigured repository, a local audit build is explicit:

```powershell
.\scripts\build-desktop.ps1 -AuditBuild
```

It produces an installer labelled **ElectroShorts Audit**, disables signed
updater-artifact generation, and permits blank public configuration. It does
not grant a license or disable the runtime license gate. Do not distribute
this unsigned, unconfigured artifact as a commercial release.

## Bundled runtimes and build validation

The PyInstaller onedir resource contains the Python interpreter, native wheels,
Microsoft C++ runtime DLLs, application modules, and public release config.
The shell's required `vcruntime140.dll` and `vcruntime140_1.dll` are also bundled
beside the desktop executable; copies inside the Python directory alone would
not satisfy the Windows loader before desktop startup.
`scripts/stage-runtime.mjs` copies those two DLLs into
`src-tauri/binaries/runtime/` before release validation. Both the desktop build
script and Tauri's normal `beforeBuildCommand` perform this step. Separate
source paths are required because Tauri's NSIS resource map deduplicates source
files; directly mapping an engine DLL again to the installation root can lose
either the root or engine destination. Release validation requires both resource
maps and checks that the staged x64 DLLs match the engine copies byte for byte.
The build checks x64 PE headers, the exact FFmpeg/FFProbe names, their startup,
the Python and VC runtime DLLs, packaged configuration equality, and the
packaged MediaPipe smoke test. A manifest ties packaged sources/config/version
to current sources so stale engine code cannot silently enter an installer.

MSI is configured for a machine installation and embeds Microsoft's offline
WebView2 installer. The build worker needs network access to obtain the current
offline installer; MSI bundling stages it in a fresh working directory.
Clean end users should not need network access to install
WebView2. [Tauri documents the offline installer option](https://v2.tauri.app/distribute/windows-installer/).

## Transactional updates and existing NSIS installations

Production packaging uses MSI with a pinned CLI 2.11.4 WiX template at
`src-tauri/installer/main.wxs`. Its `MajorUpgrade` removes the previous MSI
after `InstallInitialize`, inside the Windows Installer transaction. An
installation failure is configured to roll back the new app files/registry and
reinstate the old MSI; actual failure recovery still requires the VM tests below.
The installer refuses to proceed if `RollbackDisabled` is set.
Preserve the configured upgrade code across every release, even if the product
name changes: `1c690db3-5a3f-5ee0-8bbd-4a618666dfdb`. Elevated scheduled update
tasks are disabled. The native updater requires an MSI-origin installation and
a signature-verified raw MSI payload, stops the engine
before launching Windows Installer, and requests application launch only after
the installer commits. [WiX documents the rollback schedule](https://docs.firegiant.com/wix3/xsd/wix/majorupgrade/).

This guarantee applies to MSI-managed application resources, with rollback
enabled. The external WebView2 installation and post-commit application startup
are separate. Test cancellation, copy failure, low disk, UAC denial and recovery
before claiming verified rollback. The old application can be reopened manually
after a failed update; automatic restart of the rolled-back version is not
guaranteed by the Tauri installer handoff.

An existing NSIS product cannot participate in an MSI transaction. The pinned
template detects the known ElectroShorts and ElectroShorts Audit NSIS uninstall
entries in both HKCU/HKLM and 32/64-bit registry views, then refuses installation
before changing files. The native update guard also rejects an unmanaged
installation. Do not publish MSI automatic updates to existing NSIS customers.
No automatic NSIS migration is implemented or claimed. Validate a separate
customer migration procedure, including activation/project preservation,
before retiring the old installer. Historical NSIS audit artifacts are retained
for diagnostics and are not current release installers.

Model downloads and external AI/cloud services are separate from executable
runtime dependencies. Cold local transcription may need a model download if
the user's model cache is empty. Test and document that initial experience;
the current bundle does not promise preinstalled Whisper model weights.

## Required clean Windows validation

Run the final signed installer in clean Windows 10 x64 and Windows 11 x64 VMs,
using a normal user with elevation only during the machine installer. Neither
VM should have Node, Python, Rust, Visual Studio, FFmpeg, or a preinstalled
WebView2 runtime. Record OS build, artifact SHA-256, signature result, test
license type, and pass/fail evidence for each case.

| Case | Expected result | Current status |
|---|---|---|
| Fresh install offline | WebView2 installs; shortcuts/name/icon/publisher/version correct | REQUIRES_WINDOWS_TEST |
| Missing/invalid license | Activation page; protected work unavailable | REQUIRES_WINDOWS_TEST |
| Existing valid activation | Continues without re-entry; protected work succeeds | REQUIRES_WINDOWS_TEST |
| Offline startup | Valid signed lease follows its grace policy; expired/absent lease gives an actionable error | REQUIRES_WINDOWS_TEST |
| Slow/failing engine | Actual authenticated health check gates readiness; timeout gives Retry/diagnostics | REQUIRES_WINDOWS_TEST |
| Duplicate launch/port conflict | One app-owned engine; conflicting listener is not treated as trusted engine | REQUIRES_WINDOWS_TEST |
| App close/crash | Owned engine and child media processes terminate | REQUIRES_WINDOWS_TEST |
| No update/network unavailable | Current app remains usable; update result is clear | REQUIRES_WINDOWS_TEST |
| Trusted signed update | Newer version downloads, verifies, installs, restarts | REQUIRES_PRODUCTION_CONFIG |
| Interrupted/corrupt/invalid signature update | Current installation remains usable; failure recorded | REQUIRES_PRODUCTION_CONFIG |
| Low disk space/UAC declined/install failure | Failure is reported without damaging current install | REQUIRES_WINDOWS_TEST |
| MSI forced failure after previous-version removal | Previous MSI files/registry are restored; existing app reopens | REQUIRES_WINDOWS_TEST |
| Windows Installer rollback disabled | Installation refused before modifying files | REQUIRES_WINDOWS_TEST |
| Existing NSIS installation in either scope/view | MSI refused; no implicit uninstall or overwrite | REQUIRES_WINDOWS_TEST |
| Upgrade/reinstall/uninstall | Shortcuts correct; update/reinstall preserves appropriate user data/license state | REQUIRES_WINDOWS_TEST |

Critical version test: activate v1.0.0, install the signed v1.0.1 update, and
confirm the License Verification page appears once. The existing activation
must validate without repurchase/key entry. After success, restart v1.0.1 again
and confirm verification is not repeated. Test offline failure, retry, expired
license, device-limit failure, and deactivation separately; a failed validation
must not mark the new version verified.

Keep user data and activation vaults outside the installation directory.
The DPAPI state is bound to the Windows user/machine: copying a vault to another
user or machine is not a legitimate activation migration. Inspect the generated
WiX source/MSI tables and perform actual upgrade/uninstall tests before making claims
about preservation. Audit builds should run in a dedicated Windows user or VM
to avoid sharing live customer data with release testing.

## Release blockers

- REQUIRES_PRODUCTION_CONFIG: deployed signed-license API, public trust keys,
  HTTPS release metadata/artifact endpoints, Windows certificate, updater
  signing credentials, release metadata with signed versions.
- REQUIRES_WINDOWS_TEST: clean Windows 10/11 installation, offline WebView2,
  real UI CSP behavior, GPU/CPU media paths, upgrade/reinstall/uninstall,
  actual signed updater install/restart and failure injection.
- IMPLEMENTED_NOT_VERIFIED: MSI transactional recovery is configured and
  protected by build guards; real interrupted/failed upgrade recovery requires
  Windows VM failure injection. Existing NSIS installations are refused, and a
  supported migration procedure remains a separate release requirement.
- REQUIRES_PRODUCTION_CONFIG: third-party binary licensing/notices and model
  redistribution policy; the bundled FFmpeg builds are large and their license
  must be verified for the commercial distribution.
- IMPLEMENTED_NOT_VERIFIED: release guards are a build safety control; they do
  not replace a full vulnerability audit of every native/Python dependency or
  an independent penetration test of the deployed license/release servers.

# Windows desktop build

Built and verified on **18 October 2026 (Asia/Calcutta)**. Version **1.0.0**, Windows x64.

Installer: [ElectroShorts Audit_1.0.0_x64_en-US.msi](build/cargo/x86_64-pc-windows-msvc/release/bundle/msi/ElectroShorts%20Audit_1.0.0_x64_en-US.msi).

- Size: **738,207,879 bytes** (about **704 MiB**).
- SHA-256: `FFD1724A2B81CC6EAB262B34129F92BEF4C34B840CE87FB7E7FC3888C20D7F61`.
- Authenticode: **NotSigned**. This is the explicitly selected audit build.
- The engine and frontend were rebuilt from the current source, including the portrait crop fix.

## Verification

| Check | Result |
|---|---|
| Version and sidecar source/configuration freshness | Passed |
| Production frontend compilation | Passed |
| Development serial and Supabase secret prefix excluded from frontend entry | Passed |
| Packaged engine startup, authentication, license enforcement, port conflict, media encode/probe, log checks | 9 passed |
| MSI identity, x64 scope, engine inventory, runtime placement and upgrade/rollback table checks | 8 passed |
| MSI archive integrity | Passed |
| All MSI payload files compared to current build | 5,002 verified; 4,997 engine files; zero unexpected mismatches |
| Private environment files, license-server sources and customer data absent from installer inventory | Passed |
| Embedded offline WebView2 runtime | Valid Microsoft signature; matches verified download |

The desktop executable differs from its loose build form only by Tauri's expected three-byte MSI installation-origin marker. The file comparison verifies all other bytes.

The bundled Microsoft runtime is **214,156,024 bytes**, SHA-256 `0625FB5C1E75BE58A164E14F95AA58A3E5BADB859B3D17C952385F3E4A9FF3E8`. It was inspected without executing it.

## Build recovery and evidence

The full audit build rebuilt the engine, frontend and Rust desktop executable. Tauri's WebView2 download stalled. The official Microsoft runtime was downloaded separately, its signature checked, and the installer step resumed using that same verified payload. Application sources and production configuration were unchanged during recovery.

Evidence uses the UTC start-date directory `build/desktop-build-20261017/`:

- `build-result.json`: final artifact metadata and verification result.
- `bundle-resume.log` and `bundle-resume-status.json`: successful MSI packaging.
- `runtime-smoke.log` and `build/runtime-release-f7_xmayz/results.json`: nine runtime checks.
- `installer-msi-table-verification.json`: eight installer contract checks.
- `payload-hashes.json`: per-file hashes and desktop-marker equivalence.
- `frontend-package-check.json`: actual packaged frontend checks.
- `release-check.log`: current source/configuration freshness.
- `build/desktop-audit-build-20261017.log`: initial complete compilation and stalled download.

## Remaining limits

This installer retains the desktop license gate. The four production license/update configuration fields and signing remain deferred; **`ELECTRO123456789` is a source-development key and does not activate this desktop installer**. See [RELEASE-CONFIG-CHECKLIST.md](RELEASE-CONFIG-CHECKLIST.md).

The MSI was inspected, not installed. Clean Windows 10/11 installation, actual upgrade recovery, signed updates and a fully licensed desktop media workflow remain unverified. Earlier desktop lifecycle tests are historical and were not rerun on this rebuilt executable. Whisper model weights are not bundled.

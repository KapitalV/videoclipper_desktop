# ElectroShorts bundled engine & media binaries

This directory holds the native binaries that Tauri packages into the
installer. All three are REQUIRED before `scripts/build-desktop.ps1`:

| File (replace `<triple>` with `x86_64-pc-windows-msvc`) | Source |
|---|---|
| `electro-engine-<triple>/` | Produced by `npm run build:sidecar` (PyInstaller onedir bundle) |
| `ffmpeg-<triple>.exe` | Static build from https://www.gyan.dev/ffmpeg/builds/ (ffmpeg-release-essentials) or https://github.com/BtbN/FFmpeg-Builds/releases |
| `ffprobe-<triple>.exe` | Same download as ffmpeg — rename `ffprobe.exe` |

Tauri's `externalBin` config appends the Rust target triple automatically, so
the exact suffix matters. Only `x86_64-pc-windows-msvc` is supported. Missing or
non-x64 binaries fail the release build, rather than falling back to an end
user's development tools. Python and VC runtime DLLs are validated inside the
engine's `_internal` directory. A source/config/version manifest must match
before packaging. See [the release procedure](../../RELEASE.md).

The build stages byte-identical copies of `vcruntime140.dll` and
`vcruntime140_1.dll` from the engine's `_internal` directory into `runtime/`.
These distinct source files map to the installation root for the desktop
Windows loader. The engine retains its own DLL copies. Do not map the original
engine DLL source twice: NSIS resource deduplication can omit one destination.
Generated `runtime/` files are ignored and refreshed before release validation.

ffmpeg/ffprobe are external single-file sidecars declared in `tauri.conf.json`
(`bundle.externalBin`); the Python engine is an `--onedir` bundle shipped via
`bundle.resources` and located at runtime by `src-tauri/src/engine.rs`.

Current release installers are MSI, using the pinned transactional WiX template
and stable upgrade code. They keep the same x64 resource layout and include the
offline WebView2 installer. Existing NSIS installations are refused because
their resources cannot be recovered by the MSI transaction. Historical NSIS
audit artifacts do not establish safe NSIS-to-MSI migration. See `RELEASE.md`
for version limits, rollback scope, and required Windows failure testing.

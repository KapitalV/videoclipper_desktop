# ElectroShorts ⚡

**Windows x64 desktop application** that turns long videos into
viral 9:16 shorts — AI karaoke subtitles, face-tracked re-framing, AI UGC
avatar ads, multilingual dubbing and one-click SEO publishing. Zero Docker and
zero WSL: a native Tauri v2 shell (Rust + React) supervises a compiled Python
3.12 inference sidecar. Production activation uses the separately deployed
private license API. Commercial release configuration and clean Windows
installer/update validation are required; see [RELEASE.md](RELEASE.md).

---

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│  ElectroShorts.exe (Tauri v2 / Rust, < 25 MB runtime)        │
│  ├── Custom frameless window · React 18 + Vite + Tailwind    │
│  ├── Sidecar supervisor (free-port scan, authenticated       │
│  │   health checks, Windows Job Object process ownership)   │
│  └── Bundled binaries: ffmpeg.exe / ffprobe.exe (externalBin)│
└──────────────┬───────────────────────────────────────────────┘
               │ spawn --host 127.0.0.1 --port 18080+
┌──────────────▼───────────────────────────────────────────────┐
│  electro-engine (PyInstaller --onedir, FastAPI @ loopback)   │
│  ├── faster-whisper (base/small CPU · large-v3-turbo CUDA)   │
│  ├── Gemini 3.6 Flash hooks/script/translation (Ollama fallback)│
│  ├── MediaPipe + YOLOv8 face tracking · EMA pan (α=0.08)     │
│  ├── ASS karaoke engine → libass burn-in (NVENC/QSV/x264)    │
│  ├── Fal.ai Flux · ElevenLabs · Sync Labs pipelines          │
│  ├── SQLite (SQLModel) local job queue / renders / projects  │
│  └── DPAPI/AES-256 vault · ElectroShorts License API device-limit licensing │
└──────────────────────────────────────────────────────────────┘
```

| Layer | Tech |
|---|---|
| Shell | Tauri v2 (Rust), NSIS installer, custom title bar |
| Frontend | React 18, TypeScript, Vite, Tailwind CSS, Zustand, TanStack Virtual, Lucide |
| Backend | Python 3.12, FastAPI, SSE progress, SQLModel/SQLite |
| Media | Bundled ffmpeg/ffprobe, yt-dlp ingestion, NVENC → QSV → x264 fallback |
| AI | Gemini 3.6 Flash (Fast Cloud only), faster-whisper, MediaPipe/YOLOv8, Fal.ai Flux 2, ElevenLabs, Sync Labs |
| Licensing | Hardware fingerprint (MachineGuid + CPU + board) · private Supabase license API · DPAPI vault |

---

## Directory layout

```
electroshorts/
├── package.json                 # Tauri CLI + orchestration scripts
├── tauri.conf.json              # NSIS bundle, externalBin, resources, frameless window
├── src-tauri/
│   ├── Cargo.toml
│   ├── build.rs
│   ├── capabilities/default.json
│   ├── binaries/                # electro-engine-<triple>/, ffmpeg-<triple>.exe, ffprobe-<triple>.exe
│   ├── icons/icon.ico
│   └── src/{lib.rs, main.rs}    # sidecar supervisor & process-tree kill
├── frontend/
│   ├── index.html · vite.config.ts · tailwind.config.js · tsconfig.json
│   └── src/
│       ├── App.tsx · main.tsx · types.ts · index.css
│       ├── lib/api.ts           # engine client + SSE subscription
│       ├── stores/              # useAppStore.ts, useLicenseStore.ts
│       └── components/
│           ├── layout/          # Sidebar.tsx, TitleBar.tsx
│           ├── licensing/       # LicenseGate.tsx
│           ├── clipper/         # VideoPicker.tsx, ProcessingTimeline.tsx, ClipCard.tsx
│           ├── ugc_studio/      # AvatarGenerator.tsx, ScriptEditor.tsx
│           ├── dubbing/         # VoiceDubbingPanel.tsx
│           ├── gallery/         # CloudPublisher.tsx
│           └── settings/        # SettingsModal.tsx
├── backend/
│   ├── app.py                   # FastAPI entry, CORS, SSE router, pipelines
│   ├── config.py · database.py · build_sidecar.py · requirements.txt
│   ├── services/                # licensing, transcription, highlight, face_tracker,
│   │                            # subtitle, video_renderer, ugc_avatar, dubbing, cloud_storage
│   └── utils/                   # ffmpeg_locator.py, security.py
├── license_server/
│   ├── app.py                   # private key generation/activation API
│   ├── supabase_client.py       # service-role PostgREST client
│   ├── key_utils.py             # canonical key format + hashing
│   └── .env.example · README.md
├── supabase/migrations/001_license_schema.sql
├── supabase/migrations/002_shared_licenses.sql
├── supabase/migrations/003_device_limits.sql
├── supabase/migrations/004_revoke_public_shared_key.sql
└── scripts/generate_icon.mjs
```

---

## Build from source (Windows 10/11 x64)

### Prerequisites

1. **Node.js ≥ 18** — https://nodejs.org
2. **Rust (MSVC)** — https://rustup.rs (`rustc -vV` → `x86_64-pc-windows-msvc`)
3. **Python 3.12** — https://python.org (check *Add to PATH*)
4. **Visual Studio Build Tools** (MSVC + Windows SDK)
5. Static **ffmpeg/ffprobe** — from https://www.gyan.dev/ffmpeg/builds/ or
   https://github.com/BtbN/FFmpeg-Builds/releases
6. A deployed private license API with the Supabase migrations applied (only
   needed for activation; offline rendering still works during the cache grace period).

### Steps

```bat
:: 1. Install frontend + Tauri CLI dependencies
npm install
npm install --prefix frontend

:: 2. Install the Python engine dependencies
pip install -r backend\requirements.txt

:: 3. Drop the x64 media binaries in place (exact triple suffix matters)
copy ffmpeg.exe  src-tauri\binaries\ffmpeg-x86_64-pc-windows-msvc.exe
copy ffprobe.exe src-tauri\binaries\ffprobe-x86_64-pc-windows-msvc.exe

:: 4. Set root package.json version and synchronize all generated versions
npm run version:sync

:: 5a. Development run (requires a built sidecar, Vite HMR)
npm run tauri dev

:: 5b. Configure public trust and signing per RELEASE.md, then build
powershell -NoProfile -File scripts\build-desktop.ps1

:: Local unsigned/unconfigured validation artifact only
powershell -NoProfile -File scripts\build-desktop.ps1 -AuditBuild
```

The installer is configured to embed the offline WebView2 installer, Rust shell,
Python engine/runtime, VC runtime DLLs, FFmpeg and FFProbe. Build validation
rejects missing/stale runtime resources. Clean Windows installation still
requires verification; end users should need **no developer dependencies**.
Use [RELEASE-CONFIG-CHECKLIST.md](RELEASE-CONFIG-CHECKLIST.md) to fill the
deferred production endpoints, public keys, signing and deployment manually.

### Current browser development test

Run `npm run dev:network` from the project root. The durable launcher is
`scripts/dev-network.mjs`; `npm run dev:network -- --check` checks prerequisites
and port availability without starting services. It starts Vite
on port 5174 and an authenticated loopback source engine with isolated data under
`build/dev-network/engine-data`. It explicitly enables the hardcoded development
serial `ELECTRO123456789` through `scripts/dev_engine.py`; the activation form
prefills the key. Activation is kept in process memory and resets on engine
restart, without creating a license vault or cloud license. Production builds
exclude the test serial and still require the configured private license API.

Latest database, activation and real-media test results:
[DEVELOPMENT-TEST-REPORT.md](DEVELOPMENT-TEST-REPORT.md). After 24-hour expiry,
development mode shows the prefilled serial again so it can be reactivated.
The launcher prints current LAN IPv4 URLs after both the direct engine and the
browser API proxy pass authenticated readiness checks. It refuses occupied
ports without stopping their owners. Stop it with Ctrl+C or
`npm run dev:network -- --stop`; cleanup includes the engine's Python child
processes. The stop command requests shutdown from the matching launcher and
never kills a PID from a state file. Credential-free process status and service logs
are written under `build/dev-network`. Supabase, license server secrets and
release signing keys are removed from both child environments.

### Optional heavy extras

- **YOLOv8 fusion** in face tracking: `pip install ultralytics`
- **Neural diarization** in dubbing: `pip install pyannote.audio` and set a
  HuggingFace token in Settings (falls back to pause-based turn detection)

---

## Configuration

All secrets are stored **encrypted at rest** (DPAPI on Windows, machine-bound
AES-256-GCM otherwise) in `%APPDATA%\ElectroShorts\.settings_vault` and are
editable in the in-app **Settings** modal. Environment variables
(`GEMINI_API_KEY`, `ELEVENLABS_API_KEY`, `FAL_KEY`, `SYNCLABS_API_KEY`,
`R2_ACCESS_KEY_ID`, …) are honored as bootstrapping fallbacks.

| Setting | Purpose |
|---|---|
| Gemini API key | Hook detection, UGC scripts, syllabic translation |
| ElevenLabs API key | TTS, voice cloning, dubbing voices |
| Fal.ai key | Flux 2 portrait generation, lip-sync fallback, asset hosting |
| Sync Labs key | Primary avatar lip-sync provider |
| R2 endpoint/bucket/keys + public base URL | SEO gallery publishing (zero-egress) |
| Whisper model / encoder / subtitle style | Local engine tuning |

### Licensing (device limits)

- Fingerprint = SHA-256(MachineGuid ‖ CPU ProcessorId ‧ motherboard serial)
- License keys are generated by the private `license_server` and stored in
  Supabase. The server stores the customer name, email, status, expiry, and
  activation audit details in `public.licenses` and
  `public.license_activation_events`.
- The desktop calls `POST /v1/licenses/activate`, `/validate`, and
  `/deactivate` with the SHA-256 device fingerprint and a local instance ID.
  Supabase permits two active devices for every normal key. A third device
  receives `DEVICE_LIMIT_REACHED`; deactivating a device frees a slot.
  All devices have separate sessions in `public.license_devices`. Apply migrations
  001, 002, `003_device_limits.sql`, and `004_revoke_public_shared_key.sql` in order.
  Migration 004 revokes the compromised public shared key and releases only its
  devices; legitimate random customer licenses and their activations remain intact.
  Shared-key API/CLI/manual provisioning is disabled. Issue unique random keys
  through the admin-authenticated `/v1/licenses/generate` endpoint.
- The activation is cached in `%APPDATA%\ElectroShorts\.license_vault`
  with Windows DPAPI encryption. Offline use requires an unexpired signed,
  device-bound license receipt (at most 7 days); editable local flags cannot
  create a valid license. A new application version verifies the existing
  activation once and stores the verified version after success.
- The FastAPI dependency gate blocks **all** rendering/UGC/dubbing/publish
  endpoints without a valid license; the UI is fully gated behind
  `LicenseGate`.

---

## Operational notes

- The engine binds **127.0.0.1 only**; the Rust supervisor scans from port
  **18080** upward and passes `--port`. Readiness requires an authenticated
  health response with the engine identity, application version and per-launch
  session token. A Windows Job Object owns the engine/media process tree and
  terminates it when the desktop closes or crashes; hidden `taskkill` is a fallback.
- Progress flows over **SSE** (`/api/jobs/{id}/events`) with resumable event IDs and per-stage
  statuses: ingest → transcribe → highlights → tracking → render.
- Rendered clips stream through an HTTP-range endpoint so `<video>` seeking
  works inside the webview.
- Local data lives in `%APPDATA%\ElectroShorts\`:
  `electroshorts.db` (projects/clips/jobs), `projects\`, settings and license
  vaults. Transient work, thumbnails and engine logs use
  `%LOCALAPPDATA%\ElectroShorts\`; new model caches use that location, while an
  existing roaming cache is retained across upgrades for offline access.

Offline mode keeps transcription and highlight analysis local. It skips Gemini and any non-loopback Ollama endpoint even when cloud credentials are saved. If individual clips fail, the remaining clips continue; the project is marked partially complete and each failed clip retains its error for retry.

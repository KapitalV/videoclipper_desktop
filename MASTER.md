# ElectroShorts Master Handoff

Last updated: 2026-09-30

This is the primary technical handoff for developers and coding agents. Read it before changing the application, and update it whenever architecture, APIs, build steps, paths, or external-service assumptions change.

## 1. Current status

ElectroShorts is a Windows x64 desktop application that turns long-form videos into 9:16, 1:1, or 16:9 short clips. It also contains dubbing, publishing, history, and licensing workflows. UGC Studio is currently exposed as a disabled **Coming Soon** navigation item.

The core Clipper path has passed an end-to-end test with this public YouTube video:

- Source: `https://youtu.be/eDjiMyXvOng`
- Verified output: `D:\electroshorts\output\youtube-eDjiMyXvOng-short-01.mp4`
- Output properties: H.264/AAC, 1080x1920, 30 FPS, 21.93 seconds, approximately 9.9 MB

The fast-cloud ingest/render path is implemented behind `processing_mode=fast_cloud`: audio-only transcription ingest, Groq routing, Gemini/Ollama/heuristic transcript highlight selection, padded targeted 720p downloads, in-memory MediaPipe face tracking, Intel QSV-first rendering, and progressive ready-clip SSE updates. Phase 1.2 direct-video highlight analysis remains paused/quarantined; the active transcript-based highlight service uses Gemini 3.6 Flash when configured.

Latest real recovery verification: a 187-second public URL project that previously stopped at `KeyError: 'solo'` was recovered from its stored transcript and six highlight ranges. All 6/6 clips now report `ready`; each MP4 and thumbnail exists, and ffprobe confirms all six videos are decodable 1080x1920 outputs.

## 2. Important repository paths

The active project and all large development data are now on the D drive. The former C-drive project was moved intact to a dated D-drive backup on 2026-09-09 to recover C-drive space.

| Purpose | Path |
| --- | --- |
| Canonical active project | `D:\electroshorts` |
| Preserved former C-drive tree | `D:\electroshorts-c-migrated-20260909` |
| Runtime data (`ELECTRO_HOME`) | `D:\ElectroShortsData` |
| Active Python 3.12 packaging environment | `D:\electroshorts\.venv` |
| Shared Cargo target directory | `D:\CodexTargets\electroshorts` |
| Build temporary directory | `D:\CodexTemp\electroshorts` |
| Portable Windows SDK packages | `D:\BuildTools\WindowsSDK` |

Make all new changes in `D:\electroshorts`. The migrated tree is a recovery backup containing preserved unfinished work; do not run it or merge it wholesale. In particular, its unfinished direct-video highlight/Phase 1.2 changes are quarantined.

When sharing the application with another coding agent, share `D:\electroshorts` and direct the agent to this `MASTER.md` first. Do not share `D:\ElectroShortsData` by default because it contains runtime settings, encrypted credentials/license state, the SQLite database, logs, downloaded source sections, and generated media.

## 3. Product areas

### Activation and licensing

- A classic Windows-style activation window is shown when the app opens.
- The activation screen has Buy Now, Clear, and Next buttons.
- Next opens the main application after successful server activation.
- Device fingerprint and license instance are visible in the application's top-right status area.
- Production licensing uses the private ElectroShorts License API backed by Supabase for activation, validation, deactivation, and a seven-day offline grace period.
- The private API lives in `license_server/`; apply the Supabase migrations before deploying it. It generates keys behind an admin token and keeps the Supabase service-role key server-side.
- Apply migrations 001, 002, then `003_device_limits.sql`. The requested universal key `ELECTRO123456789` has unlimited device activations; all normal keys allow two active hardware fingerprints. Third-device activation returns `DEVICE_LIMIT_REACHED`. Deactivation frees a slot, and reinstalling on an active fingerprint keeps its existing slot. Per-device instances live in `license_devices`; `shared_license_devices` remains a compatibility view. Existing activations are migrated. Provision the universal key with `python -m license_server.manage seed --name ... --email ...`, or the manual `supabase/003_create_shared_key.sql` template.
- Setup audit: local Supabase credentials and `ELECTRO_LICENSE_API_URL` are absent; live migration/key provisioning is unverified and pending. The original migration's reserved `row` parameter was fixed. The migrations pass a local PGlite SQL regression for activation, validation, deactivation, revocation, expiry, permissions, and reapplication. Use `python -m license_server.manage check` or `supabase/check_license_setup.sql` to verify the actual deployment.

### Clipper

- Accepts a local video or a supported public URL.
- Uses a dark/green upload interface with file/URL tabs, a required rights confirmation, and no advanced-options panel.
- Supports functional 9:16 (1080x1920), 1:1 (1080x1080), and 16:9 (1920x1080) output through tracking, subtitles, rendering, thumbnails, and rerendering.
- Shows a real SSE-driven Live Analysis screen with a looping source preview and vertically moving scan line while processing.
- Downloads or probes media with yt-dlp and FFmpeg.
- Transcribes speech.
- Selects potentially engaging highlights.
- Tracks/reframes faces for 9:16 output.
- Generates karaoke-style ASS subtitles.
- Renders multiple short clips and thumbnails.
- Streams job progress to the UI with Server-Sent Events.

### Face detection and reframing

- Primary implementation: `backend/services/face_tracker.py`; pipeline integration: `backend/app.py`; crop rendering: `backend/services/video_renderer.py`.
- FFmpeg seeks to each selected clip range, scales it to 320x180, samples at 2 FPS, and streams raw RGB24 frames through memory. The normal path does not create per-frame JPEG files.
- MediaPipe Face Detection 0.10.21 detects faces. Detections are ranked by bounding-box area, so the largest face becomes the primary tracked subject and the next face becomes the optional secondary subject.
- A persistent two-face result produces a `split` crop plan with `split.a` and `split.b` time series. Otherwise, the plan is `solo` with `solo.series` following the primary face.
- Crop centers are stabilized with exponential moving-average smoothing using `alpha=0.08`, then retargeted to the selected 9:16, 1:1, or 16:9 canvas.
- If hook metadata requests solo while MediaPipe produced split tracking, `_select_crop_plan_layout` converts the primary `split.a` series into a valid `solo.series` before crop geometry is retargeted. Never change only `plan["layout"]`; the matching series must exist.
- The renderer validates the selected plan schema and raises a controlled per-clip `RenderError` when required series are missing. This keeps one malformed clip from escaping as a raw `KeyError` and terminating the whole queue.
- If tracking itself fails, the pipeline reports the exact reason and uses a static centered crop. `/api/health` exposes `face_tracking.available`, provider, version, and error details.
- The PyInstaller sidecar must include Matplotlib even though ElectroShorts does not plot charts: MediaPipe eagerly imports `matplotlib.pyplot` through `drawing_utils`. `backend/build_sidecar.py` runs `--self-test-face-tracking` after packaging and fails the build if packaged MediaPipe cannot initialize.

### History

- The fifth sidebar item lists all Clipper projects.
- Shows source duration, actual conversion time, output format, status, completed clip counts, and relative processing speed.
- Opens a completed project or its first ready clip without deleting or moving media.
- Project timing and output-format fields are added through an additive SQLite migration, so existing history is preserved.

### UGC generation

- Generates an advertising/script concept with Gemini.
- Generates a portrait with a Fal image endpoint.
- Generates or clones speech with ElevenLabs.
- Uses Sync Labs for primary lip sync.
- Uses Fal SadTalker as the fallback lip-sync path.

### Dubbing

- Translates speech with Gemini.
- Synthesizes the translated voice with ElevenLabs.
- Mixes and aligns the new audio locally.

### Publishing

- Uploads rendered media to an S3-compatible store, normally Cloudflare R2.
- Generates a share page containing HTML and JSON-LD metadata.

## 4. Technology stack

| Layer | Technology |
| --- | --- |
| Desktop shell | Tauri v2, Rust |
| Frontend | React 18, TypeScript, Vite, Tailwind CSS |
| UI state/data | Zustand, Tauri API/dialog, TanStack Virtual, Lucide icons |
| Backend API | Python, FastAPI, Uvicorn, Pydantic, SQLModel |
| Local database | SQLite |
| Backend packaging | PyInstaller onedir sidecar |
| Media ingest/render | Bundled FFmpeg and ffprobe, yt-dlp |
| Local transcription | faster-whisper |
| Cloud transcription | Official Groq SDK with Whisper large-v3 |
| Highlight analysis | Gemini 3.6 Flash; Ollama/local heuristics as fallbacks |
| Face tracking | MediaPipe 0.10.21; optional Ultralytics YOLO |
| Subtitles | ASS generated locally and burned with FFmpeg |
| Image generation | Fal API |
| Voice/TTS | ElevenLabs |
| Lip sync | Sync Labs; Fal SadTalker fallback |
| Object storage | Cloudflare R2 or another S3-compatible service via boto3 |
| Licensing | Private Supabase-backed ElectroShorts License API plus local encrypted cached state |
| Secrets at rest | Windows DPAPI, with AES-GCM fallback |

The latest tested development environment uses Python 3.12.10. Backend dependency constraints include MediaPipe `>=0.10.14,<0.10.22` and NumPy `<2.0` to avoid known binary compatibility problems.

## 5. Runtime architecture

```text
Tauri desktop process
  -> starts and supervises the packaged Python engine
  -> selects a free loopback port from 18080 through 18143
  -> exposes engine status/restart commands to React

React/Vite frontend
  -> calls the FastAPI engine over 127.0.0.1
  -> consumes Server-Sent Events for job progress
  -> displays generated clips, licensing, settings, and errors

FastAPI engine
  -> stores metadata in SQLite
  -> launches yt-dlp and bundled FFmpeg/ffprobe
  -> runs transcription, analysis, reframing, subtitles, and encoding
  -> calls optional cloud services when their API keys are configured
```

The Vite/Tauri development URL is `http://localhost:5174`. The backend does not use one fixed port; the Rust shell scans starting at port `18080`.

## 6. Main backend endpoints

### Engine and licensing

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/api/health` | Engine, FFmpeg, configuration, and service health |
| GET | `/api/license/status` | Current activation status |
| POST | `/api/license/activate` | Activate a license |
| POST | `/api/license/revalidate` | Revalidate cached activation |
| POST | `/api/license/deactivate` | Release/deactivate an instance |

The private license API exposes `GET /health`, `POST /v1/licenses/generate` (admin token), and device-bound `POST /v1/licenses/activate`, `/validate`, and `/deactivate`. Its Supabase schema stores the key, customer identity, status/expiry, bound fingerprint, activation instance, timestamps, and audit events. The desktop only receives redacted license metadata and sends `ELECTRO_LICENSE_API_URL` to select the service.

### Settings and projects

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/api/settings` | Return non-secret settings and `has_*` flags |
| POST | `/api/settings` | Save settings and encrypted API keys |
| POST | `/api/projects` | Create a processing job/project |
| GET | `/api/projects` | List projects |
| GET | `/api/projects/{id}` | Read one project |
| DELETE | `/api/projects/{id}` | Delete one project |
| POST | `/api/clips/{clip_id}/rerender` | Rerender an existing clip |

### Generation and delivery

| Method | Endpoint | Purpose |
| --- | --- | --- |
| POST | `/api/ugc/script` | Generate a UGC script |
| POST | `/api/ugc/avatar` | Generate an avatar-led UGC result |
| POST | `/api/dubbing` | Start a dubbing job |
| POST | `/api/publish` | Publish a clip/share page |
| GET | `/api/publish` | List publishing records |
| GET | `/api/publish/{id}/html` | Return generated share HTML |
| GET | `/api/clips/{id}/stream` | Stream a rendered clip |
| GET | `/api/clips/{id}/thumb` | Return a clip thumbnail |
| GET | `/api/jobs/{id}/events` | Stream job events over SSE |

Rendering routes are license-gated. Raw API keys must never be returned to the frontend or written to logs; settings and health responses expose only Boolean `has_*` values.

## 7. Data, secrets, and machine identity

On this development machine, runtime data is stored beneath `D:\ElectroShortsData`. The user-level `ELECTRO_HOME` environment variable points there. A normal installation without that override falls back to `%APPDATA%\ElectroShorts`.

Runtime data includes:

- SQLite database
- Projects and generated assets
- Temporary work data and cache
- Logs
- Encrypted settings and license vaults

YouTube authentication can optionally read cookies directly from a selected local browser profile through yt-dlp. Cookie values are not exported, returned by the API, or written to application logs. Treat browser profile access as sensitive and enable it only with the user's permission.

The Windows device fingerprint is derived from MachineGuid, CPU information, and motherboard information, then SHA-256 hashed. License instance identifiers are cached locally and may also be stored by the licensing provider/server.

Do not expose raw MachineGuid, raw hardware serials, license keys, activation tokens, Supabase service-role keys, or third-party API keys in UI responses or logs.

## 8. External services and fallback behavior

| Service | Required for | Current fallback |
| --- | --- | --- |
| Groq | Implemented fast-cloud transcription path | Local faster-whisper |
| Gemini | Strong highlight selection, translation, UGC scripts, planned direct YouTube analysis | Ollama and local highlight heuristics where applicable |
| ElevenLabs | UGC/dubbing voice generation and cloning | No equivalent quality local fallback currently |
| Fal | Portrait generation and fallback lip sync | Feature is unavailable without a suitable endpoint/key |
| Sync Labs | Primary UGC lip sync | Fal SadTalker |
| Cloudflare R2/S3 | Hosted publishing | Local generated files remain available |
| ElectroShorts License API + Supabase | Production paid licensing and device activation | Requires `ELECTRO_LICENSE_API_URL` in the desktop and service-role credentials on the license API host |

No cloud API should be mandatory for the existing offline Clipper mode. Cloud services should be opt-in, clearly reported in the UI, and guarded by timeouts and one retry before a local fallback.

## 9. Cost estimates

These are planning estimates in USD based on publicly listed prices as of 2026-09-09. Providers can change prices, free tiers, and model names. Verify the linked pricing page before launch or before setting customer pricing.

### Per-job variable cost

| Workflow | Assumptions | Estimated provider cost |
| --- | --- | ---: |
| Current offline Clipper | Local Whisper, local tracking, local FFmpeg | `$0.00` plus the user's electricity/compute |
| Current fast Clipper, 10-minute source | Groq Whisper large-v3 plus Gemini 3.6 Flash transcript highlight analysis | Groq baseline is approximately `$0.0185`; add the current Gemini 3.6 text-token charge and verify it before pricing the product |
| Deepgram transcription alternative, 10 minutes | Nova-3 multilingual pre-recorded audio | About `$0.052` |
| Dubbing, 1 minute of speech | ElevenLabs multilingual TTS only | About `$0.10` |
| UGC, 30-second avatar | Sync lipsync-2, ElevenLabs voice, one Fal portrait | Roughly `$1.30-$1.65` |
| UGC, 60-second avatar | Sync lipsync-2, ElevenLabs voice, one Fal portrait | Roughly `$2.55-$3.15` |
| R2 storage, one 10 MB clip for one month | Outside the free tier | About `$0.00015` plus request costs |

Cost calculation notes:

- Groq Whisper large-v3 is listed at `$0.111` per audio hour, so ten minutes is approximately `$0.0185` ([Groq speech-to-text documentation](https://console.groq.com/docs/speech-to-text)).
- ElectroShorts now calls Gemini 3.6 Flash for transcript highlight analysis. Earlier-model estimates are not a valid basis for the active model; obtain the current Gemini 3.6 input/output token price from the official pricing page before launch. Direct public-YouTube Gemini analysis remains paused ([Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing)).
- Deepgram lists Nova-3 pre-recorded multilingual audio at `$0.0052` per minute ([Deepgram pricing](https://deepgram.com/pricing)).
- ElevenLabs lists Flash/Turbo speech generation around `$0.05` per minute and Multilingual v2/v3 around `$0.10` per minute, depending on plan and model ([ElevenLabs API pricing](https://elevenlabs.io/pricing/api)).
- Sync lists lipsync-2 around `$0.04-$0.05` per generated second; a 30-second result is therefore approximately `$1.20-$1.50` before voice and image generation ([Sync model pricing](https://sync.so/docs/models/lipsync), [Sync plans](https://sync.so/pricing)).
- Fal prices vary by endpoint and can change. The application uses `fal-ai/flux-pro/v2`, so query that endpoint's current price rather than relying on a similarly named model. The UGC estimates reserve `$0.03-$0.10` for one generated portrait ([Fal pricing documentation](https://fal.ai/docs/documentation/model-apis/pricing)).
- Cloudflare R2 Standard storage is `$0.015` per GB-month, with a monthly free tier that currently includes 10 GB, one million Class A requests, and ten million Class B requests; egress is free ([R2 pricing](https://developers.cloudflare.com/r2/pricing/)).

### Example monthly usage

| Usage | Approximate variable cost |
| --- | ---: |
| 100 fast Clipper jobs, each with a 10-minute source | Groq baseline about `$1.85`, plus current Gemini 3.6 transcript-token charges |
| 1,000 fast Clipper jobs, each with a 10-minute source | Groq about `$18.50`; allow roughly `$40-$100` total if Gemini video is billed normally |
| 100 UGC videos at 30 seconds each | Approximately `$130-$165`, mainly Sync lip sync |
| 100 one-minute dubbing jobs | Approximately `$10` for ElevenLabs multilingual TTS |

For a pure Clipper product, cloud acceleration is inexpensive. Avatar lip sync is the expensive feature and should use credits, limits, or a separate paid tier.

### License-sale fees

The private license API has no per-activation provider fee; hosting and Supabase usage should be budgeted separately before launch.

Example: a `$20` sale has a base platform fee of approximately `$1.50`, leaving `$18.50` before tax handling and any applicable surcharges.

## 10. Performance baseline

Latest measurements on the development PC:

- CPU: Intel Core i3-1305U, 5 cores / 6 threads
- GPU: Intel UHD integrated graphics, approximately 2 GB shared/available graphics memory
- CUDA: unavailable
- A 21.92-second QSV render with subtitles and Lanczos scaling completed in 7.28 seconds, approximately 3.01x real time.
- A 10-second QSV render with subtitles and bilinear scaling completed in 2.96 seconds, approximately 3.38x real time.
- Face tracking for 21.92 seconds at 5 FPS, 640-pixel analysis width, and JPEG temporary frames took 25.36 seconds. This is a major avoidable bottleneck.
- The replacement 2 FPS, 320x180 RGB24 pipe tracked the same 21.93-second sample in 7.45 seconds on a cold call and 2.79 seconds warm, with no JPEG files created (approximately 9.1x faster warm than the old path).
- A real padded 18.13-second section of the reference YouTube video downloaded at 1280x720 in 35.93 seconds and occupied 3.26 MiB. Download time remains network-dependent.
- Intel QSV rendered a 12-second segment from that section to 1080x1920 H.264/AAC in 6.85 seconds.

The main problem is not final video encoding. It is repeated full-video work, CPU transcription, frame extraction to JPEG files, and expensive per-frame analysis.

## 11. Fast-pipeline implementation sequence

Strict phase status as of 2026-09-13:

| Phase | Status | Scope |
| --- | --- | --- |
| 0.3 | Complete | Official Groq client, encrypted/runtime key resolution, Whisper large-v3, word and segment timestamps, 25 MB compression/chunking, 429 backoff, explicit credential errors |
| 1.1 | Complete | `transcription_service.py` fast-cloud routing, schema validation, progress/SSE fallback reporting, local Whisper fallback |
| 1.2 | Direct-video portion paused | Direct-video Gemini analysis remains quarantined; active transcript-based `highlight_service.py` now uses Gemini 3.6 Flash with explicit Ollama and heuristic attribution |
| 2.1 | Complete | Face analysis streams RGB24 at 320x180/2 FPS from FFmpeg directly into MediaPipe, applies EMA `alpha=0.08`, and reliably terminates the pipe |
| 2.2 | Complete | URL fast mode downloads audio first, then each selected range at no more than 720p with three-second margins and one full-720p fallback |
| 2.3 | Complete | Intel QSV is preferred, bilinear scaling and AAC 128 kbps are used, with `libx264` selected when hardware probing fails |
| 3.1 | Complete | SSE emits clips as each becomes ready plus `ready_clips`, `total_clips`, `priority_complete`, and download/tracking/render timing data |
| 3.2 | Complete | React upserts ready clips immediately and displays clip counts, priority readiness, and per-stage timing chips |

Reliability verification on 2026-09-13: 62 backend tests and 6 frontend regression tests pass, and the TypeScript/Vite production build passes. The device-limit update adds three local SQL regression tests, including legacy migration, two-device normal keys, unlimited universal activation, session migration, and manual key seeding. Run `& .\.venv\Scripts\python.exe -m unittest discover -s backend/tests`, `npm run test --prefix frontend`, and `node --test supabase/tests/licenses.test.mjs` to repeat these checks. Packaged verification for the desktop engine is recorded below; device limits are enforced by the separately deployed SQL/API service.

Final packaged verification for this update: `backend/build_sidecar.py --skip-deps` completed successfully, producing `src-tauri/binaries/electro-engine-x86_64-pc-windows-msvc/electro-engine-x86_64-pc-windows-msvc.exe` and passing the packaged MediaPipe self-test (`MediaPipe Face Detection 0.10.21`). The isolated real-media smoke test reached the packaged engine and confirmed health/settings startup, but local faster-whisper failed at model initialization with the pre-existing `mkl_malloc: failed to allocate memory` error. The same error reproduces in the unbundled development environment with the cached `faster-whisper-small` model, so this is a machine/runtime resource blocker rather than a packaged-only regression. No paid cloud request was made.

License migration verification: the packaged engine reports `license.source=none` until a Supabase-backed activation is configured. The private API unit tests cover key generation, customer fields, activation payloads, device mismatch responses, and offline cache behavior.

Earlier media verification: a real targeted YouTube range and Intel QSV render both passed. Browser-cookie options were verified to remain in memory and never create a cookie export file. The prior PyInstaller sidecar health/settings smoke test passed with FFmpeg and MediaPipe face tracking detected and `ELECTRO_HOME=D:\ElectroShortsData`. Tauri dev launched at frontend port 5174 and backend port 18080. Firefox profile `eiu78cu2.default-release-1766578418891` was selected for YouTube cookies; it requires a valid signed-in YouTube session before protected/challenged URLs can be ingested. A real 21.93-second media file was converted to one 952,536-byte Groq upload payload, below the 25 MB cap.

Target for a ten-minute public source video:

- First three useful 1080x1920 shorts ready within five minutes.
- First short ready within two to three minutes when the network and provider APIs are healthy.
- Remaining three shorts may finish in the background within approximately eight minutes.

Implemented processing flow (except the explicitly paused direct-video highlight step):

1. Settings exposes Offline and Fast Cloud modes, the encrypted Groq key field, and a priority-clip count. Offline remains the safe default.
2. Fast Cloud downloads a compact audio source and sends it through Groq Whisper large-v3 with normalized word/segment timestamps; a Groq failure is reported and falls back to local Whisper.
3. Fast Cloud highlight selection tries Gemini 3.6 Flash when configured, then Ollama, then local heuristics. Offline uses only loopback Ollama or local heuristics, even when a Gemini key is saved. The pipeline passes its selected mode through to highlight selection. Malformed JSON, invalid scores, non-finite timestamps, and unusable ranges are rejected before provider fallback. Each clip and the highlights stage event record the actual `detection_provider`. Gemini direct public-YouTube analysis remains Phase 1.2 future work.
4. Proposals are ordered by hook score. yt-dlp downloads only each selected range at up to 720p with three seconds of context on both sides.
5. A failed section request triggers one complete 720p fallback download shared by the remaining clips.
6. FFmpeg streams raw RGB24 frames at 320x180 and 2 FPS into MediaPipe; crop motion uses EMA smoothing with `alpha=0.08`.
7. Clips render sequentially inside the background job, using Intel QSV first, bilinear scaling, quality 25, and AAC 128 kbps. Unsupported QSV selects fast `libx264`.
8. Each completed or failed clip is emitted immediately through SSE. Download, crop-plan, subtitle, render, and thumbnail failures are isolated per clip; remaining clips continue. Mixed results persist project status `partial`, with ready/failed counts and visible clip errors. If every clip fails, the job terminates with an error. Retrying a finished clip refreshes the project's status and clears a previous error on success.
9. SSE events carry a monotonically increasing `event_id` and matching `id:` field. `GET /api/jobs/{id}/events` accepts `after_event_id` and `Last-Event-ID`, replays missed events for active and completed jobs, then follows the same event log. The frontend resumes from its last processed ID, ignores duplicates, keeps terminal streams closed, and prevents another project's events from changing the open project's clip list. Jobs still exist only in engine memory: recovery across an engine restart remains outside this update.

Implemented request fields:

```json
{
  "processing_mode": "fast_cloud",
  "priority_clip_count": 3
}
```

Implemented settings:

```json
{
  "groq_api_key": "encrypted-at-rest",
  "has_groq_key": true,
  "default_processing_mode": "fast_cloud"
}
```

Implemented job-event fields:

```json
{
  "event_id": 42,
  "ready_clips": 1,
  "failed_clips": 0,
  "total_clips": 6,
  "priority_complete": false,
  "stage_timings": {
    "download": 16.7,
    "tracking": 4.3,
    "render": 7.2
  }
}
```

Fallback rules:

- Groq retains its existing retry policy; failed highlight providers advance to the next eligible provider. Offline never calls Gemini or a non-loopback Ollama endpoint.
- Private/unlisted sources cannot use Gemini's direct public-YouTube URL path; use downloaded audio/video instead.
- If a section download fails, attempt one complete source download at 720p and reuse it. A failed full-source attempt is not repeated for each later clip; later clips can still attempt their own sections.
- If Intel QSV fails, use `libx264` with a fast preset.
- Per-clip failures do not stop later clips; all-clip failures and failures before clip proposals exist remain terminal project errors.

## 12. Build and run commands

Run commands from `D:\electroshorts` unless deliberately testing the C-drive source.

### Development app

```powershell
Set-Location 'D:\electroshorts'
$env:ELECTRO_HOME = 'D:\ElectroShortsData'
$env:CARGO_TARGET_DIR = 'D:\CodexTargets\electroshorts'
npm run dev
```

The Tauri window should load the frontend from port 5174 and start the engine on the first available loopback port beginning at 18080.

### Frontend-only validation

```powershell
Set-Location 'D:\electroshorts\frontend'
npm run build
```

### Rebuild the Python sidecar after backend changes

```powershell
Set-Location 'D:\electroshorts'
$env:ELECTRO_HOME = 'D:\ElectroShortsData'
$env:TEMP = 'D:\CodexTemp\electroshorts'
$env:TMP = 'D:\CodexTemp\electroshorts'
& 'D:\electroshorts\.venv\Scripts\python.exe' 'backend\build_sidecar.py' --skip-deps
```

The Tauri app runs the packaged sidecar. Editing backend Python source without rebuilding the sidecar will not change behavior in the desktop app.

### Production installer

```powershell
Set-Location 'D:\electroshorts'
& .\scripts\build-desktop.ps1
```

The build script imports the installed Visual Studio C++ environment and uses Microsoft's `Microsoft.Windows.SDK.CPP` and `Microsoft.Windows.SDK.CPP.x64` NuGet packages, version `10.0.26100.7705`, extracted under `D:\BuildTools\WindowsSDK\microsoft.windows.sdk.cpp` and `D:\BuildTools\WindowsSDK\microsoft.windows.sdk.cpp.x64`. The first contains SDK headers and `rc.exe`; the second contains x64 UCRT and Windows libraries. The archives were downloaded from `https://api.nuget.org/v3-flatcontainer/` and the resource compiler's Microsoft signature verified. It sets SDK paths for this build process without changing system registry entries, regenerates desktop icons from `frontend/public/logo.svg`, and limits Cargo to one job for this low-memory PC. Override `-SdkRoot`, `-TargetDir`, or `-TempDir` when needed.

The installer is NSIS, per-machine, and includes the packaged Python engine, FFmpeg, and ffprobe; it downloads the WebView2 bootstrapper when WebView2 is required. Expected output: `D:\CodexTargets\electroshorts\release\bundle\nsis\ElectroShorts_1.0.0_x64-setup.exe`. Rebuild the Python sidecar separately after backend source changes. The installer does not include `license_server/.env` or development runtime data; configure the deployed license API URL for use on other PCs.

Release build verified on 2026-09-30: the frontend production build, optimized Rust build, and NSIS packaging all passed. All six icon images embedded in the x64 application match `src-tauri/icons/icon.ico`. A convenience copy is saved to `D:\electroshorts\build\release\setup.exe`, with a SHA-256 checksum alongside it. This build does not resolve the separate Supabase availability issue affecting license activation, and the installer has not been installed as part of this build verification.

## 13. Previously fixed issues

- Corrected the URL downloader call to use `url=` instead of the invalid `source_value=` argument.
- Passed the exact bundled FFmpeg location to yt-dlp.
- Fixed the solo FFmpeg filter graph by joining compatible filters with commas.
- Added the missing `Optional` import used by the rerender schema.
- Made completed jobs replay their terminal SSE event to reconnecting clients.
- Persisted project errors for visible diagnosis.
- Pinned compatible MediaPipe/OpenCV/NumPy versions.
- Changed the Tauri/Vite development port to 5174.
- Added Buy Now to the activation window and fixed Next so it enters the main application.
- Added device/instance status in the top-right area and replaced the temporary activation path with the private license API.
- Increased the Rust build-script stack because recursive resource processing exceeded the default stack.
- Fixed FFmpeg discovery for the PyInstaller onedir layout where the engine folder and FFmpeg executables are siblings.
- Bound Tauri's target-suffixed bundled FFmpeg path into yt-dlp's partial-download availability context, avoiding a duplicate FFmpeg copy or system PATH dependency.
- Added optional in-memory yt-dlp browser-cookie authentication for Firefox, Chrome, and Edge, plus a silent logger so a windowless packaged engine reports the true extractor error instead of masking it with Windows `Errno 22`.
- Added an in-app short-video preview opened from each ready clip, with visible **Back to clips** and **Exit player** controls plus Escape/backdrop dismissal.
- Replaced the cross-origin raw MP4 Save anchor with an in-memory Blob download and disabled native video fullscreen, preventing the Tauri WebView from being replaced by a video-only page with no app navigation.
- Replaced the Clipper setup with the approved dark/green upload and format-selection UI; removed press transforms/grow effects globally.
- Moved disabled **UGC Studio · Coming Soon** to sidebar position four and added Shorts History in position five.
- Added the SSE-backed looping Live Analysis scanner and persistent conversion timing.
- Added complete square and landscape rendering support while retaining 9:16 as the default for existing projects.
- Restored the Clipper processing workspace as a two-pane view: live source analysis and progress on the left, with progressively completed shorts available on the right.
- Stopped terminal SSE jobs from reconnecting and replaying stale clip states; clip statuses now advance monotonically and completed video elements remain mounted instead of flashing a loading spinner every few seconds.
- Compacted the progressive-output pane into a fixed three-column grid with eight visible slots. The Clipper landing screen now opens in this two-pane layout before a file or URL is submitted, and a normal eight-short batch fits without scrolling while the source-analysis pane remains unchanged.
- Migrated all Gemini REST integrations to `gemini-3.6-flash` with `x-goog-api-key` header authentication. Highlight selection now logs cloud/local failures, persists `detection_provider` on each clip, emits it in the completed highlights stage event, and displays it in both the processing timeline and clip preview rationale panel.
- Fixed packaged face tracking by retaining Matplotlib, which MediaPipe imports eagerly through `drawing_utils`, in the PyInstaller sidecar. The build now fails if a packaged MediaPipe initialization smoke test fails, `/api/health` exposes face-tracking availability and its exact import error, and the previously failing source section produces dynamic tracking instead of centered-crop fallback.
- Fixed `KeyError: 'solo'` after successful face tracking when MediaPipe returned a two-person split plan but hook metadata requested solo output. Layout selection now converts the primary tracked face series before retargeting, malformed plans raise a controlled per-clip `RenderError`, and the affected six-clip project was recovered without repeating transcription or hook detection.

## 14. Known limitations and checks before release

- The end-to-end five-minute target has not yet been measured with a live Groq key across a complete ten-minute source. Component and mocked-pipeline checks pass, but network/provider latency will affect the result.
- A Groq key is needed to exercise the implemented cloud transcription path against the live API.
- YouTube may demand browser authentication for individual videos or IP sessions. On this PC, Chrome and Edge cookie extraction currently fail DPAPI decryption; Firefox is the practical source but must first be signed into YouTube and pass any challenge.
- Gemini direct YouTube processing currently supports public videos only and is documented as preview functionality.
- ElevenLabs, Fal, Sync, R2, and the production license API require their own credentials.
- Verify API quotas and commercial terms before selling subscriptions.
- Apply Supabase migrations 001, 002 and `003_device_limits.sql`, deploy `license_server`, and set the desktop `ELECTRO_LICENSE_API_URL` before a public release. On an existing 001/002 installation apply only 003; do not restore older RPC definitions afterwards.
- Automated frontend reliability regression tests now cover reconnects, partial completion, failed clips, and project isolation. The existing packaged-sidecar health smoke check passes. A real Offline transcription/render smoke test remains blocked by the local faster-whisper `mkl_malloc` allocation failure described above.
- `pip check` passes in the active environment. MediaPipe face tracking/import and the packaged self-test pass without adding the optional `jax`/`jaxlib` packages.
- Add cancellation, cleanup, retry limits, and disk-space protection for long jobs.
- Confirm bundled FFmpeg/codec licensing requirements for the final distribution model.
- Reopen the IDE at `D:\electroshorts`; the former C-drive project path no longer exists.
- Use `scripts/build-desktop.ps1` for release builds on this machine: the system Windows SDK installation is incomplete, so the script explicitly selects the downloaded SDK on D: (including `rc.exe`, `kernel32.lib`, and UCRT).

## 15. Rules for future coding agents

1. Read this file and the current code before proposing architecture changes.
2. Work only in `D:\electroshorts`. Treat `D:\electroshorts-c-migrated-20260909` as a read-only recovery backup.
3. Preserve unrelated user changes and inspect Git status before editing.
4. Do not log or return raw API keys, hardware identifiers, license tokens, or instance secrets.
5. Keep license activation server-backed; do not add development bypass keys to production builds.
6. After backend edits, rebuild the sidecar before declaring the desktop app fixed.
7. Verify frontend builds, Python imports/compilation, engine health, and at least one realistic media path in proportion to the change.
8. Do not kill unrelated processes. The engine and frontend deliberately support alternate ports.
9. Measure every pipeline stage before claiming a speed improvement.
10. Update this file when a material implementation, service, cost assumption, or command changes.

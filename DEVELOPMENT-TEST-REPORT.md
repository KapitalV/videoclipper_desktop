# Development database, test key and processing verification

Checked on 2026-10-17, Asia/Calcutta. This report covers the isolated source
development app. It does not verify production licensing or a rebuilt installer.

## Current result

The universal development serial `ELECTRO123456789` activates and revalidates
successfully. The source app is running at <http://localhost:5174> and
<http://10.30.229.144:5174>. Activation is in engine process memory; enter the
same prefilled serial again after restarting the engine.

The local SQLite database is healthy. The remote Supabase project could not
be reached: its configured hostname returns NXDOMAIN from both Google and
Cloudflare DNS. The earlier successful remote check is historical. Confirm
the project reference in the Supabase dashboard and resume it if paused, then
rerun `.venv\Scripts\python.exe -m license_server.manage check`. Receipt signing
and private license API deployment are also still pending. The development
test serial operates independently of Supabase and creates no cloud licenses.

## Fixes

- Added the durable `npm run dev:network` launcher. It sets both test flags,
  discovers current LAN addresses, checks authenticated engine and proxy
  readiness, refuses occupied ports and stops its owned Python process tree.
- Fixed expired test activation: after 24 hours the development activation
  form now offers the prefilled serial again. Ordinary production receipts
  retain their verification flow.
- Fixed portrait solo rendering: the crop filter referenced an undefined
  `source_h`. It now loads the source height alongside its width. The initial
  failed pipeline report is preserved in `build/dev-network/e2e-first-failure.json`.

## Verified

| Check | Result |
|---|---|
| Current backend regression suite | 103 passed, including real portrait encode/decode |
| Frontend regression suite | 26 passed, including production flag and expiry cases |
| Network launcher tests | 5 passed |
| TypeScript app and Vite configuration | Passed |
| Production frontend build with test flag set | Passed; generated entry excludes the test serial |
| Exact serial activation and revalidation | HTTP 200, valid `dev_test` |
| Incorrect serial | HTTP 400, rejected |
| Local and current LAN API access | Passed |
| Local SQLite integrity / foreign keys | `ok` / zero violations before and after processing |
| Offline media pipeline | Passed in 108.11 seconds; one ready 1080x1920 clip |
| SSE disconnect and replay | 112 contiguous events recovered, including ready and done |
| Output validation | Full FFmpeg decode, HTTP Range 206 and thumbnail 200 passed |
| Processing persistence | Tested project and clip saved as ready in SQLite |
| Private environment file / unauthenticated engine access | Rejected with 403 / 401 |
| Activation vault and persistent settings | No license vault created; settings unchanged |

The video test used the existing 21.9-second local fixture, cached Whisper small,
local heuristic highlights and the source renderer. It did not call a paid cloud
provider or activate a real customer license. Its project is
`4ee2b60f615c48fb81bb05290f844d7d`.

Rendered output:
`build/dev-network/engine-data/projects/4ee2b60f615c48fb81bb05290f844d7d/3c516c40d5104fceb084dbb1c16f4958.mp4`.

Browser clicking was not verified: Computer Use stopped because its policy
could not reliably determine the current browser URL. No further browser input
was attempted. The UI expiry behavior was verified with frontend regression
tests; live activation and processing were verified through the real HTTP API.

## Evidence and rerun

- `build/dev-network/e2e-report.json` and `e2e.log`
- `build/dev-network/database-check.json`
- `build/dev-network/network-verification.json`
- `build/dev-network/backend-regression-tests.log`
- `build/dev-network/frontend-regression-tests.log`
- `build/dev-network/production-frontend-build.log` and `production-serial-exclusion.json`

Start with `npm run dev:network`. Stop with
`npm run dev:network -- --stop`. After activating the test serial and configuring
the cached Whisper model, rerun the live API/media check with
`.venv\Scripts\python.exe scripts/smoke-dev-network.py`.

The renderer source fix initially made the earlier frozen engine manifest stale,
and the packaging guard correctly rejected it. The engine and desktop MSI were
subsequently rebuilt and verified on 18 October 2026 (Asia/Calcutta). The new
audit installer includes the rendering fix; see [DESKTOP-BUILD.md](DESKTOP-BUILD.md)
for its checksum, verification and production configuration limits.

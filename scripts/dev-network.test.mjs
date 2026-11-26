import assert from "node:assert/strict";
import net from "node:net";
import test from "node:test";
import { developmentEnvironment, isOurHealthyEngine, isThisRunStopRequest, networkUrls, requireFreePorts } from "./dev-network.mjs";

test("children inherit app configuration without private license, database or release signing credentials", () => {
  const input = {
    PATH: "fixture-path", GEMINI_API_KEY: "fixture-app-setting",
    SUPABASE_URL: "fixture-url", supabase_secret_key: "fixture-db-key",
    VITE_SUPABASE_SERVICE_ROLE_KEY: "fixture-leak", LICENSE_ADMIN_TOKEN: "fixture-admin",
    LICENSE_KEY_HASH_PEPPER: "fixture-pepper", LICENSE_RECEIPT_PRIVATE_KEY: "fixture-receipt",
    TAURI_SIGNING_PRIVATE_KEY: "fixture-signing", TAURI_SIGNING_PRIVATE_KEY_PASSWORD: "fixture-password",
    ELECTRO_ENGINE_TOKEN: "fixture-old-token", ELECTRO_DEV_ENGINE_TOKEN: "fixture-proxy-token",
    ELECTRO_DEV_SERIAL_TEST: "fixture-old-flag", VITE_ELECTRO_DEV_SERIAL: "fixture-old-flag",
    ELECTRO_RELEASE_PIPELINE: "fixture-production-flag",
  };
  assert.deepEqual(developmentEnvironment(input), { PATH: "fixture-path", GEMINI_API_KEY: "fixture-app-setting" });
  assert.equal(input.SUPABASE_URL, "fixture-url");
});

test("LAN URLs come from current external IPv4 interfaces and are unique", () => {
  assert.deepEqual(networkUrls({
    loopback: [{ family: "IPv4", address: "127.0.0.1", internal: true }],
    wifi: [{ family: "IPv4", address: "192.168.1.73", internal: false }],
    duplicate: [{ family: 4, address: "192.168.1.73", internal: false }],
    cable: [{ family: "IPv4", address: "10.0.0.2", internal: false }],
    irrelevant: [
      { family: "IPv6", address: "fe80::1", internal: false },
      { family: "IPv4", address: "169.254.12.3", internal: false },
      { family: "IPv4", address: "invalid", internal: false },
    ],
  }), ["http://192.168.1.73:5174", "http://10.0.0.2:5174"]);
  assert.deepEqual(networkUrls({}), []);
});

test("readiness rejects stale or unauthenticated engines and missing media dependencies", () => {
  const healthy = { status: "ok", engine: "electro-engine", version: "1.0.0", session_token: "fixture-token", ffmpeg: true };
  assert.equal(isOurHealthyEngine(healthy, "fixture-token", "1.0.0"), true);
  for (const changed of [null, {}, { ...healthy, status: "error" }, { ...healthy, engine: "other" },
    { ...healthy, version: "0.9.0" }, { ...healthy, session_token: "other-session" },
    { ...healthy, ffmpeg: false }, { ...healthy, ffmpeg: "true" }]) {
    assert.equal(isOurHealthyEngine(changed, "fixture-token", "1.0.0"), false);
  }
});

test("a stale stop request cannot stop a new launcher even if its PID was reused", () => {
  const state = { launcher_pid: 123, started_at_utc: "2026-10-17T10:00:00.000Z" };
  assert.equal(isThisRunStopRequest({ ...state }, state), true);
  assert.equal(isThisRunStopRequest({ ...state, launcher_pid: 456 }, state), false);
  assert.equal(isThisRunStopRequest({ ...state, started_at_utc: "2026-10-16T10:00:00.000Z" }, state), false);
  assert.equal(isThisRunStopRequest(null, state), false);
});

test("port preflight refuses a collision, leaves the listener alive and releases its own reservations", async () => {
  const existing = net.createServer();
  const probe = net.createServer();
  const listen = (server, port = 0) => new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen({ host: "127.0.0.1", port, exclusive: true }, () => resolve(server.address().port));
  });
  const close = (server) => new Promise((resolve) => server.close(resolve));
  const busyPort = await listen(existing);
  const freePort = await listen(probe);
  await close(probe);
  try {
    await assert.rejects(requireFreePorts([
      { host: "127.0.0.1", port: freePort }, { host: "127.0.0.1", port: busyPort },
    ]), new RegExp(`Port ${busyPort}.*unavailable`));
    assert.equal(existing.listening, true);
    await requireFreePorts([{ host: "127.0.0.1", port: freePort }]);
    await listen(probe, freePort);
    await close(probe);
  } finally {
    await close(existing);
    if (probe.listening) await close(probe);
  }
});

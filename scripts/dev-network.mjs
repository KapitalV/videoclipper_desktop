import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { closeSync, existsSync, mkdirSync, openSync, readFileSync, writeFileSync } from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const work = path.join(root, "build", "dev-network");
const enginePort = 18080;
const frontendPort = 5174;
const stateFile = path.join(work, "processes.json");
const stopFile = path.join(work, "stop-request.json");

export function developmentEnvironment(environment) {
  const result = { ...environment };
  const privateNames = new Set([
    "LICENSE_ADMIN_TOKEN", "LICENSE_KEY_HASH_PEPPER", "LICENSE_RECEIPT_PRIVATE_KEY",
    "TAURI_SIGNING_PRIVATE_KEY", "TAURI_SIGNING_PRIVATE_KEY_PASSWORD",
    "ELECTRO_ENGINE_TOKEN", "ELECTRO_DEV_ENGINE_TOKEN", "ELECTRO_DEV_SERIAL_TEST",
    "VITE_ELECTRO_DEV_SERIAL", "ELECTRO_RELEASE_PIPELINE",
  ]);
  for (const name of Object.keys(result)) {
    const upper = name.toUpperCase();
    if (upper.includes("SUPABASE_") || privateNames.has(upper)) delete result[name];
  }
  return result;
}

export function networkUrls(interfaces = os.networkInterfaces()) {
  const addresses = Object.values(interfaces).flat().filter((entry) => entry
    && (entry.family === "IPv4" || entry.family === 4) && !entry.internal
    && !entry.address.startsWith("169.254.") && net.isIPv4(entry.address));
  return [...new Set(addresses.map((entry) => `http://${entry.address}:${frontendPort}`))];
}

export async function requireFreePorts(ports) {
  const reservations = [];
  try {
    for (const { host, port } of ports) {
      const server = net.createServer();
      await new Promise((resolve, reject) => {
        server.once("error", () => reject(new Error(`Port ${port} on ${host} is unavailable. Stop its owner or use the existing development session.`)));
        server.listen({ host, port, exclusive: true }, resolve);
      });
      reservations.push(server);
    }
  } finally {
    await Promise.all(reservations.map((server) => new Promise((resolve) => server.close(resolve))));
  }
}

export function isOurHealthyEngine(value, token, version) {
  return value?.status === "ok" && value.engine === "electro-engine"
    && value.version === version && value.session_token === token && value.ffmpeg === true;
}

export function isThisRunStopRequest(request, state) {
  return request?.launcher_pid === state.launcher_pid && request?.started_at_utc === state.started_at_utc;
}

const pause = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

async function stopChildTree(child) {
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
  if (process.platform === "win32") {
    // The venv python.exe launcher can own a second Python process. Killing only
    // the launcher leaves that engine alive; /T includes its owned descendants.
    const taskkill = path.join(process.env.SystemRoot || "C:\\Windows", "System32", "taskkill.exe");
    await new Promise((resolve) => {
      const killer = spawn(taskkill, ["/PID", String(child.pid), "/T", "/F"], {
        windowsHide: true, stdio: "ignore", timeout: 10000,
      });
      killer.once("error", resolve);
      killer.once("close", resolve);
    });
  } else {
    try { process.kill(-child.pid, "SIGTERM"); } catch { /* The owned group already exited. */ }
    await pause(300);
    try { process.kill(-child.pid, "SIGKILL"); } catch { /* The owned group already exited. */ }
  }
  if (child.exitCode === null && child.signalCode === null) {
    await Promise.race([
      new Promise((resolve) => child.once("close", resolve)),
      pause(3000),
    ]);
  }
  if (child.exitCode === null && child.signalCode === null) {
    throw new Error("An owned development process did not stop. Check build/dev-network/processes.json.");
  }
}

async function fetchHealth(url, token, signal) {
  const origin = new URL(url).port === String(enginePort)
    ? `http://localhost:${frontendPort}` : new URL(url).origin;
  const response = await fetch(url, {
    headers: { "X-Electro-Token": token, Origin: origin },
    signal: AbortSignal.any([signal, AbortSignal.timeout(3000)]), redirect: "error",
  });
  if (!response.ok) return null;
  return response.json();
}

export async function main() {
  const args = process.argv.slice(2);
  if (args.length > 1 || args.some((arg) => !["--check", "--stop"].includes(arg))) {
    throw new Error("Usage: npm run dev:network [-- --check | --stop]");
  }
  if (args.includes("--stop")) {
    if (!existsSync(stateFile)) throw new Error("No development launcher state exists.");
    const state = JSON.parse(readFileSync(stateFile, "utf8"));
    if (!["starting", "ready"].includes(state.status)) {
      console.log(`Development launcher state is ${state.status}; no stop request needed.`);
      return;
    }
    // Request shutdown from the owning launcher. Never terminate a PID read
    // from a stale state file: that PID may now belong to an unrelated app.
    writeFileSync(stopFile, `${JSON.stringify({ launcher_pid: state.launcher_pid, started_at_utc: state.started_at_utc })}\n`);
    console.log("Development stop requested. The owning launcher will stop its child process trees.");
    return;
  }
  const defaultPython = path.join(root, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
  const python = (process.env.ELECTRO_PYTHON || "").trim() || defaultPython;
  const vite = path.join(root, "frontend", "node_modules", "vite", "bin", "vite.js");
  if (!existsSync(python) || !existsSync(vite)) {
    throw new Error("Install the project .venv dependencies and frontend npm dependencies first. See README.md.");
  }
  await requireFreePorts([{ host: "127.0.0.1", port: enginePort }, { host: "0.0.0.0", port: frontendPort }]);
  if (process.argv.includes("--check")) {
    console.log("Development dependencies found; ports 18080 and 5174 are available.");
    return;
  }

  mkdirSync(work, { recursive: true });
  const token = randomUUID();
  const version = JSON.parse(readFileSync(path.join(root, "package.json"), "utf8")).version;
  const commonEnv = developmentEnvironment(process.env);
  const abort = new AbortController();
  const children = [];
  const state = {
    status: "starting", started_at_utc: new Date().toISOString(), launcher_pid: process.pid,
    version, local_url: `http://localhost:${frontendPort}`, lan_urls: networkUrls(),
    backend_url: `http://127.0.0.1:${enginePort}`, browser_api_uses_dev_proxy: true,
    test_license_source: "dev_test", activation_persists: false,
  };
  const saveState = () => writeFileSync(stateFile, `${JSON.stringify(state, null, 2)}\n`);
  saveState();
  let stopPromise;
  let stopMonitor;
  function stop(code, failed = false) {
    if (stopPromise) return stopPromise;
    abort.abort();
    clearInterval(stopMonitor);
    state.status = failed ? "failed" : "stopping";
    saveState();
    stopPromise = (async () => {
      const results = await Promise.allSettled(children.map(stopChildTree));
      const cleanupFailed = results.some((result) => result.status === "rejected");
      if (cleanupFailed) console.error("Development cleanup failed. Inspect owned process IDs in build/dev-network/processes.json.");
      state.status = failed || cleanupFailed ? "failed" : "stopped";
      state.stopped_at_utc = new Date().toISOString();
      saveState();
      process.exitCode = cleanupFailed ? 1 : code;
    })();
    return stopPromise;
  }
  for (const signal of ["SIGINT", "SIGTERM", ...(process.platform === "win32" ? ["SIGBREAK"] : [])]) {
    process.once(signal, () => { void stop(0); });
  }
  stopMonitor = setInterval(() => {
    try {
      const request = JSON.parse(readFileSync(stopFile, "utf8"));
      if (isThisRunStopRequest(request, state)) void stop(0);
    } catch { /* No request, or an incomplete concurrent write. Retry on the next tick. */ }
  }, 500);
  stopMonitor.unref();
  function spawnService(name, executable, args, cwd, extraEnv) {
    const stdout = openSync(path.join(work, `${name}.stdout.log`), "w");
    const stderr = openSync(path.join(work, `${name}.stderr.log`), "w");
    let child;
    try {
      child = spawn(executable, args, {
        cwd, windowsHide: true, detached: process.platform !== "win32",
        env: { ...commonEnv, ...extraEnv }, stdio: ["ignore", stdout, stderr],
      });
    } finally {
      closeSync(stdout);
      closeSync(stderr);
    }
    children.push(child);
    state[`${name}_pid`] = child.pid ?? null;
    saveState();
    child.once("error", () => {
      console.error(`${name} failed to start; check build/dev-network/${name}.stderr.log.`);
      void stop(1, true);
    });
    child.once("exit", (code) => {
      if (!abort.signal.aborted) {
        console.error(`${name} exited (${code ?? "signal"}); check its development logs.`);
        void stop(1, true);
      }
    });
  }
  try {
    spawnService("engine", python, [path.join(root, "scripts", "dev_engine.py"), "--host", "127.0.0.1", "--port", String(enginePort)], root, {
      ELECTRO_HOME: path.join(work, "engine-data"), ELECTRO_ENGINE_TOKEN: token,
      ELECTRO_DEV_SERIAL_TEST: "1", ELECTRO_APP_VERSION: version,
    });
    spawnService("frontend", process.execPath, [vite, "--host", "0.0.0.0", "--port", String(frontendPort), "--strictPort"], path.join(root, "frontend"), {
      ELECTRO_DEV_ENGINE_TOKEN: token, VITE_ELECTRO_DEV_SERIAL: "1",
    });
    console.log("Starting isolated development engine and network frontend; waiting for authenticated readiness...");
    const deadline = Date.now() + 120000;
    let ready = false;
    while (!abort.signal.aborted && Date.now() < deadline) {
      try {
        const values = await Promise.all([
          fetchHealth(`http://127.0.0.1:${enginePort}/api/health`, token, abort.signal),
          fetchHealth(`http://127.0.0.1:${frontendPort}/api/health`, token, abort.signal),
        ]);
        if (values.every((value) => isOurHealthyEngine(value, token, version))) {
          ready = true;
          break;
        }
      } catch { /* Starting children can briefly refuse connections. Never log health bodies or tokens. */ }
      await pause(400);
    }
    if (abort.signal.aborted) return await stopPromise;
    if (!ready) throw new Error("Development readiness timed out. Check engine/frontend logs in build/dev-network; FFmpeg and FFprobe must be available.");
    state.status = "ready";
    state.ready_at_utc = new Date().toISOString();
    saveState();
    console.log(`Development ready: ${state.local_url}`);
    for (const url of state.lan_urls) console.log(`Network: ${url}`);
    console.log("Test serial: ELECTRO123456789 (development process memory only). Stop with Ctrl+C.");
  } catch (error) {
    // All errors emitted here are static launcher messages, never HTTP bodies.
    console.error(error.message);
    await stop(1, true);
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((error) => {
    console.error(error.message);
    process.exitCode = 1;
  });
}

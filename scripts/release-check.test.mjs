import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";
import test from "node:test";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const work = path.join(root, "build", "release-validation-tests");
fs.mkdirSync(work, { recursive: true });
const fixture = fs.mkdtempSync(path.join(work, "run-"));
const triple = "x86_64-pc-windows-msvc";
const version = "1.0.0";
const write = (name, data) => {
  fs.mkdirSync(path.dirname(path.join(fixture, name)), { recursive: true });
  fs.writeFileSync(path.join(fixture, name), data);
};
const json = (name, data) => write(name, `${JSON.stringify(data, null, 2)}\n`);
for (const name of ["version.mjs", "release-check.mjs", "stage-runtime.mjs"]) {
  write(`scripts/${name}`, fs.readFileSync(path.join(root, "scripts", name)));
}
json("package.json", { version });
json("frontend/package.json", { version });
for (const name of ["package-lock.json", "frontend/package-lock.json"]) json(name, { version, packages: { "": { version } } });
write("src-tauri/Cargo.toml", `[package]\nname = "fixture"\nversion = "${version}"\n`);
json("src-tauri/tauri.conf.json", {
  version,
  app: { security: { csp: "default-src 'self'" } },
  plugins: { updater: { requireSignedVersion: true, allowDowngrades: false } },
  bundle: {
    publisher: "Fixture", createUpdaterArtifacts: true, targets: ["msi"],
    windows: {
      allowDowngrades: false,
      webviewInstallMode: { type: "offlineInstaller" },
      wix: {
        upgradeCode: "1c690db3-5a3f-5ee0-8bbd-4a618666dfdb",
        template: "installer/main.wxs",
        enableElevatedUpdateTask: false,
      },
    },
    resources: {
      [`binaries/electro-engine-${triple}`]: `binaries/electro-engine-${triple}`,
      "binaries/runtime/vcruntime140.dll": "vcruntime140.dll",
      "binaries/runtime/vcruntime140_1.dll": "vcruntime140_1.dll",
    },
  },
});
const wixTemplate = fs.readFileSync(path.join(root, "src-tauri/installer/main.wxs"), "utf8");
write("src-tauri/installer/main.wxs", wixTemplate);
const publicConfig = { license_api_url: "", license_public_key: "", updater_endpoint: "", updater_public_key: "" };
json("backend/release-config.json", publicConfig);
const configBytes = fs.readFileSync(path.join(fixture, "backend/release-config.json"));
function run(script, args = []) {
  return spawnSync(process.execPath, [path.join(fixture, "scripts", script), ...args], {
    cwd: fixture, encoding: "utf8", env: { ...process.env, ELECTRO_AUDIT_BUILD: "0", ELECTRO_RELEASE_PIPELINE: "0", TAURI_ENV_TARGET_TRIPLE: triple },
  });
}
const sync = run("version.mjs", ["--sync"]);
assert.equal(sync.status, 0, sync.stderr);
function pe(machine = 0x8664) {
  const data = Buffer.alloc(70);
  data.write("MZ"); data.writeUInt32LE(64, 60); data.writeUInt32LE(0x00004550, 64); data.writeUInt16LE(machine, 68);
  return data;
}
const engine = `src-tauri/binaries/electro-engine-${triple}`;
for (const tool of ["ffmpeg", "ffprobe"]) write(`src-tauri/binaries/${tool}-${triple}.exe`, pe());
write(`${engine}/electro-engine-${triple}.exe`, pe());
for (const dll of ["python312.dll", "vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "msvcp140_1.dll", "concrt140.dll"]) write(`${engine}/_internal/${dll}`, pe());
const stage = run("stage-runtime.mjs");
assert.equal(stage.status, 0, stage.stderr);
write(`${engine}/_internal/release-config.json`, configBytes);
const digest = crypto.createHash("sha256").update("version.py\n").update(fs.readFileSync(path.join(fixture, "backend/version.py"))).update("\n").digest("hex");
const manifest = { app_version: version, target: triple, source_sha256: digest, release_config_sha256: crypto.createHash("sha256").update(configBytes).digest("hex") };
json(`${engine}/release-build.json`, manifest);
const output = (result) => `${result.stdout}\n${result.stderr}`;

test("blank public config fails production but permits explicit audit validation", () => {
  const release = run("release-check.mjs", ["--config-only"]);
  assert.notEqual(release.status, 0); assert.match(output(release), /license_api_url is required/);
  const audit = run("release-check.mjs", ["--config-only", "--audit-build"]);
  assert.equal(audit.status, 0, output(audit));
});
test("HTTP endpoints, embedded credentials and fragments fail even for audit artifacts", () => {
  for (const value of ["http://updates.vendor.test/latest", "https://user:secret@updates.vendor.test/latest", "https://updates.vendor.com/latest#fragment"]) {
    json("backend/release-config.json", { ...publicConfig, updater_endpoint: value });
    const result = run("release-check.mjs", ["--config-only", "--audit-build"]);
    assert.notEqual(result.status, 0); assert.match(output(result), /trusted HTTPS URL/);
  }
  write("backend/release-config.json", configBytes);
});
test("private/unknown config fields and malformed public keys fail", () => {
  json("backend/release-config.json", { ...publicConfig, signing_private_key: "not-a-real-key" });
  let result = run("release-check.mjs", ["--config-only", "--audit-build"]);
  assert.notEqual(result.status, 0); assert.match(output(result), /only the four documented public strings/);
  json("backend/release-config.json", { ...publicConfig, license_public_key: "YWJj" });
  result = run("release-check.mjs", ["--config-only", "--audit-build"]);
  assert.notEqual(result.status, 0); assert.match(output(result), /32-byte Ed25519/);
  write("backend/release-config.json", configBytes);
});

test("public trust configuration rejects whitespace and mismatched bundler keys", () => {
  json("backend/release-config.json", { ...publicConfig, updater_endpoint: " https://updates.vendor.com/latest " });
  let result = run("release-check.mjs", ["--config-only", "--audit-build"]);
  assert.notEqual(result.status, 0); assert.match(output(result), /leading\/trailing whitespace/);
  const key = Buffer.from(`untrusted comment: fixture public key\n${Buffer.concat([Buffer.from("Ed"), Buffer.alloc(40, 1)]).toString("base64")}\n`).toString("base64");
  json("backend/release-config.json", { ...publicConfig, updater_public_key: key });
  result = run("release-check.mjs", ["--config-only", "--audit-build"]);
  assert.notEqual(result.status, 0); assert.match(output(result), /pubkey must exactly match/);
  const configName = "src-tauri/tauri.conf.json";
  const original = JSON.parse(fs.readFileSync(path.join(fixture, configName), "utf8"));
  const configured = structuredClone(original);
  configured.plugins.updater.pubkey = key;
  json(configName, configured);
  result = run("release-check.mjs", ["--config-only", "--audit-build"]);
  assert.equal(result.status, 0, output(result));
  json(configName, original);
  write("backend/release-config.json", configBytes);
});

test("production packaging requires the pipeline that adds signed-version metadata", () => {
  const key = Buffer.from(`untrusted comment: fixture public key\n${Buffer.concat([Buffer.from("Ed"), Buffer.alloc(40, 1)]).toString("base64")}\n`).toString("base64");
  const configuredPublic = {
    license_api_url: "https://licenses.vendor.com",
    license_public_key: Buffer.alloc(32, 1).toString("base64"),
    updater_endpoint: "https://updates.vendor.com/latest",
    updater_public_key: key,
  };
  const configName = "src-tauri/tauri.conf.json";
  const original = JSON.parse(fs.readFileSync(path.join(fixture, configName), "utf8"));
  const configured = structuredClone(original);
  configured.plugins.updater.pubkey = key;
  json(configName, configured);
  json("backend/release-config.json", configuredPublic);
  const preflight = run("release-check.mjs", ["--config-only"]);
  assert.equal(preflight.status, 0, output(preflight));
  const direct = run("release-check.mjs");
  assert.notEqual(direct.status, 0); assert.match(output(direct), /must use scripts\/build-desktop.ps1/);
  json(configName, original);
  write("backend/release-config.json", configBytes);
});
test("synchronized versions pass and mismatches fail", () => {
  assert.equal(run("version.mjs", ["--check"]).status, 0);
  json("frontend/package.json", { version: "1.0.1" });
  const result = run("version.mjs", ["--check"]);
  assert.notEqual(result.status, 0); assert.match(output(result), /Version mismatch/);
  json("frontend/package.json", { version });
  json("package.json", { version: "256.0.0" });
  assert.equal(run("version.mjs", ["--sync"]).status, 0);
  const unsupportedMsiVersion = run("release-check.mjs", ["--config-only", "--audit-build"]);
  assert.notEqual(unsupportedMsiVersion.status, 0); assert.match(output(unsupportedMsiVersion), /MSI versions require/);
  json("package.json", { version });
  assert.equal(run("version.mjs", ["--sync"]).status, 0);
});
test("missing, wrong architecture and stale bundled resources fail", { skip: process.platform !== "win32" || process.arch !== "x64" }, () => {
  let result = run("release-check.mjs", ["--audit-build"]);
  assert.equal(result.status, 0, output(result));
  const tool = `src-tauri/binaries/ffprobe-${triple}.exe`;
  fs.renameSync(path.join(fixture, tool), path.join(fixture, `${tool}.held`));
  result = run("release-check.mjs", ["--audit-build"]);
  assert.notEqual(result.status, 0); assert.match(output(result), /Required bundled resource missing/);
  fs.renameSync(path.join(fixture, `${tool}.held`), path.join(fixture, tool));
  write(tool, pe(0x14c));
  result = run("release-check.mjs", ["--audit-build"]);
  assert.notEqual(result.status, 0); assert.match(output(result), /must be x64/);
  write(tool, pe());
  json(`${engine}/release-build.json`, { ...manifest, app_version: "1.0.1" });
  result = run("release-check.mjs", ["--audit-build"]);
  assert.notEqual(result.status, 0); assert.match(output(result), /manifest is stale/);
  json(`${engine}/release-build.json`, manifest);
});
test("desktop runtime staging requires x64 sources and restores byte-identical distinct copies", () => {
  const source = `${engine}/_internal/vcruntime140.dll`;
  const destination = "src-tauri/binaries/runtime/vcruntime140.dll";
  assert.notEqual(path.resolve(fixture, source), path.resolve(fixture, destination));
  assert.deepEqual(fs.readFileSync(path.join(fixture, source)), fs.readFileSync(path.join(fixture, destination)));
  write(destination, Buffer.concat([pe(), Buffer.from("stale")]));
  let result = run("stage-runtime.mjs");
  assert.equal(result.status, 0, output(result));
  assert.deepEqual(fs.readFileSync(path.join(fixture, source)), fs.readFileSync(path.join(fixture, destination)));
  write(source, pe(0x14c));
  result = run("stage-runtime.mjs");
  assert.notEqual(result.status, 0); assert.match(output(result), /must be a Windows x64 PE/);
  write(source, pe());
});
test("missing, modified or deduplicated desktop runtime resources block packaging", { skip: process.platform !== "win32" || process.arch !== "x64" }, () => {
  const staged = "src-tauri/binaries/runtime/vcruntime140.dll";
  fs.renameSync(path.join(fixture, staged), path.join(fixture, `${staged}.held`));
  let result = run("release-check.mjs", ["--audit-build"]);
  assert.notEqual(result.status, 0); assert.match(output(result), /Required bundled resource missing/);
  fs.renameSync(path.join(fixture, `${staged}.held`), path.join(fixture, staged));
  write(staged, Buffer.concat([pe(), Buffer.from("stale")]));
  result = run("release-check.mjs", ["--audit-build"]);
  assert.notEqual(result.status, 0); assert.match(output(result), /does not match the bundled engine runtime/);
  assert.equal(run("stage-runtime.mjs").status, 0);
  const configName = "src-tauri/tauri.conf.json";
  const config = JSON.parse(fs.readFileSync(path.join(fixture, configName), "utf8"));
  const original = structuredClone(config);
  delete config.bundle.resources["binaries/runtime/vcruntime140.dll"];
  config.bundle.resources[`binaries/electro-engine-${triple}/_internal/vcruntime140.dll`] = "vcruntime140.dll";
  json(configName, config);
  result = run("release-check.mjs", ["--audit-build"]);
  assert.notEqual(result.status, 0); assert.match(output(result), /distinct staged vcruntime140.dll resource/);
  json(configName, original);
  result = run("release-check.mjs", ["--audit-build"]);
  assert.equal(result.status, 0, output(result));
});
test("MSI packaging requires stable product identity and transactional installer configuration", { skip: process.platform !== "win32" || process.arch !== "x64" }, () => {
  const name = "src-tauri/tauri.conf.json";
  const original = JSON.parse(fs.readFileSync(path.join(fixture, name), "utf8"));
  const mutations = [
    [config => { config.bundle.targets = ["nsis"]; }, /must use MSI/],
    [config => { config.bundle.windows.wix.upgradeCode = "00000000-0000-0000-0000-000000000000"; }, /pinned upgradeCode/],
    [config => { config.bundle.windows.wix.template = null; }, /pinned upgradeCode/],
    [config => { config.bundle.windows.wix.enableElevatedUpdateTask = true; }, /pinned upgradeCode/],
    [config => { config.bundle.windows.allowDowngrades = true; }, /pinned upgradeCode/],
  ];
  for (const [mutate, error] of mutations) {
    const changed = structuredClone(original);
    mutate(changed); json(name, changed);
    const result = run("release-check.mjs", ["--audit-build"]);
    assert.notEqual(result.status, 0); assert.match(output(result), error);
  }
  json(name, original);
  assert.equal(run("release-check.mjs", ["--audit-build"]).status, 0);
});
test("WiX packaging refuses broken rollback and legacy NSIS migration guards", { skip: process.platform !== "win32" || process.arch !== "x64" }, () => {
  const name = "src-tauri/installer/main.wxs";
  const mutations = [
    [wixTemplate.replaceAll('Schedule="afterInstallInitialize"', 'Schedule="afterInstallValidate"'), /afterInstallInitialize rollback/],
    [wixTemplate.replace('>NOT RollbackDisabled</Condition>', '>1</Condition>'), /rollback is disabled/],
    [wixTemplate.replace('Root="HKCU"', 'Root="HKLM"'), /legacy NSIS LEGACY_NSIS_USER/],
    [wixTemplate.replace('Win64="no"', 'Win64="yes"'), /legacy NSIS LEGACY_NSIS_MACHINE/],
    [wixTemplate.replace('>NOT (LEGACY_NSIS_MACHINE OR LEGACY_NSIS_USER OR LEGACY_NSIS_AUDIT_MACHINE OR LEGACY_NSIS_AUDIT_USER)</Condition>', '>1</Condition>'), /refuse unmanaged NSIS migrations/],
  ];
  for (const [changed, error] of mutations) {
    write(name, changed);
    const result = run("release-check.mjs", ["--audit-build"]);
    assert.notEqual(result.status, 0); assert.match(output(result), error);
  }
  write(name, wixTemplate);
  assert.equal(run("release-check.mjs", ["--audit-build"]).status, 0);
});

test("allow-unsigned-authenticode still enforces updater signing keys and manifest generation", async () => {
  const { buildLatestManifest } = await import("./generate-latest-json.mjs");
  const key = Buffer.from(`untrusted comment: fixture public key\n${Buffer.concat([Buffer.from("Ed"), Buffer.alloc(40, 1)]).toString("base64")}\n`).toString("base64");
  const configName = "src-tauri/tauri.conf.json";
  const original = JSON.parse(fs.readFileSync(path.join(fixture, configName), "utf8"));
  const configured = structuredClone(original);
  configured.productName = "ElectroShorts";
  configured.plugins.updater.pubkey = key;
  configured.plugins.updater.endpoints = ["https://github.com/KapitalV/videoclipper_desktop/releases/latest/download/latest.json"];
  try {
    json(configName, configured);
    json("backend/release-config.json", {
      license_api_url: "https://licenses.vendor.com",
      license_public_key: Buffer.alloc(32, 1).toString("base64"),
      updater_endpoint: "https://github.com/KapitalV/videoclipper_desktop/releases/latest/download/latest.json",
      updater_public_key: key,
    });
    const configuredBytes = fs.readFileSync(path.join(fixture, "backend/release-config.json"));
    write(`${engine}/_internal/release-config.json`, configuredBytes);
    json(`${engine}/release-build.json`, { ...manifest, release_config_sha256: crypto.createHash("sha256").update(configuredBytes).digest("hex") });

    const msiDir = path.join(fixture, "msi-out");
    fs.mkdirSync(msiDir, { recursive: true });
    const msiPath = path.join(msiDir, `ElectroShorts_${version}_x64_en-US.msi`);
    fs.writeFileSync(msiPath, Buffer.concat([Buffer.from([0xd0, 0xcf, 0x11, 0xe0, 0xa1, 0xb1, 0x1a, 0xe1]), Buffer.alloc(16)]));
    const sig = Buffer.from("signed-version-signature").toString("base64");
    fs.writeFileSync(`${msiPath}.sig`, sig);

    const latestManifest = buildLatestManifest({
      bundleDir: msiDir,
      repo: "KapitalV/videoclipper_desktop",
      version,
      productName: "ElectroShorts",
      pubDate: "2026-11-27T00:00:00.000Z",
    });
    assert.equal(latestManifest.version, version);
    assert.equal(
      latestManifest.platforms["windows-x86_64-msi"].url,
      `https://github.com/KapitalV/videoclipper_desktop/releases/download/v${version}/ElectroShorts_${version}_x64_en-US.msi`,
    );
    assert.equal(latestManifest.platforms["windows-x86_64"].signature, sig);

    if (process.platform === "win32" && process.arch === "x64") {
      const missingKey = spawnSync(process.execPath, [path.join(fixture, "scripts", "release-check.mjs"), "--allow-unsigned-authenticode"], {
        cwd: fixture,
        encoding: "utf8",
        env: { ...process.env, ELECTRO_AUDIT_BUILD: "0", ELECTRO_RELEASE_PIPELINE: "1", TAURI_ENV_TARGET_TRIPLE: triple, TAURI_SIGNING_PRIVATE_KEY: "" },
      });
      assert.notEqual(missingKey.status, 0);
      assert.match(output(missingKey), /TAURI_SIGNING_PRIVATE_KEY/);

      const allowed = spawnSync(process.execPath, [path.join(fixture, "scripts", "release-check.mjs"), "--allow-unsigned-authenticode"], {
        cwd: fixture,
        encoding: "utf8",
        env: { ...process.env, ELECTRO_AUDIT_BUILD: "0", ELECTRO_RELEASE_PIPELINE: "1", TAURI_ENV_TARGET_TRIPLE: triple, TAURI_SIGNING_PRIVATE_KEY: "dummy-secret" },
      });
      assert.equal(allowed.status, 0, output(allowed));
    }
  } finally {
    json(configName, original);
    write("backend/release-config.json", configBytes);
    write(`${engine}/_internal/release-config.json`, configBytes);
    json(`${engine}/release-build.json`, manifest);
  }
});

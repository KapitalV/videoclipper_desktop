// Fail closed before a release installer is assembled. No secret is printed,
// copied, or stored here; release-config.json contains public trust material.
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const audit = process.argv.includes("--audit-build") || process.env.ELECTRO_AUDIT_BUILD === "1";
const allowUnsignedAuthenticode = process.argv.includes("--allow-unsigned-authenticode")
  || process.env.ELECTRO_ALLOW_UNSIGNED_AUTHENTICODE === "1";
const configOnly = process.argv.includes("--config-only");
const triple = "x86_64-pc-windows-msvc";
const version = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8")).version;
const readJson = (name) => JSON.parse(fs.readFileSync(path.join(root, name), "utf8"));
const requireValue = (condition, message) => { if (!condition) throw new Error(message); };
const bytesHash = (buffer) => crypto.createHash("sha256").update(buffer).digest("hex");
execFileSync(process.execPath, [path.join(root, "scripts/version.mjs"), "--check"], { stdio: "inherit" });
const [major, minor, patch] = version.split(".").map(Number);
requireValue(major <= 255 && minor <= 255 && patch <= 65535,
  "MSI versions require major/minor <= 255 and patch <= 65535; choose a supported MAJOR.MINOR.PATCH version.");

const configBytes = fs.readFileSync(path.join(root, "backend/release-config.json"));
const config = JSON.parse(configBytes.toString("utf8"));
const fields = ["license_api_url", "license_public_key", "updater_endpoint", "updater_public_key"];
requireValue(fields.every((name) => typeof config[name] === "string") && Object.keys(config).every((name) => fields.includes(name)),
  "release-config.json may contain only the four documented public strings; never put server secrets or private signing keys in it.");
requireValue(fields.every((name) => config[name] === config[name].trim()),
  "Public release configuration must not contain leading/trailing whitespace; paste canonical endpoints and public keys.");
function httpsEndpoint(name) {
  const value = config[name].trim();
  if (!value && audit) return;
  requireValue(value, `${name} is required for a production release.`);
  const endpoint = new URL(value);
  requireValue(endpoint.protocol === "https:" && !endpoint.username && !endpoint.password && !endpoint.hash,
    `${name} must be a trusted HTTPS URL without embedded credentials or fragments.`);
  requireValue(!["localhost", "127.0.0.1", "[::1]", "example.com", "example.net", "example.org"].includes(endpoint.hostname)
    && !/\.(localhost|example|invalid|test)$/.test(endpoint.hostname), `${name} cannot use a development/placeholder host.`);
}
httpsEndpoint("license_api_url");
httpsEndpoint("updater_endpoint");
function base64(value, name) {
  requireValue(/^[A-Za-z0-9+/]+={0,2}$/.test(value), `${name} must be canonical base64 public key material.`);
  const decoded = Buffer.from(value, "base64");
  requireValue(decoded.toString("base64") === value, `${name} is not canonical base64.`);
  return decoded;
}
if (config.license_public_key || !audit) {
  requireValue(base64(config.license_public_key.trim(), "license_public_key").length === 32,
    "license_public_key must encode a raw 32-byte Ed25519 public key.");
}
if (config.updater_public_key || !audit) {
  const minisign = base64(config.updater_public_key.trim(), "updater_public_key").toString("utf8").trim().split(/\r?\n/);
  requireValue(minisign.length === 2 && minisign[0].startsWith("untrusted comment:")
    && base64(minisign[1], "updater_public_key packet").length === 42,
    "updater_public_key must be a Tauri minisign public key, never its private key.");
}
const tauri = readJson("src-tauri/tauri.conf.json");
requireValue((tauri.plugins?.updater?.pubkey ?? "") === config.updater_public_key,
  "Tauri plugins.updater.pubkey must exactly match backend/release-config.json updater_public_key before signing updater artifacts.");
if (configOnly) {
  console.log(`Public release configuration: ${audit ? "AUDIT ONLY (blank fields permitted)" : "valid"}.`);
  process.exit(0);
}
if (!audit) {
  requireValue(process.env.ELECTRO_RELEASE_PIPELINE === "1",
    "Production releases must use scripts/build-desktop.ps1 so updater signatures include and verify the application version.");
}

requireValue(process.platform === "win32" && process.arch === "x64", "Windows release packaging requires an x64 Windows host.");
if (process.env.TAURI_ENV_TARGET_TRIPLE) requireValue(process.env.TAURI_ENV_TARGET_TRIPLE === triple, `Only ${triple} is supported.`);
requireValue(tauri.app.security.csp, "A production CSP is required.");
requireValue(tauri.bundle.windows.webviewInstallMode.type === "offlineInstaller", "Bundle the offline WebView2 installer for clean offline Windows installs.");
requireValue(tauri.bundle.publisher, "Installer publisher is required.");
requireValue(tauri.plugins?.updater?.requireSignedVersion === true && tauri.plugins?.updater?.allowDowngrades === false,
  "Updater metadata must require a signed version and forbid downgrades.");
requireValue(Array.isArray(tauri.bundle.targets) && tauri.bundle.targets.length === 1 && tauri.bundle.targets[0] === "msi",
  "Release installers must use MSI for transactional upgrade rollback; NSIS updates are not supported.");
const wix = tauri.bundle.windows.wix;
requireValue(wix?.upgradeCode === "1c690db3-5a3f-5ee0-8bbd-4a618666dfdb"
  && wix.template === "installer/main.wxs" && wix.enableElevatedUpdateTask === false
  && tauri.bundle.windows.allowDowngrades === false,
  "MSI requires the pinned upgradeCode/template, disabled elevated update task and forbidden downgrades.");
const wixTemplatePath = path.join(root, "src-tauri", wix.template);
requireValue(fs.existsSync(wixTemplatePath), "The pinned transactional WiX template is missing.");
const wixTemplate = fs.readFileSync(wixTemplatePath, "utf8");
const majorUpgrades = [...wixTemplate.matchAll(/<MajorUpgrade\b[^>]*\/>/g)].map((match) => match[0]);
requireValue(wixTemplate.includes("Pinned from tauri-cli-v2.11.4") && majorUpgrades.length === 2
  && majorUpgrades.every((tag) => /\bSchedule="afterInstallInitialize"/.test(tag) && !/\bIgnoreRemoveFailure="yes"/.test(tag)),
  "WiX MajorUpgrade must keep old-product removal inside the afterInstallInitialize rollback transaction.");
requireValue(/<Condition\b[^>]*>\s*NOT RollbackDisabled\s*<\/Condition>/.test(wixTemplate),
  "MSI must refuse installation when Windows Installer rollback is disabled.");
const nsisProperties = ["LEGACY_NSIS_MACHINE", "LEGACY_NSIS_USER", "LEGACY_NSIS_AUDIT_MACHINE", "LEGACY_NSIS_AUDIT_USER"];
for (const property of nsisProperties) {
  const propertyBlock = wixTemplate.match(new RegExp(`<Property\\b[^>]*Id="${property}"[^>]*>[\\s\\S]*?<\\/Property>`))?.[0];
  const searches = [...(propertyBlock || "").matchAll(/<RegistrySearch\b[^>]*\/>/g)].map((match) => match[0]);
  const registryRoot = property.endsWith("MACHINE") ? "HKLM" : "HKCU";
  const product = property.includes("AUDIT") ? "ElectroShorts Audit" : "ElectroShorts";
  const key = `Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${product}`;
  requireValue(searches.length === 2 && ["yes", "no"].every((view) => searches.some((tag) =>
    tag.includes(`Root="${registryRoot}"`) && tag.includes(`Key="${key}"`)
    && tag.includes('Name="UninstallString"') && tag.includes(`Win64="${view}"`))),
    `MSI must detect legacy NSIS ${property} in both Windows registry views before installation.`);
}
requireValue(/<Condition\b[^>]*>\s*NOT \(LEGACY_NSIS_MACHINE OR LEGACY_NSIS_USER OR LEGACY_NSIS_AUDIT_MACHINE OR LEGACY_NSIS_AUDIT_USER\)\s*<\/Condition>/.test(wixTemplate),
  "MSI must refuse unmanaged NSIS migrations before modifying the existing installation.");
for (const dll of ["vcruntime140.dll", "vcruntime140_1.dll"]) {
  requireValue(tauri.bundle.resources?.[`binaries/runtime/${dll}`] === dll
    && !Object.hasOwn(tauri.bundle.resources, `binaries/electro-engine-${triple}/_internal/${dll}`),
    `The shell requires a distinct staged ${dll} resource beside its executable; duplicate engine source mappings can omit an installer destination.`);
}
requireValue(tauri.bundle.resources?.[`binaries/electro-engine-${triple}`] === `binaries/electro-engine-${triple}`,
  "The complete engine directory must remain mapped to its installed resource directory.");
if (!audit) {
  requireValue(tauri.bundle.createUpdaterArtifacts === true, "Production builds must create signed updater artifacts.");
  requireValue(process.env.TAURI_SIGNING_PRIVATE_KEY, "Set TAURI_SIGNING_PRIVATE_KEY in the release signing environment for signed updater artifacts.");
  if (!allowUnsignedAuthenticode) {
    requireValue(tauri.bundle.windows.certificateThumbprint || tauri.bundle.windows.signCommand,
      "Configure Windows Authenticode certificateThumbprint or signCommand before a production release.");
  }
}

function pe64(name) {
  const target = path.join(root, name);
  requireValue(fs.existsSync(target), `Required bundled resource missing: ${name}`);
  const descriptor = fs.openSync(target, "r");
  try {
    const header = Buffer.alloc(64);
    requireValue(fs.readSync(descriptor, header, 0, 64, 0) === 64 && header.toString("ascii", 0, 2) === "MZ", `Invalid Windows PE resource: ${name}`);
    const pe = Buffer.alloc(6);
    requireValue(fs.readSync(descriptor, pe, 0, 6, header.readUInt32LE(60)) === 6
      && pe.readUInt32LE(0) === 0x00004550 && pe.readUInt16LE(4) === 0x8664, `Bundled resource must be x64: ${name}`);
  } finally { fs.closeSync(descriptor); }
}
for (const tool of ["ffmpeg", "ffprobe"]) pe64(`src-tauri/binaries/${tool}-${triple}.exe`);
const engine = `src-tauri/binaries/electro-engine-${triple}`;
pe64(`${engine}/electro-engine-${triple}.exe`);
for (const dll of ["vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "msvcp140_1.dll", "concrt140.dll"]) pe64(`${engine}/_internal/${dll}`);
for (const dll of ["vcruntime140.dll", "vcruntime140_1.dll"]) {
  const staged = `src-tauri/binaries/runtime/${dll}`;
  pe64(staged);
  requireValue(fs.readFileSync(path.join(root, staged)).equals(fs.readFileSync(path.join(root, engine, "_internal", dll))),
    `Staged ${dll} does not match the bundled engine runtime; run node scripts/stage-runtime.mjs.`);
}
const pythonDlls = fs.readdirSync(path.join(root, engine, "_internal")).filter((name) => /^python3\d+\.dll$/i.test(name));
requireValue(pythonDlls.length === 1, "The bundled Python interpreter DLL is missing or ambiguous.");
pe64(`${engine}/_internal/${pythonDlls[0]}`);
requireValue(fs.readFileSync(path.join(root, engine, "_internal/release-config.json")).equals(configBytes), "Bundled release configuration is stale; rebuild the sidecar.");
const manifest = readJson(`${engine}/release-build.json`);
const sources = [];
function collect(directory) {
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    if (["tests", "__pycache__"].includes(entry.name)) continue;
    const name = path.join(directory, entry.name);
    if (entry.isDirectory()) collect(name);
    else if (entry.name.endsWith(".py")) sources.push(name);
  }
}
collect(path.join(root, "backend"));
const digest = crypto.createHash("sha256");
for (const source of sources.sort()) {
  digest.update(path.relative(path.join(root, "backend"), source).split(path.sep).join("/"));
  digest.update("\n"); digest.update(fs.readFileSync(source)); digest.update("\n");
}
requireValue(manifest.app_version === version && manifest.target === triple && manifest.source_sha256 === digest.digest("hex")
  && manifest.release_config_sha256 === bytesHash(configBytes), "Sidecar source/version manifest is stale; rebuild before packaging.");
console.log(`Release ${version} resources validated (${audit ? "AUDIT ONLY, unsigned" : "production signing required"}).`);

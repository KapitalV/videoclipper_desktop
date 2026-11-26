// Tauri CLI 2.11 omits version from its minisign trusted comment. Re-sign the
// final, already Authenticode-signed MSI and verify the runtime's trust contract.
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const requireValue = (condition, message) => { if (!condition) throw new Error(message); };

try {
  requireValue(process.platform === "win32" && process.arch === "x64", "Update signing requires the Windows x64 release worker.");
  requireValue(process.env.ELECTRO_AUDIT_BUILD !== "1", "Audit builds must not create production updater signatures.");
  requireValue(process.env.ELECTRO_RELEASE_PIPELINE === "1", "Use scripts/build-desktop.ps1 for production update signing.");
  requireValue(process.argv.length === 4 && process.argv[2] === "--bundle-dir", "Usage: node scripts/sign-updates.mjs --bundle-dir <MSI bundle directory>");
  requireValue(process.env.TAURI_SIGNING_PRIVATE_KEY, "TAURI_SIGNING_PRIVATE_KEY is required in the signing environment.");
  const version = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8")).version;
  const product = JSON.parse(fs.readFileSync(path.join(root, "src-tauri/tauri.conf.json"), "utf8")).productName;
  const publicKey = JSON.parse(fs.readFileSync(path.join(root, "backend/release-config.json"), "utf8")).updater_public_key;
  requireValue(typeof publicKey === "string" && publicKey.trim(), "The production updater public key must be configured before signing.");
  const bundleDir = path.resolve(process.argv[3]);
  const prefix = `${product}_${version}_x64_`;
  const artifacts = fs.readdirSync(bundleDir, { withFileTypes: true })
    .filter((entry) => entry.isFile() && entry.name.startsWith(prefix) && entry.name.endsWith(".msi"))
    .map((entry) => path.join(bundleDir, entry.name));
  requireValue(artifacts.length > 0, "No MSI artifacts for the current production product/version were found.");
  const target = path.join(root, "build", "update-signer");
  fs.mkdirSync(target, { recursive: true });
  // Only the public key is placed in a temporary file. Private key/password
  // remain inherited environment values and are never command arguments.
  const publicKeyPath = path.join(target, `public-key-${crypto.randomUUID()}.txt`);
  fs.writeFileSync(publicKeyPath, publicKey, { flag: "wx" });
  try {
    for (const artifact of artifacts) {
      const result = spawnSync("cargo", [
        "run", "--locked", "--release", "--manifest-path", path.join(root, "scripts/update-signer/Cargo.toml"),
        "--target", "x86_64-pc-windows-msvc", "--target-dir", target,
        "--", artifact, version, publicKeyPath,
      ], { cwd: root, env: process.env, stdio: "inherit", windowsHide: true });
      requireValue(!result.error && result.status === 0, "Version-bound MSI updater signing failed; do not distribute this build.");
    }
  } finally {
    fs.unlinkSync(publicKeyPath);
  }
  console.log(`Version-bound update signatures verified for ${artifacts.length} MSI artifact(s).`);
} catch (failure) {
  // Diagnostics above are fixed messages; never serialize inherited signing
  // environment values or child-process configuration.
  console.error(`Update artifact signing failed: ${failure.message}`);
  process.exitCode = 1;
}

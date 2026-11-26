// Generate Tauri v2 static update manifest (latest.json) pointing to the
// raw version-signed Windows x64 MSI hosted on GitHub Releases.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const MSI_COMPOUND_PREFIX = Buffer.from([0xd0, 0xcf, 0x11, 0xe0, 0xa1, 0xb1, 0x1a, 0xe1]);

function parseArgs(argv) {
  const options = {};
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (!arg.startsWith("--") || i + 1 >= argv.length) {
      throw new Error(
        "Usage: node scripts/generate-latest-json.mjs --bundle-dir <dir> [--repo <owner/repo>] [--tag <vX.Y.Z>] [--notes <text>] [--output <file>]",
      );
    }
    options[arg.slice(2)] = argv[++i];
  }
  return options;
}

function resolveGitHubRepo(explicitRepo, endpointUrl) {
  if (explicitRepo) {
    if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(explicitRepo)) {
      throw new Error(`Invalid GitHub repository slug: ${explicitRepo}`);
    }
    return explicitRepo;
  }
  const url = new URL(endpointUrl);
  const match = url.pathname.match(/^\/([^/]+\/[^/]+)\/releases\/(?:latest\/download|download\/[^/]+)\/[^/]+$/);
  if (url.hostname !== "github.com" || !match) {
    throw new Error("Could not infer GitHub <owner>/<repo> from updater_endpoint; pass --repo <owner>/<repo>.");
  }
  return match[1];
}

export function buildLatestManifest({
  bundleDir,
  repo,
  version,
  productName,
  tag = `v${version}`,
  notes = `${productName} v${version}`,
  pubDate = new Date().toISOString(),
}) {
  const resolvedDir = path.resolve(bundleDir);
  const prefix = `${productName}_${version}_x64_`;
  const msiFiles = fs.readdirSync(resolvedDir, { withFileTypes: true })
    .filter((entry) => entry.isFile() && entry.name.startsWith(prefix) && entry.name.endsWith(".msi"))
    .map((entry) => entry.name)
    .sort();
  if (msiFiles.length !== 1) {
    throw new Error(`Expected exactly 1 raw MSI for ${productName} ${version}, found ${msiFiles.length}.`);
  }

  const msiFilename = msiFiles[0];
  const msiPath = path.join(resolvedDir, msiFilename);
  const sigPath = `${msiPath}.sig`;
  if (!fs.existsSync(sigPath)) {
    throw new Error(`Missing version-signed updater signature: ${sigPath}`);
  }

  const fd = fs.openSync(msiPath, "r");
  try {
    const header = Buffer.alloc(8);
    if (fs.readSync(fd, header, 0, 8, 0) !== 8 || !header.equals(MSI_COMPOUND_PREFIX)) {
      throw new Error(`Update artifact is not a raw MSI installer: ${msiFilename}`);
    }
  } finally {
    fs.closeSync(fd);
  }

  const signature = fs.readFileSync(sigPath, "utf8").trim();
  if (!signature || !/^[A-Za-z0-9+/]+={0,2}$/.test(signature)) {
    throw new Error(`Updater signature file must contain canonical base64 data: ${sigPath}`);
  }

  const downloadUrl = `https://github.com/${repo}/releases/download/${encodeURIComponent(tag)}/${encodeURIComponent(msiFilename)}`;
  const targetEntry = { signature, url: downloadUrl };
  return {
    version,
    notes,
    pub_date: pubDate,
    platforms: {
      "windows-x86_64-msi": targetEntry,
      "windows-x86_64": targetEntry,
    },
  };
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  try {
    const options = parseArgs(process.argv.slice(2));
    if (!options["bundle-dir"]) {
      throw new Error("--bundle-dir is required.");
    }
    const version = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8")).version;
    const productName = JSON.parse(fs.readFileSync(path.join(root, "src-tauri/tauri.conf.json"), "utf8")).productName;
    const releaseConfig = JSON.parse(fs.readFileSync(path.join(root, "backend/release-config.json"), "utf8"));
    const repo = resolveGitHubRepo(options.repo, releaseConfig.updater_endpoint);
    const manifest = buildLatestManifest({
      bundleDir: options["bundle-dir"],
      repo,
      version,
      productName,
      tag: options.tag || `v${version}`,
      notes: options.notes || `${productName} v${version}`,
    });
    const outputPath = path.resolve(options.output || path.join(options["bundle-dir"], "latest.json"));
    fs.writeFileSync(outputPath, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
    console.log(`Generated updater manifest ${outputPath} for ${repo} (${manifest.version}).`);
  } catch (failure) {
    console.error(`Failed to generate latest.json: ${failure.message}`);
    process.exitCode = 1;
  }
}

// Render the shared SVG with the installed Tauri CLI, then keep the desktop
// assets. Intermediate platform icons stay in the ignored build directory.
// Run from any directory: node scripts/generate_icon.mjs
import { copyFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const source = join(root, "frontend", "public", "logo.svg");
const generated = join(root, "build", "brand-icons");
const destination = join(root, "src-tauri", "icons");
const cli = join(root, "node_modules", "@tauri-apps", "cli", "tauri.js");

mkdirSync(generated, { recursive: true });
const result = spawnSync(process.execPath, [cli, "icon", source, "--output", generated], {
  cwd: root,
  stdio: "inherit",
});
if (result.error) throw result.error;
if (result.status !== 0) process.exit(result.status ?? 1);

mkdirSync(destination, { recursive: true });
for (const name of ["icon.ico", "icon.png"]) {
  const target = join(destination, name);
  copyFileSync(join(generated, name), target);
  console.log(`Updated ${target}`);
}

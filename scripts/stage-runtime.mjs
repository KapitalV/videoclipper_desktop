// Keep the desktop DLL resources distinct from their engine source paths.
// The NSIS resource map deduplicates sources, so mapping the same engine DLL
// twice can omit one destination even though a build directory has both.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const source = path.join(root, "src-tauri/binaries/electro-engine-x86_64-pc-windows-msvc/_internal");
const destination = path.join(root, "src-tauri/binaries/runtime");
const dlls = ["vcruntime140.dll", "vcruntime140_1.dll"];
const copies = dlls.map((name) => {
  const filename = path.join(source, name);
  if (!fs.existsSync(filename)) throw new Error(`Required desktop runtime source missing: ${name}. Rebuild the sidecar.`);
  const bytes = fs.readFileSync(filename);
  if (bytes.length < 64 || bytes.toString("ascii", 0, 2) !== "MZ") throw new Error(`Invalid desktop runtime PE: ${name}`);
  const offset = bytes.readUInt32LE(60);
  if (offset > bytes.length - 6 || bytes.readUInt32LE(offset) !== 0x00004550 || bytes.readUInt16LE(offset + 4) !== 0x8664) {
    throw new Error(`Desktop runtime must be a Windows x64 PE: ${name}`);
  }
  return { name, bytes };
});
fs.mkdirSync(destination, { recursive: true });
for (const { name, bytes } of copies) {
  const target = path.join(destination, name);
  if (fs.existsSync(target) && fs.readFileSync(target).equals(bytes)) continue;
  const temporary = `${target}.${process.pid}.tmp`;
  try {
    fs.writeFileSync(temporary, bytes);
    fs.renameSync(temporary, target);
    if (!fs.readFileSync(target).equals(bytes)) throw new Error(`Desktop runtime staging mismatch: ${name}`);
  } finally {
    if (fs.existsSync(temporary)) fs.unlinkSync(temporary);
  }
}
console.log("Staged two Windows x64 desktop runtime DLLs from the bundled engine.");

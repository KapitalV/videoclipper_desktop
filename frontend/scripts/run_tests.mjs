import { build } from "esbuild";
import { mkdir, mkdtemp } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const root = fileURLToPath(new URL("../", import.meta.url));
const outputRoot = path.resolve(root, "../build/frontend-tests");
await mkdir(outputRoot, { recursive: true });
const output = await mkdtemp(path.join(outputRoot, "run-"));
const testFile = path.join(output, "reliability.test.cjs");
// Use the esbuild tool already installed with Vite; no browser or new test framework.
await build({
  entryPoints: [path.join(root, "tests/reliability.test.tsx")],
  outfile: testFile,
  bundle: true,
  platform: "node",
  format: "cjs",
  jsx: "automatic",
  define: { "import.meta.env.DEV": "true", "import.meta.env.VITE_ELECTRO_DEV_SERIAL": '"0"', "import.meta.env.BASE_URL": '"/"' },
  logLevel: "warning",
});
const result = spawnSync(process.execPath, ["--test", testFile], { stdio: "inherit" });
process.exitCode = result.status ?? 1;
const studioTestFile = path.join(output, "slide-focus-captions.test.cjs");
await build({
  entryPoints: [path.join(root, "tests/slide-focus-captions.test.tsx")],
  outfile: studioTestFile,
  bundle: true,
  platform: "node",
  format: "cjs",
  jsx: "automatic",
  define: { "import.meta.env.DEV": "true", "import.meta.env.VITE_ELECTRO_DEV_SERIAL": '"0"', "import.meta.env.BASE_URL": '"/"' },
  logLevel: "warning",
});
const studioResult = spawnSync(process.execPath, ["--test", studioTestFile], { stdio: "inherit" });
if (studioResult.status !== 0) process.exitCode = studioResult.status ?? 1;
if (process.exitCode === 0) {
  for (const scenario of [
    { name: "dev-serial-on", dev: true, flag: "1", expected: true },
    { name: "dev-serial-off", dev: true, flag: "0", expected: false },
    { name: "production-serial-on", dev: false, flag: "1", expected: false },
    { name: "production-serial-off", dev: false, flag: "0", expected: false },
  ]) {
    const scenarioFile = path.join(output, `${scenario.name}.cjs`);
    await build({
      entryPoints: [path.join(root, "tests/dev-serial.test.tsx")],
      outfile: scenarioFile,
      bundle: true,
      platform: "node",
      format: "cjs",
      jsx: "automatic",
      define: {
        "import.meta.env.DEV": String(scenario.dev),
        "import.meta.env.VITE_ELECTRO_DEV_SERIAL": JSON.stringify(scenario.flag),
        "import.meta.env.BASE_URL": '"/"',
        EXPECTED_DEV_SERIAL: String(scenario.expected),
      },
      logLevel: "warning",
    });
    const scenarioResult = spawnSync(process.execPath, ["--test", scenarioFile], { stdio: "inherit" });
    if (scenarioResult.status !== 0) { process.exitCode = scenarioResult.status ?? 1; break; }
  }
}

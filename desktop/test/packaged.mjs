// Opens the app that `npm run dist` packaged into release/, and checks that
// it starts on the Python inside it rather than on one from this machine.
// It then saves pictures of the window, in the light theme and the dark,
// to release/screenshots: the page itself, and on a Mac the whole window
// with its title bar buttons (when macOS allows the screen to be recorded).
//
//   npm run dist && node test/packaged.mjs

import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { _electron as electron } from "playwright-core";

const desktop = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const release = path.join(desktop, "release");
const shots = path.join(release, "screenshots");
const name = `${process.platform === "darwin" ? "mac" : process.platform}-${process.arch}`;

const executable = findApp();
const home = mkdtempSync(path.join(os.tmpdir(), "kioku-packaged-"));
const env = { ...process.env, KIOKU_DESKTOP_DATA: home };
delete env.KIOKU_PYTHON;
delete env.KIOKU_DEVICE_NAME;

const started = Date.now();
const app = await electron.launch({
  executablePath: executable,
  args: process.platform === "linux" ? ["--no-sandbox"] : [],
  env,
  timeout: 60_000,
});
try {
  const win = await app.firstWindow();
  await win.waitForURL(/^kioku:\/\/app\//, { timeout: 90_000 });
  await win.locator(".topbar").waitFor();
  console.log(`${path.relative(desktop, executable)} opened in ${Date.now() - started} ms.`);

  const about = await app.evaluate(({ app }) => ({
    packaged: app.isPackaged,
    version: app.getVersion(),
    resources: process.resourcesPath,
  }));
  if (!about.packaged) throw new Error("The app does not know that it is packaged.");
  const log = readFileSync(path.join(home, "logs", "backend.log"), "utf8");
  const python = /starting (.+)/.exec(log)?.[1] ?? "(not in the log)";
  if (!python.startsWith(path.join(about.resources, "python") + path.sep)) {
    throw new Error(`The backend ran on ${python}, not on the app's own Python.`);
  }
  const status = await win.evaluate(async () => (await fetch("/api/sync/status")).json());
  console.log(`Kioku ${about.version}, with its backend on ${path.relative(about.resources, python)}.`);
  console.log(`It calls this computer "${status.device}" and is ${status.state}.`);

  mkdirSync(shots, { recursive: true });
  for (const theme of ["light", "dark"]) {
    await win.evaluate((theme) => localStorage.setItem("kioku.theme", theme), theme);
    await win.reload();
    await win.locator(".topbar").waitFor();
    await win.waitForTimeout(500);
    await win.screenshot({ path: path.join(shots, `${name}-${theme}-page.png`) });
    if (process.platform === "darwin") await captureWindow(`${name}-${theme}-window.png`);
  }
  console.log(`Pictures of the window are in ${path.relative(desktop, shots)}.`);
} finally {
  await app.close();
}

/** The packaged app's executable, wherever electron-builder put it for this platform. */
function findApp() {
  const candidates =
    process.platform === "darwin"
      ? ["mac-arm64", "mac", "mac-universal"].map((dir) => path.join(release, dir, "Kioku.app", "Contents", "MacOS", "Kioku"))
      : [path.join(release, "linux-unpacked", "kioku"), path.join(release, "linux-arm64-unpacked", "kioku")];
  const found = candidates.find((candidate) => existsSync(candidate));
  if (!found) throw new Error(`There is no packaged app in ${release}: run npm run dist first.`);
  return found;
}

/** The whole window, as macOS draws it: screencapture needs permission to record the screen. */
async function captureWindow(file) {
  const source = await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].getMediaSourceId());
  const windowId = source.split(":")[1];
  try {
    execFileSync("screencapture", ["-x", "-o", `-l${windowId}`, path.join(shots, file)], { stdio: "pipe", timeout: 15_000 });
  } catch (error) {
    console.log(`screencapture could not record the window: ${String(error.stderr || error.message).trim()}`);
  }
}

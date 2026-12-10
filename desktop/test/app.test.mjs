// The desktop app from the outside: a real Kioku server, and the app
// launched against it, driven through its window and menus.
//
// Run with `npm test` (on Linux without a display, under xvfb-run). The
// backend runs on KIOKU_PYTHON, or on the repository's .venv by default,
// and serves the frontend as last built into backend/kioku/static.

import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomBytes, scryptSync } from "node:crypto";
import { existsSync, mkdtempSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { _electron as electron } from "playwright-core";

const require = createRequire(import.meta.url);
const desktop = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repo = path.resolve(desktop, "..");
const python =
  process.env.KIOKU_PYTHON ?? path.join(repo, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const PASSWORD = "open sesame";

// The server's and the app's folders, left behind for a look after a failure.
const scratch = mkdtempSync(path.join(tmpdir(), "kioku-desktop-test-"));
const home = path.join(scratch, "app");
let server;
let app;
let win;

before(async () => {
  assert.ok(existsSync(path.join(desktop, "dist", "main.js")), "Build the app first (npm run build).");
  server = await startServer(path.join(scratch, "server"));
  ({ app, win } = await launch());
});

after(async () => {
  await app?.close().catch(() => {});
  await server?.stop();
});

test("a new collection invites you to sign in", async () => {
  // On a Mac the app speaks of "this Mac".
  const here = process.platform === "darwin" ? "this Mac" : "this computer";
  await win.getByRole("heading", { name: `Bring your collection to ${here}` }).waitFor();
  const sync = win.locator(".sync-btn");
  assert.equal(await sync.getAttribute("aria-label"), "Not syncing. Sync options");
});

test("signing in brings the server's collection", async () => {
  const welcome = win.locator(".welcome");
  await welcome.getByLabel("Server").fill(server.url);
  await welcome.getByLabel("Password").fill(PASSWORD);
  await welcome.getByRole("button", { name: "Sign in" }).click();

  const { decks } = await server.api("/api/decks");
  assert.ok(decks.length > 0, "the server should have demo decks");
  for (const deck of decks) await win.locator(".deck-table").getByText(deck.name, { exact: true }).first().waitFor();
  await win.locator(".welcome").waitFor({ state: "detached" });
  await win.locator(".sync-btn.tone-ok").waitFor();

  const devices = await server.api("/api/sync/devices");
  assert.deepEqual(
    devices.devices.map((d) => d.name),
    ["Test Mac"],
  );
  assert.match(devices.devices[0].client, /^Kioku /);
});

test("notes added here reach the server", async () => {
  await addNote(win, "Added on the desktop", "It syncs");
  await menu("File", "Sync Now");
  await until(async () => (await server.search("Added on the desktop")) === 1);
});

test("notes added on the server come down", async () => {
  const [{ id: notetypeId }] = await server.api("/api/notetypes");
  const { decks } = await server.api("/api/decks");
  await server.api("/api/notes", { notetypeId, deckId: decks[0].id, fields: ["Added on the server", "It syncs too"], tags: [] });
  await menu("File", "Sync Now");
  await until(async () => (await search(win, "Added on the server")) === 1);
});

test("images go through the app's own protocol, and on to the server", async () => {
  const uploaded = await win.evaluate(async () => {
    // A one-pixel PNG.
    const png = Uint8Array.from(
      atob("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="),
      (c) => c.charCodeAt(0),
    );
    const body = new FormData();
    body.append("file", new File([png], "dot.png", { type: "image/png" }));
    const saved = await (await fetch("/api/media", { method: "POST", body })).json();
    const back = await fetch(`/api/media/${encodeURIComponent(saved.filename)}`);
    return { ...saved, status: back.status, size: (await back.arrayBuffer()).byteLength };
  });
  assert.equal(uploaded.isImage, true);
  assert.equal(uploaded.status, 200);
  assert.equal(uploaded.size, uploaded.bytes);

  await addNote(win, `<img src="${uploaded.filename}">`, "A picture");
  await menu("File", "Sync Now");
  await until(async () => (await fetch(`${server.url}/api/media/${encodeURIComponent(uploaded.filename)}`)).status === 200);
});

test("the menus move around the app", async () => {
  await menu("Go", "Browse");
  await win.waitForURL("kioku://app/browse");
  await menu("File", "New Note");
  await win.waitForURL("kioku://app/add");
  await menu("Go", "Decks");
  await win.waitForURL("kioku://app/");
});

test("quitting syncs what is left, and the app remembers its theme", async () => {
  // Light, then dark.
  await win.getByRole("button", { name: "Change theme" }).click();
  await win.getByRole("button", { name: "Change theme" }).click();
  assert.equal(await app.evaluate(({ nativeTheme }) => nativeTheme.themeSource), "dark");

  await addNote(win, "Added just before quitting", "Synced on the way out");
  await app.close();
  assert.equal(await server.search("Added just before quitting"), 1);
  const saved = JSON.parse(readFileSync(path.join(home, "window-state.json"), "utf8"));
  assert.equal(saved.theme, "dark");

  ({ app, win } = await launch());
  assert.equal(await win.evaluate(() => document.documentElement.dataset.theme), "dark");
  assert.equal(await app.evaluate(({ nativeTheme }) => nativeTheme.themeSource), "dark");
  assert.equal(await search(win, "Added just before quitting"), 1);
});

test("while the server is away the app works on, and catches up later", async () => {
  const { url } = server;
  await server.stop();
  await addNote(win, "Added while offline", "Waits for the server");
  await menu("File", "Sync Now");
  await win.locator(".sync-btn[aria-label^='Offline']").waitFor();

  server = await startServer(path.join(scratch, "server"), Number(new URL(url).port));
  await menu("File", "Sync Now");
  await until(async () => (await server.search("Added while offline")) === 1);
  await win.locator(".sync-btn.tone-ok").waitFor();
});

/* ------------------------------- helpers ------------------------------- */

async function launch() {
  const launched = await electron.launch({
    executablePath: require("electron"),
    // Chromium's sandbox needs privileges a CI container may not have.
    args: [...(process.platform === "linux" ? ["--no-sandbox"] : []), desktop],
    env: { ...process.env, KIOKU_DESKTOP_DATA: home, KIOKU_DEVICE_NAME: "Test Mac", KIOKU_PYTHON: python },
    timeout: 60_000,
  });
  const page = await launched.firstWindow();
  await page.waitForURL(/^kioku:\/\/app\//, { timeout: 90_000 });
  await page.locator(".topbar").waitFor();
  return { app: launched, win: page };
}

/** Click a menu item, as if from the menu bar. */
async function menu(top, label) {
  await app.evaluate(
    ({ BrowserWindow, Menu }, [top, label]) => {
      const item = Menu.getApplicationMenu()
        .items.find((i) => i.label === top)
        .submenu.items.find((i) => i.label === label);
      item.click(undefined, BrowserWindow.getAllWindows()[0]);
    },
    [top, label],
  );
}

async function addNote(page, front, back) {
  await page.evaluate(
    async ([front, back]) => {
      const call = async (url, body) => {
        const response = await fetch(url, body && { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
        if (!response.ok) throw new Error(`${url}: ${response.status}`);
        return response.json();
      };
      const [{ id: notetypeId }] = await call("/api/notetypes");
      const { decks } = await call("/api/decks");
      await call("/api/notes", { notetypeId, deckId: decks[0].id, fields: [front, back], tags: [] });
    },
    [front, back],
  );
}

async function search(page, text) {
  return page.evaluate(async (text) => (await (await fetch(`/api/search?text=${encodeURIComponent(text)}`)).json()).total, text);
}

async function until(check, timeout = 30_000) {
  const end = Date.now() + timeout;
  for (;;) {
    if (await check().catch(() => false)) return;
    if (Date.now() > end) throw new Error(`Gave up waiting for ${check}`);
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
}

/** A Kioku server, as one would run it, with a password. */
async function startServer(dir, port) {
  port ??= await freePort();
  const salt = randomBytes(16).toString("hex");
  const digest = scryptSync(PASSWORD, Buffer.from(salt, "hex"), 64, { N: 2 ** 14, r: 8, p: 1 }).toString("hex");
  const env = { ...process.env, KIOKU_PASSWORD_HASH: `scrypt$16384$8$1$${salt}$${digest}` };
  for (const name of ["KIOKU_DEVICE", "KIOKU_NO_DEMO", "KIOKU_COLLECTION", "KIOKU_AUTH_DB"]) delete env[name];
  const child = spawn(python, ["-I", "-m", "kioku", "--collection", path.join(dir, "collection.anki2"), "--port", String(port)], {
    env,
    stdio: ["ignore", "ignore", "pipe"],
  });
  const exited = new Promise((resolve) => child.once("exit", resolve));
  let log = "";
  child.stderr.on("data", (chunk) => (log += chunk));
  const url = `http://127.0.0.1:${port}`;
  // Requests from this computer need no sign-in (see kioku.auth).
  const api = async (pathname, body) => {
    const response = await fetch(url + pathname, body && { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    if (!response.ok) throw new Error(`${pathname}: ${response.status} ${await response.text()}`);
    return response.json();
  };
  await until(async () => (await fetch(`${url}/api/sync/status`)).ok, 60_000).catch((err) => {
    child.kill();
    throw new Error(`The server didn't start: ${err.message}\n${log}`);
  });
  return {
    url,
    api,
    search: async (text) => (await api(`/api/search?text=${encodeURIComponent(text)}`)).total,
    stop: () => {
      child.kill();
      return exited;
    },
  };
}

function freePort() {
  return new Promise((resolve, reject) => {
    const probe = createServer();
    probe.on("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

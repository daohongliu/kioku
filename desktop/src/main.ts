import {
  app,
  BrowserWindow,
  clipboard,
  ContextMenuParams,
  dialog,
  ipcMain,
  IpcMainEvent,
  Menu,
  MenuItemConstructorOptions,
  nativeTheme,
  net,
  powerMonitor,
  protocol,
  session,
  shell,
  WebContents,
} from "electron";
import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { Backend, BackendError } from "./backend";
import { buildDockMenu, buildMenu, MenuActions, openExternal } from "./menu";
import { AppState, Theme } from "./state";

/*
 * The Kioku desktop app.
 *
 * Electron supplies the window, and Python the rest: the app starts Kioku's
 * backend on a collection of its own (see backend.ts) and shows the same
 * web app as the server. Pages load from kioku://app/, which this process
 * answers by passing each request to the backend with the launch's token.
 * The page therefore has one origin from launch to launch, whatever port
 * the backend gets, so what it keeps in local storage (the theme, the
 * editor's mode) stays put; and no other program can talk to the backend.
 */

const SCHEME = "kioku";
const ORIGIN = `${SCHEME}://app`;
const isMac = process.platform === "darwin";
const BACKGROUND = { light: "#f7f4ee", dark: "#1c1b18" };
const LOADING_PAGE = path.join(__dirname, "..", "assets", "loading.html");

// A home of its own, for tests or a second copy of the app.
if (process.env.KIOKU_DESKTOP_DATA) {
  const home = path.resolve(process.env.KIOKU_DESKTOP_DATA);
  app.setPath("userData", home);
  app.setAppLogsPath(path.join(home, "logs"));
}

protocol.registerSchemesAsPrivileged([
  { scheme: SCHEME, privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true, codeCache: true } },
]);

if (!app.requestSingleInstanceLock()) {
  // Kioku is already open: it brings its window forward (see "second-instance").
  app.quit();
} else {
  main();
}

function main() {
  const state = new AppState(path.join(app.getPath("userData"), "window-state.json"));
  const dataDir = path.join(app.getPath("userData"), "Collection");
  const logFile = path.join(app.getPath("logs"), "backend.log");

  /* ---------------------------- the backend ---------------------------- */

  let backend: Backend | null = null;
  // Requests wait on this while the backend starts or restarts.
  let backendReady: Promise<Backend | null> = Promise.resolve(null);
  let quitting = false;
  let quitStage: "running" | "finishing" | "done" = "running";
  let shuttingDown = false;

  function startBackend(): Promise<Backend | null> {
    backendReady = (async () => {
      for (;;) {
        const candidate = new Backend({ python: findPython(), dataDir, logFile, deviceName: deviceName() });
        try {
          await candidate.start();
          candidate.on("exit", (error) => void backendStopped(candidate, error));
          backend = candidate;
          return candidate;
        } catch (err) {
          if (quitting) return null;
          const error = err instanceof BackendError ? err : new BackendError(String(err), candidate.tail());
          if ((await failure("Kioku couldn't open your collection.", error, "Try Again")) === "quit") {
            app.quit();
            return null;
          }
        }
      }
    })();
    return backendReady;
  }

  async function backendStopped(stopped: Backend, error: BackendError) {
    if (stopped !== backend || quitting) return;
    backend = null;
    let settle!: (b: Backend | null) => void;
    backendReady = new Promise((resolve) => (settle = resolve));
    if ((await failure("Kioku stopped working.", error, "Restart")) === "quit") {
      settle(null);
      app.quit();
      return;
    }
    settle(await startBackend());
    for (const win of BrowserWindow.getAllWindows()) if (isApp(win.webContents.getURL())) win.reload();
  }

  async function failure(message: string, error: BackendError, retry: string): Promise<"retry" | "quit"> {
    for (;;) {
      const log = error.log.split("\n").slice(-12).join("\n");
      const options: Electron.MessageBoxOptions = {
        type: "error",
        message,
        detail: log ? `${error.message}\n\n${log}` : error.message,
        buttons: [retry, "Show Log", "Quit"],
        defaultId: 0,
        cancelId: 2,
        noLink: true,
      };
      // On a Mac, a sheet on the window it concerns.
      const win = BrowserWindow.getFocusedWindow() ?? BrowserWindow.getAllWindows()[0];
      const { response } = await (win ? dialog.showMessageBox(win, options) : dialog.showMessageBox(options));
      if (response === 1) {
        shell.showItemInFolder(logFile);
        continue;
      }
      return response === 0 ? "retry" : "quit";
    }
  }

  /** Ask the backend to sync, for reasons it weighs itself (see kioku.sync.client). */
  function syncNow(reason: string, wait = 0) {
    const timeout = (wait + 5) * 1000;
    return backend
      ?.fetch("/api/sync/now", { method: "POST", body: JSON.stringify({ reason, wait }) }, timeout)
      .catch(() => undefined);
  }

  async function serve(request: Request): Promise<Response> {
    const url = new URL(request.url);
    if (url.host !== "app") return new Response("Not found", { status: 404 });
    const b = quitting ? null : await backendReady;
    if (!b) return new Response("Kioku is not running.", { status: 503 });
    const headers = new Headers(request.headers);
    // Requests made with CORS (scripts and styles marked crossorigin) carry
    // an Origin header, which would make the network stack check the
    // backend's answer for CORS headers. The page and the backend are one
    // app, so it goes.
    headers.delete("origin");
    headers.set("X-Kioku-Token", b.token);
    const init: RequestInit & { duplex?: "half" } = { method: request.method, headers };
    if (request.body) {
      init.body = request.body;
      init.duplex = "half";
    }
    try {
      return await net.fetch(b.url + url.pathname + url.search, init);
    } catch {
      return new Response("Kioku's backend is not answering.", { status: 502 });
    }
  }

  /* ----------------------------- windows ------------------------------ */

  const isApp = (url: string) => url.startsWith(`${ORIGIN}/`);
  let rememberedAtQuit = false;

  function createWindow(route = "/"): BrowserWindow {
    const from = BrowserWindow.getFocusedWindow();
    const placed = state.windowBounds();
    const bounds = from ? cascade(from) : placed.bounds;
    const win = new BrowserWindow({
      width: 1180,
      height: 820,
      ...bounds,
      minWidth: 720,
      minHeight: 520,
      show: false,
      title: "Kioku",
      backgroundColor: BACKGROUND[nativeTheme.shouldUseDarkColors ? "dark" : "light"],
      ...(isMac ? { titleBarStyle: "hiddenInset" as const, trafficLightPosition: { x: 20, y: 20 } } : {}),
      webPreferences: {
        preload: path.join(__dirname, "preload.js"),
        contextIsolation: true,
        sandbox: true,
        nodeIntegration: false,
        spellcheck: true,
        additionalArguments: [`--kioku-version=${app.getVersion()}`],
      },
    });
    if (!from && placed.maximized) win.maximize();
    win.once("ready-to-show", () => win.show());

    const fullScreen = () => win.webContents.send("kioku:fullscreen", win.isFullScreen());
    win.on("enter-full-screen", fullScreen);
    win.on("leave-full-screen", fullScreen);
    win.webContents.on("did-finish-load", fullScreen);
    win.on("close", () => {
      if (!rememberedAtQuit) state.rememberWindow(win);
    });
    // A page that crashes comes back, unless it keeps crashing.
    let crashed = 0;
    win.webContents.on("render-process-gone", (_event, details) => {
      if (details.reason === "clean-exit" || Date.now() - crashed < 10_000) return;
      crashed = Date.now();
      win.reload();
    });

    void open(win, route);
    return win;
  }

  async function open(win: BrowserWindow, route: string) {
    // A plain page with the Kioku mark, while the backend starts.
    if (!backend) win.loadFile(LOADING_PAGE).catch(() => {});
    const b = await backendReady;
    if (b && !win.isDestroyed()) win.loadURL(ORIGIN + route).catch(() => {});
  }

  function cascade(from: BrowserWindow) {
    const b = from.getNormalBounds();
    return { x: b.x + 24, y: b.y + 24, width: b.width, height: b.height };
  }

  /** Send a command to a window's page once the app has loaded there. */
  function send(win: BrowserWindow, command: string) {
    if (win.isDestroyed()) return;
    const contents = win.webContents;
    if (isApp(contents.getURL()) && !contents.isLoading()) contents.send("kioku:command", command);
    else contents.once("did-finish-load", () => send(win, command));
  }

  const actions: MenuActions = {
    command(command) {
      const win = BrowserWindow.getFocusedWindow() ?? BrowserWindow.getAllWindows()[0];
      if (win) {
        if (win.isMinimized()) win.restore();
        win.show();
        send(win, command);
      } else if (command.startsWith("go:")) {
        createWindow(command.slice(3));
      } else if (command === "sync") {
        void syncNow("manual");
      } else {
        send(createWindow(), command);
      }
    },
    newWindow: () => void createWindow(),
    showCollection: () => shell.showItemInFolder(path.join(dataDir, "collection.anki2")),
    showLog: () => shell.showItemInFolder(logFile),
  };

  function applyTheme(theme: Theme) {
    nativeTheme.themeSource = theme === "auto" ? "system" : theme;
    const color = BACKGROUND[nativeTheme.shouldUseDarkColors ? "dark" : "light"];
    for (const win of BrowserWindow.getAllWindows()) win.setBackgroundColor(color);
  }

  /* ------------------------- the page's bridge ------------------------- */

  const fromApp = (event: IpcMainEvent) => isApp(event.senderFrame?.url ?? "");

  ipcMain.on("kioku:show-item", (event, target: unknown) => {
    if (!fromApp(event) || typeof target !== "string") return;
    // Only what lies in the app's own folder.
    const resolved = path.resolve(target);
    if (resolved === dataDir || resolved.startsWith(dataDir + path.sep)) shell.showItemInFolder(resolved);
  });

  ipcMain.on("kioku:badge", (event, text: unknown) => {
    if (!fromApp(event) || typeof text !== "string") return;
    if (isMac) app.dock?.setBadge(text.slice(0, 8));
    else app.setBadgeCount(Number.parseInt(text, 10) || 0);
  });

  ipcMain.on("kioku:theme", (event, theme: unknown) => {
    if (!fromApp(event) || (theme !== "auto" && theme !== "light" && theme !== "dark")) return;
    state.theme = theme;
    applyTheme(theme);
  });

  /* ------------------------------ the app ----------------------------- */

  app.on("second-instance", () => {
    const win = BrowserWindow.getAllWindows()[0];
    if (!win) return void createWindow();
    if (win.isMinimized()) win.restore();
    win.show();
    win.focus();
  });

  app.on("web-contents-created", (_event, contents) => {
    // Pages stay on kioku://app; links elsewhere open in the browser.
    contents.on("will-navigate", (event, url) => {
      if (isApp(url)) return;
      event.preventDefault();
      openExternal(url);
    });
    contents.setWindowOpenHandler(({ url }) => {
      if (isApp(url)) createWindow(url.slice(ORIGIN.length));
      else openExternal(url);
      return { action: "deny" };
    });
    contents.on("will-attach-webview", (event) => event.preventDefault());
    contents.on("context-menu", (_e, params) => contextMenu(contents, params));
  });

  app.setAboutPanelOptions({
    applicationName: "Kioku",
    applicationVersion: app.getVersion(),
    credits: "Flashcards with Anki's scheduler, in step with your Kioku server.",
  });

  app.whenReady().then(() => {
    applyTheme(state.theme);
    protocol.handle(SCHEME, serve);
    session.defaultSession.setPermissionRequestHandler((_contents, permission, callback, details) => {
      callback(isApp(details.requestingUrl) && (permission === "clipboard-sanitized-write" || permission === "fullscreen"));
    });
    Menu.setApplicationMenu(buildMenu(actions));
    if (isMac) app.dock?.setMenu(buildDockMenu(actions));

    void startBackend();
    createWindow();

    powerMonitor.on("resume", () => void syncNow("resume"));
    // At shutdown or logout there is no time to sync: the backend closes
    // the collection when the app goes, and syncs on the next launch.
    powerMonitor.on("shutdown", () => {
      shuttingDown = true;
    });
  });

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });

  app.on("window-all-closed", () => {
    // A Mac app stays open without windows; elsewhere closing the last one quits.
    if (!isMac) app.quit();
  });

  // Quitting syncs what is left to sync, after the windows have gone.
  app.on("before-quit", (event) => {
    if (!rememberedAtQuit) {
      const win = BrowserWindow.getFocusedWindow() ?? BrowserWindow.getAllWindows()[0];
      if (win) state.rememberWindow(win);
      rememberedAtQuit = true;
    }
    quitting = true;
    if (quitStage === "done" || shuttingDown) return;
    event.preventDefault();
    if (quitStage === "finishing") return;
    quitStage = "finishing";
    for (const win of BrowserWindow.getAllWindows()) win.hide();
    void (async () => {
      const last = backend;
      backend = null;
      if (last) {
        await syncWith(last);
        await last.stop();
      }
      quitStage = "done";
      app.quit();
    })();
  });

  async function syncWith(last: Backend) {
    try {
      await last.fetch("/api/sync/now", { method: "POST", body: JSON.stringify({ reason: "quit", wait: 30 }) }, 35_000);
    } catch {
      /* offline, or the backend has gone */
    }
  }
}

/* ------------------------------ helpers ------------------------------ */

/** The Python that runs the backend. */
function findPython(): string {
  if (process.env.KIOKU_PYTHON) return process.env.KIOKU_PYTHON;
  const bundled = process.platform === "win32" ? "python.exe" : path.join("bin", "python3");
  if (app.isPackaged) return path.join(process.resourcesPath, "python", bundled);
  // In development: the repository's virtualenv, else a Python from `npm run bundle-python`.
  const venv = path.join(__dirname, "..", "..", ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
  for (const candidate of [venv, path.join(__dirname, "..", "python", bundled)]) if (existsSync(candidate)) return candidate;
  return "python3";
}

/** What to call this computer on the server's list of devices: on a Mac, the name set in System Settings. */
function deviceName(): string {
  if (process.env.KIOKU_DEVICE_NAME) return process.env.KIOKU_DEVICE_NAME;
  if (isMac) {
    try {
      const name = execFileSync("/usr/sbin/scutil", ["--get", "ComputerName"], { encoding: "utf8", timeout: 2000 }).trim();
      if (name) return name;
    } catch {
      /* fall back to the host name */
    }
  }
  return os.hostname().replace(/\.local$/, "") || "Kioku desktop";
}

/** Right-clicking: spelling, links, images and the clipboard. */
function contextMenu(contents: WebContents, params: ContextMenuParams) {
  const groups: MenuItemConstructorOptions[][] = [];
  if (params.misspelledWord) {
    const guesses = params.dictionarySuggestions.slice(0, 5);
    groups.push([
      ...(guesses.length
        ? guesses.map((word) => ({ label: word, click: () => contents.replaceMisspelling(word) }))
        : [{ label: "No Guesses Found", enabled: false }]),
      {
        label: "Learn Spelling",
        click: () => contents.session.addWordToSpellCheckerDictionary(params.misspelledWord),
      },
    ]);
  }
  if (params.linkURL && !params.linkURL.startsWith(`${ORIGIN}/`)) {
    groups.push([
      { label: "Open Link in Browser", click: () => openExternal(params.linkURL) },
      { label: "Copy Link", click: () => clipboard.writeText(params.linkURL) },
    ]);
  }
  if (params.mediaType === "image" && params.srcURL) {
    groups.push([{ label: "Copy Image", click: () => contents.copyImageAt(params.x, params.y) }]);
  }
  const selection = params.selectionText.trim();
  if (params.isEditable) {
    groups.push([
      { role: "cut", enabled: params.editFlags.canCut },
      { role: "copy", enabled: params.editFlags.canCopy },
      { role: "paste", enabled: params.editFlags.canPaste },
      { role: "selectAll" },
    ]);
  } else if (selection) {
    groups.push([{ role: "copy" }]);
  }
  if (isMac && selection) {
    const shown = selection.length > 24 ? `${selection.slice(0, 23)}…` : selection;
    groups.push([{ label: `Look Up “${shown}”`, click: () => contents.showDefinitionForSelection() }]);
  }
  if (!groups.length) return;
  const items = groups.flatMap((group, i) => (i ? [{ type: "separator" as const }, ...group] : group));
  Menu.buildFromTemplate(items).popup();
}

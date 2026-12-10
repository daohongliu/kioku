import { app, BrowserWindow, Menu, MenuItemConstructorOptions, shell } from "electron";

/**
 * The menu bar. Its items mostly send commands to the page in the focused
 * window ("go:/browse", "sync", …), which carries them out as its own
 * buttons and keys would.
 *
 * The page keeps its single-letter keys (D, A, B, T, Y, ?). The menus give
 * the same things modifier shortcuts, which work while typing too, and
 * show them where people look for them. Undo and the clipboard use the
 * system's own items, so that they act on text fields as they do in any
 * Mac app; outside a text field the page's own ⌘Z handler undoes the last
 * change to the collection.
 */

export interface MenuActions {
  /** Send a command to the page in the focused window, opening a window if there is none. */
  command(command: string): void;
  newWindow(): void;
  showCollection(): void;
  showLog(): void;
}

export function buildMenu(actions: MenuActions): Menu {
  const isMac = process.platform === "darwin";
  const go = (label: string, route: string, accelerator?: string): MenuItemConstructorOptions => ({
    label,
    accelerator,
    click: () => actions.command(`go:${route}`),
  });
  const settings: MenuItemConstructorOptions = {
    label: isMac ? "Settings…" : "Settings",
    accelerator: "CmdOrCtrl+,",
    click: () => actions.command("go:/settings"),
  };

  const template: MenuItemConstructorOptions[] = [];
  if (isMac) {
    template.push({
      label: app.name,
      submenu: [
        { role: "about" },
        { type: "separator" },
        settings,
        { type: "separator" },
        { role: "services" },
        { type: "separator" },
        { role: "hide" },
        { role: "hideOthers" },
        { role: "unhide" },
        { type: "separator" },
        { role: "quit" },
      ],
    });
  }

  template.push(
    {
      label: "File",
      submenu: [
        go("New Note", "/add", "CmdOrCtrl+N"),
        { label: "New Window", accelerator: "CmdOrCtrl+Shift+N", click: actions.newWindow },
        { type: "separator" },
        { label: "Sync Now", click: () => actions.command("sync") },
        { type: "separator" },
        { label: isMac ? "Show Collection in Finder" : "Show Collection Folder", click: actions.showCollection },
        ...(isMac ? [] : [{ type: "separator" } as const, settings]),
        { type: "separator" },
        isMac ? { role: "close" } : { role: "quit" },
      ],
    },
    {
      label: "Edit",
      submenu: [
        { role: "undo" },
        { role: "redo" },
        { type: "separator" },
        { role: "cut" },
        { role: "copy" },
        { role: "paste" },
        { role: "pasteAndMatchStyle" },
        { role: "delete" },
        { role: "selectAll" },
      ],
    },
    {
      label: "Go",
      submenu: [
        go("Decks", "/", "CmdOrCtrl+1"),
        go("Browse", "/browse", "CmdOrCtrl+2"),
        go("Stats", "/stats", "CmdOrCtrl+3"),
        { type: "separator" },
        { label: "Go to…", accelerator: "CmdOrCtrl+K", click: () => actions.command("palette") },
        { type: "separator" },
        { label: "Back", accelerator: isMac ? "Cmd+[" : "Alt+Left", click: (_item, win) => goBack(win) },
        { label: "Forward", accelerator: isMac ? "Cmd+]" : "Alt+Right", click: (_item, win) => goForward(win) },
      ],
    },
    {
      label: "View",
      submenu: [
        { label: "Change Theme", click: () => actions.command("theme") },
        { type: "separator" },
        { role: "resetZoom" },
        { role: "zoomIn" },
        { role: "zoomOut" },
        { type: "separator" },
        { role: "togglefullscreen" },
      ],
    },
    { role: "windowMenu" },
    {
      role: "help",
      submenu: [
        { label: "Keyboard Shortcuts", click: () => actions.command("help") },
        { type: "separator" },
        { label: "Show Log", click: actions.showLog },
        { role: "toggleDevTools" },
        ...(isMac ? [] : [{ type: "separator" } as const, { role: "about" } as const]),
      ],
    },
  );
  return Menu.buildFromTemplate(template);
}

/** The Dock icon's menu. */
export function buildDockMenu(actions: MenuActions): Menu {
  return Menu.buildFromTemplate([
    { label: "New Note", click: () => actions.command("go:/add") },
    { label: "New Window", click: actions.newWindow },
    { type: "separator" },
    { label: "Sync Now", click: () => actions.command("sync") },
  ]);
}

function goBack(win: BaseWindowLike | undefined) {
  const history = contentsOf(win)?.navigationHistory;
  if (history?.canGoBack()) history.goBack();
}

function goForward(win: BaseWindowLike | undefined) {
  const history = contentsOf(win)?.navigationHistory;
  if (history?.canGoForward()) history.goForward();
}

type BaseWindowLike = Electron.BaseWindow;

function contentsOf(win: BaseWindowLike | undefined) {
  return win instanceof BrowserWindow ? win.webContents : undefined;
}

/** Opens links from cards and pages in the browser, if they are web or mail links. */
export function openExternal(url: string) {
  try {
    const { protocol } = new URL(url);
    if (protocol === "https:" || protocol === "http:" || protocol === "mailto:") void shell.openExternal(url);
  } catch {
    /* not a URL */
  }
}

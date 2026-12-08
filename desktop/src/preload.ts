import { contextBridge, ipcRenderer, IpcRendererEvent } from "electron";

/*
 * The page's bridge to the app, as `window.kioku` (see the frontend's
 * lib/desktop.ts). It passes strings to the main process and commands
 * back; the page gets no other access to Electron or Node.
 */

const version = process.argv.find((arg) => arg.startsWith("--kioku-version="))?.slice("--kioku-version=".length) ?? "";

// Commands from the menus can arrive before the page has started to listen
// (when a menu item opens a new window, say). They wait here until it does.
const handlers = new Set<(command: string) => void>();
const waiting: string[] = [];
ipcRenderer.on("kioku:command", (_event: IpcRendererEvent, command: string) => {
  if (handlers.size) handlers.forEach((handler) => handler(command));
  else waiting.push(command);
});

contextBridge.exposeInMainWorld("kioku", {
  platform: process.platform,
  version,
  showItemInFolder: (path: string) => ipcRenderer.send("kioku:show-item", String(path)),
  setBadge: (text: string) => ipcRenderer.send("kioku:badge", String(text)),
  setTheme: (theme: string) => ipcRenderer.send("kioku:theme", String(theme)),
  onCommand: (handler: (command: string) => void) => {
    handlers.add(handler);
    waiting.splice(0).forEach((command) => handler(command));
    return () => {
      handlers.delete(handler);
    };
  },
  onFullScreen: (handler: (fullScreen: boolean) => void) => {
    const listener = (_event: IpcRendererEvent, fullScreen: boolean) => handler(!!fullScreen);
    ipcRenderer.on("kioku:fullscreen", listener);
    return () => {
      ipcRenderer.removeListener("kioku:fullscreen", listener);
    };
  },
});

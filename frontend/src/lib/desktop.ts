/**
 * The desktop app's bridge to Electron (`window.kioku`), which its preload
 * script provides. In a browser there is none, and everything here falls
 * back to what the web app does.
 */
export interface DesktopBridge {
  /** Node's name for the platform: "darwin", "win32" or "linux". */
  platform: string;
  version: string;
  /** Show a file or folder in Finder (or the system's file manager). */
  showItemInFolder(path: string): void;
  /** The number on the Dock icon; empty to remove it. */
  setBadge(text: string): void;
  /** The theme chosen in the app, for the window's own parts (and its next launch). */
  setTheme(theme: "auto" | "light" | "dark"): void;
  /**
   * Commands from the app's menus ("sync", "palette", "go:/browse", …).
   * Returns an unsubscribe function.
   */
  onCommand(handler: (command: string) => void): () => void;
  /** Whether the window is in full screen, whenever that changes. */
  onFullScreen(handler: (fullScreen: boolean) => void): () => void;
}

export const desktop: DesktopBridge | undefined = (window as unknown as { kioku?: DesktopBridge }).kioku;

export const isMacApp = desktop?.platform === "darwin";

/** How the app refers to the computer it runs on. */
export const thisComputer = isMacApp ? "this Mac" : "this computer";

/** Classes on <html> that let the styles make room for the window's controls. */
export function markDesktop() {
  if (!desktop) return;
  const root = document.documentElement.classList;
  root.add("is-desktop");
  if (isMacApp) root.add("is-mac-app");
  desktop.onFullScreen((fullScreen) => root.toggle("is-fullscreen", fullScreen));
}

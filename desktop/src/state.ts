import { BrowserWindow, Rectangle, screen } from "electron";
import { mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import path from "node:path";

/**
 * What the app remembers between launches that the page itself cannot:
 * where the window was, and the theme, so that the next launch opens in
 * the same place and paints the right background before the page loads.
 */

export type Theme = "auto" | "light" | "dark";

interface Saved {
  bounds?: Rectangle;
  maximized?: boolean;
  theme?: Theme;
}

export class AppState {
  private saved: Saved = {};

  constructor(private file: string) {
    try {
      this.saved = JSON.parse(readFileSync(file, "utf8"));
    } catch {
      /* first launch */
    }
  }

  get theme(): Theme {
    const t = this.saved.theme;
    return t === "light" || t === "dark" ? t : "auto";
  }

  set theme(theme: Theme) {
    if (theme === this.saved.theme) return;
    this.saved.theme = theme;
    this.save();
  }

  /** Where a new window should go: where the last one was, if that is still on a screen. */
  windowBounds(): { bounds?: Rectangle; maximized: boolean } {
    const b = this.saved.bounds;
    if (!b || !onScreen(b)) return { maximized: false };
    return { bounds: b, maximized: !!this.saved.maximized };
  }

  rememberWindow(win: BrowserWindow) {
    if (win.isDestroyed() || win.isFullScreen() || win.isMinimized()) return;
    this.saved.bounds = win.getNormalBounds();
    this.saved.maximized = win.isMaximized();
    this.save();
  }

  private save() {
    try {
      mkdirSync(path.dirname(this.file), { recursive: true });
      const temp = `${this.file}.tmp`;
      writeFileSync(temp, JSON.stringify(this.saved, null, 2));
      renameSync(temp, this.file);
    } catch {
      /* not worth bothering anyone about */
    }
  }
}

/** Whether enough of a rectangle shows on some display to grab it. */
function onScreen(b: Rectangle) {
  return screen.getAllDisplays().some(({ workArea: a }) => {
    const width = Math.min(b.x + b.width, a.x + a.width) - Math.max(b.x, a.x);
    const height = Math.min(b.y + b.height, a.y + a.height) - Math.max(b.y, a.y);
    return width >= 100 && height >= 50;
  });
}

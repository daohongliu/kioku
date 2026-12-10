import { ReactNode, useEffect, useState } from "react";
import { CommandPalette } from "./components/CommandPalette";
import { HelpOverlay } from "./components/HelpOverlay";
import { Auto, Gear, Mark, Moon, Search, Sun } from "./components/Icons";
import { Lightbox } from "./components/Lightbox";
import { SyncButton, SyncDialogs } from "./components/Sync";
import { Toasts } from "./components/Toasts";
import { tip, Tooltips } from "./components/Tooltips";
import { desktop } from "./lib/desktop";
import { isTyping, MOD, useKeys } from "./lib/keys";
import { match, navigate, useLinkInterception, useLocation } from "./lib/router";
import { decks, settings } from "./lib/store";
import { sync, useSyncStatus, watchSync } from "./lib/sync";
import { cycleTheme, useTheme } from "./lib/theme";
import { redoLast, undoLast } from "./lib/undo";
import { StudyAhead } from "./components/StudyAhead";
import { Add } from "./pages/Add";
import { Browse } from "./pages/Browse";
import { DeckOverview } from "./pages/DeckOverview";
import { Decks } from "./pages/Decks";
import { NotFound } from "./pages/NotFound";
import { Review } from "./pages/Review";
import { SettingsPage } from "./pages/Settings";
import { Stats } from "./pages/Stats";

const NAV = [
  { href: "/", label: "Decks", key: "d" },
  { href: "/add", label: "Add", key: "a" },
  { href: "/browse", label: "Browse", key: "b" },
  // T, as in Anki, since S starts studying on a deck's page.
  { href: "/stats", label: "Stats", key: "t" },
];

export function App() {
  useLinkInterception();
  const { path } = useLocation();
  const loaded = settings.use();
  const deckData = decks.use();
  const theme = useTheme();
  const [palette, setPalette] = useState(false);
  const [help, setHelp] = useState(false);
  const syncStatus = useSyncStatus();

  useEffect(watchSync, []);
  useEffect(() => desktop?.onCommand((command) => runCommand(command, { palette: () => setPalette(true), help: () => setHelp(true) })), []);

  useKeys((e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      setPalette((p) => !p);
      return true;
    }
    // In a text field these keys undo typing first. A card field's editor
    // leaves the key alone once it has nothing left to undo or redo (right
    // after adding a card, say), and then they act on the collection.
    const collectionKeys = !isTyping(e) || (!e.defaultPrevented && !!(e.target as HTMLElement).closest?.(".cm-editor"));
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z" && !e.shiftKey && collectionKeys) {
      void undoLast();
      return true;
    }
    const redoKey = (e.metaKey || e.ctrlKey) && ((e.key.toLowerCase() === "z" && e.shiftKey) || (e.ctrlKey && e.key === "y"));
    if (redoKey && collectionKeys) {
      void redoLast();
      return true;
    }
    if (isTyping(e) || e.metaKey || e.ctrlKey || e.altKey || palette || help) return;
    if (document.querySelector(".backdrop")) return; // a dialog is open
    if (e.key === "?") {
      setHelp(true);
      return true;
    }
    const target = NAV.find((n) => n.key === e.key);
    if (target) {
      navigate(target.href);
      return true;
    }
    if (e.key === "/" && !path.startsWith("/browse")) {
      navigate("/browse");
      return true;
    }
    // Y, as in Anki.
    if (e.key === "y" && syncStatus?.mode === "device") {
      void sync.now();
      return true;
    }
  });

  useEffect(() => {
    const due = deckData ? deckData.totals.review + deckData.totals.learn + deckData.totals.new : 0;
    document.title = due && !path.startsWith("/study") ? `Kioku (${due})` : "Kioku";
    desktop?.setBadge(due ? String(due) : "");
  }, [deckData, path]);

  if (!loaded) return <div className="boot">Loading…</div>;

  let page: ReactNode;
  let params: Record<string, string> | null;
  if (path === "/") page = <Decks />;
  else if ((params = match("/deck/:deckId", path))) page = <DeckOverview key={params.deckId} deckId={Number(params.deckId)} />;
  else if ((params = match("/study/:deckId", path))) page = <Review key={params.deckId} decks={params.deckId === "all" ? "0" : params.deckId} />;
  else if (path === "/browse") page = <Browse />;
  else if (path === "/add" || path === "/write") page = <Add />;
  else if (path === "/stats") page = <Stats />;
  else if (path === "/settings") page = <SettingsPage />;
  else page = <NotFound />;

  const section = path === "/" || path.startsWith("/deck") || path.startsWith("/study") ? "/" : path;

  return (
    <>
      <header className="topbar">
        <a href="/" className="brand">
          <Mark />
          <span>Kioku</span>
        </a>
        <nav className="nav" aria-label="Main">
          {NAV.map((n) => (
            <a
              key={n.href}
              href={n.href}
              className={section === n.href || (n.href === "/add" && path === "/write") ? "active" : ""}
              {...tip("", n.key.toUpperCase())}
            >
              {n.label}
            </a>
          ))}
        </nav>
        <div className="topbar-tools">
          <button className="palette-trigger" onClick={() => setPalette(true)} {...tip("Go to a page, deck or command")}>
            <Search width={14} height={14} />
            <span>Go to…</span>
            <kbd>{MOD} K</kbd>
          </button>
          <SyncButton />
          <button className="icon-btn" onClick={cycleTheme} title={`Theme: ${theme}`} aria-label="Change theme">
            {theme === "dark" ? <Moon /> : theme === "light" ? <Sun /> : <Auto />}
          </button>
          <a href="/settings" className="icon-btn" title="Settings" aria-label="Settings">
            <Gear />
          </a>
        </div>
      </header>
      <main className="page">{page}</main>
      <Toasts />
      <SyncDialogs />
      <Tooltips />
      <StudyAhead />
      <Lightbox />
      {palette && <CommandPalette onClose={() => setPalette(false)} onHelp={() => setHelp(true)} />}
      {help && <HelpOverlay onClose={() => setHelp(false)} />}
    </>
  );
}

/** A command from the desktop app's menus. */
function runCommand(command: string, open: { palette: () => void; help: () => void }) {
  if (command.startsWith("go:")) navigate(command.slice(3));
  else if (command === "palette") open.palette();
  else if (command === "help") open.help();
  else if (command === "sync") void sync.now();
  else if (command === "theme") cycleTheme();
  else if (command === "undo" || command === "redo") {
    // Typing is undone by the field itself; everything else by the collection.
    const el = document.activeElement as HTMLElement | null;
    if (el && (el.isContentEditable || el.tagName === "INPUT" || el.tagName === "TEXTAREA")) document.execCommand(command);
    else void (command === "undo" ? undoLast() : redoLast());
  }
}

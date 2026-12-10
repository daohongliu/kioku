import { FormEvent, useEffect, useRef, useState } from "react";
import { DeviceSyncStatus } from "../api";
import { thisComputer } from "../lib/desktop";
import { ago } from "../lib/format";
import { useKeys } from "../lib/keys";
import { setConflictOpen, sync, useConflictOpen, useSyncStatus } from "../lib/sync";
import { CloudOff, SyncArrows } from "./Icons";
import { tip } from "./Tooltips";

/* Syncing, as the desktop app shows it: a button in the top bar with a
   panel of details, the sign-in form, and the two moments that need the
   whole window (choosing between two copies, and copying one over). */

export function serverName(server: string | null) {
  if (!server) return "the server";
  try {
    return new URL(server).host;
  } catch {
    return server;
  }
}

type Tone = "ok" | "busy" | "off" | "warn" | "alert";

/** A headline and a sentence about where syncing stands. */
export function describe(s: DeviceSyncStatus): { title: string; detail: string; tone: Tone } {
  const server = serverName(s.server);
  switch (s.state) {
    case "signedOut":
      return {
        title: "Not syncing",
        detail: s.error ?? `Sign in to your Kioku server to keep ${thisComputer} in step with your other devices.`,
        tone: "off",
      };
    case "syncing":
      if (s.phase === "download") return { title: "Downloading the collection", detail: `From ${server}.`, tone: "busy" };
      if (s.phase === "upload") return { title: "Uploading the collection", detail: `To ${server}.`, tone: "busy" };
      return { title: "Syncing…", detail: `With ${server}.`, tone: "busy" };
    case "offline":
      return {
        title: "Offline",
        detail: `${s.error ?? `Can't reach ${server}.`} Changes stay on ${thisComputer} and sync when it's back.`,
        tone: "off",
      };
    case "error":
      return { title: "Couldn't sync", detail: s.error ?? "Something went wrong.", tone: "warn" };
    case "conflict":
      return {
        title: "Sync needs your decision",
        detail: `${thisComputer[0].toUpperCase() + thisComputer.slice(1)} and ${server} can't be merged. Choose which copy to keep.`,
        tone: "alert",
      };
  }
  if (s.media.active) return { title: "Syncing images…", detail: `With ${server}.`, tone: "busy" };
  if (!s.lastSync) return { title: "Not synced yet", detail: `Signed in to ${server}.`, tone: "ok" };
  const when = `Synced ${ago(s.lastSync)}`;
  if (s.pending === "full") {
    return { title: when, detail: `A change made here can only sync by replacing one collection with the other. The next sync will ask.`, tone: "ok" };
  }
  if (s.pending && !s.auto) return { title: when, detail: `Changes made here are waiting. Press Y to sync them with ${server}.`, tone: "ok" };
  if (s.pending) return { title: when, detail: `Changes made here will reach ${server} in a moment.`, tone: "ok" };
  return { title: when, detail: `With ${server}.`, tone: "ok" };
}

export function SyncButton() {
  const s = useSyncStatus();
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!anchor.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  useKeys((e) => {
    if (e.key === "Escape") {
      setOpen(false);
      return true;
    }
  }, open);

  if (s?.mode !== "device") return null;
  const d = describe(s);
  const spinning = s.state === "syncing" || s.media.active;
  return (
    <div className="sync-anchor" ref={anchor}>
      <button
        className={`icon-btn sync-btn tone-${d.tone}`}
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        aria-label={`${d.title}. Sync options`}
        {...(open ? {} : tip(d.title, "Y"))}
      >
        {s.state === "offline" || s.state === "signedOut" ? <CloudOff /> : <SyncArrows className={spinning ? "spin" : undefined} />}
        {(d.tone === "warn" || d.tone === "alert") && <span className="sync-dot" />}
      </button>
      {open && <SyncPanel status={s} onClose={() => setOpen(false)} />}
    </div>
  );
}

function SyncPanel({ status: s, onClose }: { status: DeviceSyncStatus; onClose: () => void }) {
  const d = describe(s);
  if (s.state === "signedOut") {
    return (
      <div className="sync-panel" role="dialog" aria-label="Sync">
        <h3>Sync with your server</h3>
        <p className={s.error ? "error-text" : "muted"}>{d.detail}</p>
        <SignInForm status={s} onDone={onClose} />
      </div>
    );
  }
  const media = s.media.active ? s.media.progress : null;
  return (
    <div className="sync-panel" role="dialog" aria-label="Sync">
      <h3 className={`tone-${d.tone}`}>{d.title}</h3>
      <p>{d.detail}</p>
      {s.state === "offline" && s.retryAt && <p className="muted">Kioku tries again {until(s.retryAt)}.</p>}
      {media && (
        <p className="muted sync-media">
          {media.added} · {media.removed}
        </p>
      )}
      {s.media.error && !s.media.active && <p className="muted">Images: {s.media.error}</p>}
      <div className="sync-panel-foot">
        {s.state === "conflict" ? (
          <button
            className="btn btn-primary btn-sm"
            onClick={() => {
              onClose();
              setConflictOpen(true);
            }}
          >
            Choose…
          </button>
        ) : (
          <button className="btn btn-sm" onClick={() => void sync.now()} disabled={s.state === "syncing"}>
            {s.state === "offline" || s.state === "error" ? "Try now" : "Sync now"}
          </button>
        )}
        <a href="/settings#sync" onClick={onClose}>
          Sync settings
        </a>
      </div>
    </div>
  );
}

function until(unixSecs: number) {
  const secs = unixSecs - Date.now() / 1000;
  if (secs < 60) return "in a moment";
  const mins = Math.round(secs / 60);
  return mins === 1 ? "in a minute" : `in ${mins} minutes`;
}

export function SignInForm({ status, onDone, autoFocus = true }: { status: DeviceSyncStatus; onDone?: () => void; autoFocus?: boolean }) {
  const [server, setServer] = useState(status.server ?? "");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await sync.signIn(server, password);
      setPassword("");
      onDone?.();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="sync-signin" onSubmit={(e) => void submit(e)}>
      <label className="field">
        <span>Server</span>
        <input
          className="input"
          value={server}
          onChange={(e) => setServer(e.target.value)}
          placeholder="kioku.example.com"
          autoFocus={autoFocus && !server}
          autoComplete="url"
          autoCapitalize="off"
          spellCheck={false}
        />
      </label>
      <label className="field">
        <span>Password</span>
        <input
          className="input"
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          autoFocus={autoFocus && !!server}
          autoComplete="current-password"
        />
      </label>
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
      <button className="btn btn-primary" type="submit" disabled={busy || !server.trim() || !password}>
        {busy ? "Signing in…" : "Sign in"}
      </button>
    </form>
  );
}

/** The Decks page of a new desktop collection: an invitation to sign in. */
export function Welcome({ status }: { status: DeviceSyncStatus }) {
  return (
    <section className="panel welcome">
      <div className="welcome-text">
        <h2>Bring your collection to {thisComputer}</h2>
        <p>
          Sign in to your Kioku server and your decks download here. From then on they stay in step: what you study on{" "}
          {thisComputer} reaches your other devices, and what you study there reaches {thisComputer}, whenever you're online.
        </p>
        <p className="muted">Or start a collection here, and sign in whenever you like.</p>
      </div>
      <SignInForm status={status} autoFocus={false} />
    </section>
  );
}

/** The dialogs that take over the window: a conflict to settle, and a whole collection on its way. */
export function SyncDialogs() {
  const s = useSyncStatus();
  const conflictOpen = useConflictOpen();
  if (s?.mode !== "device") return null;
  if (s.state === "syncing" && (s.phase === "download" || s.phase === "upload")) return <Transfer status={s} />;
  if (s.state === "conflict" && conflictOpen && s.conflict) return <Conflict status={s} />;
  return null;
}

function Conflict({ status: s }: { status: DeviceSyncStatus }) {
  const c = s.conflict!;
  const server = serverName(s.server);
  const here = thisComputer;
  const Here = here[0].toUpperCase() + here.slice(1);
  const later = () => setConflictOpen(false);

  useKeys((e) => {
    if (e.key === "Escape") {
      later();
      return true;
    }
  });

  let intro: string;
  if (c.localEmpty) intro = `${Here} has no cards yet, and ${server} has some. Replace the collection here with the server's?`;
  else if (c.serverEmpty) intro = `${server} has no cards yet. Replace its collection with the one on ${here}?`;
  else if (!s.lastSync)
    intro =
      `${Here} and ${server} each have a collection of their own. Two collections that have never synced can't be ` +
      `merged, so choose which one to keep; the other is replaced.`;
  else
    intro =
      `Since they last synced, both copies changed in a way that can't be merged: usually a note type gained or lost ` +
      `a field or card type, which only syncs by copying a whole collection. Choose which copy to keep; the other is replaced.`;

  return (
    <div className="backdrop" onMouseDown={later}>
      <div className="dialog sync-dialog" role="alertdialog" aria-labelledby="conflict-title" onMouseDown={(e) => e.stopPropagation()}>
        <h2 id="conflict-title">Which copy should Kioku keep?</h2>
        <p>{intro}</p>
        <div className="sync-choices">
          {c.download && (
            <button className="sync-choice" onClick={() => void sync.resolve("server")}>
              <strong>Keep the server's copy</strong>
              <span>
                The collection on {here} is replaced with the one on {server}. Changes made here since the last sync are lost, but a
                backup is kept.
              </span>
            </button>
          )}
          {c.upload && (
            <button className="sync-choice" onClick={() => void sync.resolve("local")}>
              <strong>Keep the copy on {here}</strong>
              <span>
                The collection on {server} is replaced with this one. Your other devices download it on their next sync, and lose
                changes they haven't synced.
              </span>
            </button>
          )}
        </div>
        <div className="sync-dialog-foot">
          <button className="btn btn-ghost" onClick={later}>
            Decide later
          </button>
        </div>
      </div>
    </div>
  );
}

function Transfer({ status: s }: { status: DeviceSyncStatus }) {
  const download = s.phase === "download";
  const done = s.progress?.transferred ?? 0;
  const total = s.progress?.total ?? 0;
  const pct = total ? Math.min(100, Math.round((100 * done) / total)) : null;
  return (
    <div className="backdrop">
      <div className="dialog sync-dialog" role="alertdialog" aria-busy="true" aria-labelledby="transfer-title">
        <h2 id="transfer-title">{download ? "Downloading your collection" : "Uploading your collection"}</h2>
        <p>
          {download
            ? `From ${serverName(s.server)}. Kioku is ready as soon as it arrives.`
            : `To ${serverName(s.server)}. Your other devices will download it on their next sync.`}
        </p>
        <div className={`progress ${pct === null ? "indeterminate" : ""}`}>
          <div style={pct === null ? undefined : { width: `${pct}%` }} />
        </div>
        <div className="sync-dialog-foot">
          <span className="muted">{total ? `${megabytes(done)} of ${megabytes(total)}` : "Starting…"}</span>
          <button className="btn btn-ghost" onClick={() => void sync.cancel()}>
            Cancel
          </button>
        </div>
      </div>
    </div>
  );
}

function megabytes(bytes: number) {
  const mb = bytes / 1_000_000;
  return mb < 10 ? `${mb.toFixed(1)} MB` : `${Math.round(mb)} MB`;
}

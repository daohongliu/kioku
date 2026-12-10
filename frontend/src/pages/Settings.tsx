import { useEffect, useState } from "react";
import { api, AuthStatus, signOut } from "../api";
import { Folder } from "../components/Icons";
import { DevicesSection, SyncSection } from "../components/SyncSettings";
import { desktop, isMacApp } from "../lib/desktop";
import { chooseAnotherServer, isMobileApp } from "../lib/mobile";
import { EditorMode, setEditorMode, useEditorMode } from "../lib/editorMode";
import { renderTex, setPreamble } from "../lib/math";
import { settings as settingsStore } from "../lib/store";
import { useSyncStatus } from "../lib/sync";
import { setTheme, Theme, useTheme } from "../lib/theme";
import { toast } from "../lib/toast";

const SAMPLE = String.raw`f: \R \to \R,\quad \norm{x}_2,\quad \abs{a-b} < \eps`;

export function SettingsPage() {
  const s = settingsStore.use();
  const theme = useTheme();
  const editorMode = useEditorMode();
  const [preamble, setPre] = useState(s?.preamble ?? "");
  const [sample, setSample] = useState(SAMPLE);
  const [err, setErr] = useState<string | null>(null);
  const [auth, setAuth] = useState<AuthStatus | null>(null);
  const syncStatus = useSyncStatus();

  useEffect(() => {
    api.authStatus().then(setAuth, () => {});
  }, []);

  // Links such as /settings#sync scroll to their section once it is there.
  const hasSync = syncStatus !== null;
  useEffect(() => {
    if (hasSync && location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView({ block: "start" });
  }, [hasSync]);

  const signOutOthers = async () => {
    const r = await api.signOutOthers();
    toast.success(r.removed ? `Signed out ${r.removed} other browser${r.removed === 1 ? "" : "s"}.` : "No other browsers were signed in.");
    setAuth(await api.authStatus());
  };

  // Only when the saved macros change (a sync refreshes the settings too).
  useEffect(() => {
    if (s) setPre(s.preamble);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [s?.preamble]);

  useEffect(() => {
    setErr(setPreamble(preamble));
  }, [preamble]);

  // Leaving without saving restores the saved macros.
  useEffect(() => () => void setPreamble(settingsStore.get()?.preamble ?? ""), []);

  const save = async () => {
    try {
      await api.saveSettings({ preamble });
      await settingsStore.refresh();
      toast.success("Preamble saved.");
    } catch (e) {
      toast.error((e as Error).message);
    }
  };

  const dirty = s && preamble !== s.preamble;

  return (
    <div className="container">
      <div className="page-head">
        <h1>Settings</h1>
      </div>

      <SyncSection />

      {isMobileApp && (
        <section className="panel settings-section">
          <h2>Server</h2>
          <p>
            This app shows your Kioku server at <code>{location.host}</code>. Everything you do here happens on the server, so it shows up
            wherever else you use Kioku.
          </p>
          <div className="settings-actions">
            <button className="btn btn-sm" onClick={chooseAnotherServer}>
              Use another server
            </button>
          </div>
        </section>
      )}

      <section className="panel settings-section">
        <h2>Appearance</h2>
        <p>Theme</p>
        <div className="segmented">
          {(["auto", "light", "dark"] as Theme[]).map((t) => (
            <button key={t} className={theme === t ? "on" : ""} onClick={() => setTheme(t)}>
              {t === "auto" ? "System" : t === "light" ? "Light" : "Dark"}
            </button>
          ))}
        </div>
      </section>

      <section className="panel settings-section">
        <h2>Editor</h2>
        <p>How fields show Markdown and maths while you type.</p>
        <div className="segmented" role="radiogroup" aria-label="Editor style">
          {(
            [
              ["split", "Preview below"],
              ["live", "Render in place"],
            ] as [EditorMode, string][]
          ).map(([mode, label]) => (
            <button key={mode} role="radio" aria-checked={editorMode === mode} className={editorMode === mode ? "on" : ""} onClick={() => setEditorMode(mode)}>
              {label}
            </button>
          ))}
        </div>
        <p className="muted" style={{ fontSize: 13, marginTop: 8 }}>
          {editorMode === "split"
            ? "You edit the text as typed, and a preview under each field shows how it will look."
            : "Formatting and maths render inside the field, and turn back into text where your cursor is."}
        </p>
      </section>

      <section className="panel settings-section">
        <h2>LaTeX macros</h2>
        <p>Definitions here apply to every card and to the editor preview. One <code>\newcommand</code> or <code>\def</code> per line.</p>
        <textarea className="preamble" value={preamble} onChange={(e) => setPre(e.target.value)} spellCheck={false} />
        {err && <p className="error-text">{err}</p>}
        <div className="preamble-try">
          <input className="input" value={sample} onChange={(e) => setSample(e.target.value)} spellCheck={false} aria-label="Test expression" />
        </div>
        <div className="preamble-out" dangerouslySetInnerHTML={{ __html: renderTex(sample, true) }} />
        <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 12 }}>
          <button className="btn btn-primary" onClick={() => void save()} disabled={!dirty || !!err}>
            Save
          </button>
        </div>
      </section>

      {auth?.enabled && (
        <section className="panel settings-section">
          <h2>Account</h2>
          <p>
            {auth.remember
              ? `This browser stays signed in until 30 days after you last use it${auth.expires ? ` (now ${new Date(auth.expires * 1000).toLocaleDateString(undefined, { day: "numeric", month: "long" })})` : ""}.`
              : auth.since
                ? "This browser is signed in until you close it."
                : "This request comes from the server itself, so no sign-in is needed."}{" "}
            {auth.browsers ? `${auth.browsers} browser${auth.browsers === 1 ? " is" : "s are"} signed in.` : ""}
          </p>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button className="btn" onClick={() => void signOut()}>
              Sign out
            </button>
            {(auth.browsers ?? 0) > 1 && (
              <button className="btn btn-ghost" onClick={() => void signOutOthers()}>
                Sign out other browsers
              </button>
            )}
          </div>
        </section>
      )}

      <DevicesSection />

      <section className="panel settings-section">
        <h2>Data</h2>
        <p>
          Collection: <code>{s?.collectionPath}</code>
        </p>
        <p>
          Images: <code>{s?.mediaPath}</code>
        </p>
        {syncStatus?.mode === "device" ? (
          <p className="muted">
            Kioku backs up the collection every half hour while it changes, and before a sync replaces it, to <code>{syncStatus.backups}</code>.
            The scheduler is {s?.fsrs ? "FSRS" : "SM-2"}.
          </p>
        ) : (
          <p className="muted">Back up this folder to back up everything. The scheduler is {s?.fsrs ? "FSRS" : "SM-2"}.</p>
        )}
        {desktop && s && (
          <div className="settings-actions">
            <button className="btn btn-sm" onClick={() => desktop!.showItemInFolder(s.collectionPath)}>
              <Folder /> {isMacApp ? "Show in Finder" : "Show in folder"}
            </button>
          </div>
        )}
      </section>
    </div>
  );
}

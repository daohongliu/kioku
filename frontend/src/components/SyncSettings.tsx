import { useEffect, useState } from "react";
import { api, DeviceSyncStatus, SyncDevice } from "../api";
import { thisComputer } from "../lib/desktop";
import { ago } from "../lib/format";
import { sync, useSyncStatus } from "../lib/sync";
import { toast } from "../lib/toast";
import { describe, serverName, SignInForm } from "./Sync";

/** Settings → Sync, in the desktop app. */
export function SyncSection() {
  const s = useSyncStatus();
  if (s?.mode !== "device") return null;
  return (
    <section className="panel settings-section" id="sync">
      <h2>Sync</h2>
      {s.signedIn ? (
        <SignedIn s={s} />
      ) : (
        <>
          <p>
            Sign in to your Kioku server, and the collection on {thisComputer} stays in step with your other devices. You can study
            without a connection; changes wait here until the server can be reached.
          </p>
          {s.error && <p className="error-text">{s.error}</p>}
          <div className="sync-settings-form">
            <SignInForm status={s} autoFocus={false} />
          </div>
        </>
      )}
    </section>
  );
}

function SignedIn({ s }: { s: DeviceSyncStatus }) {
  const d = describe(s);
  const server = serverName(s.server);
  const problem = s.state === "error" || s.state === "offline" || s.state === "conflict";

  const replace = (keep: "server" | "local") => {
    const question =
      keep === "server"
        ? `Replace the collection on ${thisComputer} with the one on ${server}? Changes made here since the last sync will be lost (a backup is made first).`
        : `Replace the collection on ${server} with the one on ${thisComputer}? Your other devices will have to download it, and lose changes they haven't synced.`;
    if (window.confirm(question)) void sync.resolve(keep);
  };

  return (
    <>
      <p>
        {thisComputer[0].toUpperCase() + thisComputer.slice(1)} syncs with <strong>{server}</strong>, where it is called “{s.device}”.{" "}
        {s.lastSync ? `It last synced ${ago(s.lastSync)}.` : "It hasn't synced yet."}
      </p>
      {problem && <p className={s.state === "offline" ? "muted" : "error-text"}>{d.detail}</p>}
      <label className="check-row">
        <input type="checkbox" checked={s.auto} onChange={(e) => void sync.setAuto(e.target.checked)} />
        <span>
          Sync automatically
          <small>
            When the app opens, shortly after you make changes, and every few minutes. Otherwise Kioku syncs only when you press Y or
            the sync button.
          </small>
        </span>
      </label>
      <div className="settings-actions">
        <button className="btn" onClick={() => void sync.now()} disabled={s.state === "syncing"}>
          Sync now
        </button>
        <button
          className="btn btn-ghost"
          onClick={() => {
            if (window.confirm(`Stop syncing with ${server}? The collection stays on ${thisComputer}.`)) void sync.signOut();
          }}
        >
          Sign out
        </button>
      </div>
      <details className="settings-more">
        <summary>Replace one collection with the other</summary>
        <p className="muted">
          If the two copies disagree in a way a sync can't settle, copy one over the other. This is what Kioku asks you to do when
          a sync can't merge the changes.
        </p>
        <div className="settings-actions">
          <button className="btn btn-sm" onClick={() => replace("server")} disabled={s.state === "syncing"}>
            Download from the server…
          </button>
          <button className="btn btn-sm" onClick={() => replace("local")} disabled={s.state === "syncing"}>
            Upload to the server…
          </button>
        </div>
      </details>
    </>
  );
}

/** Settings → Devices, on the server: what syncs with it. */
export function DevicesSection() {
  const s = useSyncStatus();
  const [devices, setDevices] = useState<SyncDevice[] | null>(null);
  const enabled = s?.mode === "server" && s.enabled;
  const rev = s?.rev;

  useEffect(() => {
    if (!enabled) return;
    api.syncDevices().then((r) => setDevices(r.devices), () => setDevices([]));
  }, [enabled, rev]);

  if (!enabled) return null;

  const remove = async (d: SyncDevice) => {
    if (!window.confirm(`Remove “${d.name || "this device"}”? It will have to sign in again to sync. Nothing on it is deleted.`)) return;
    try {
      await api.removeSyncDevice(d.id);
      setDevices((list) => (list ?? []).filter((x) => x.id !== d.id));
      toast.success(`Removed “${d.name || "the device"}”.`);
    } catch (err) {
      toast.error((err as Error).message);
    }
  };

  const address = `${location.origin}/`;
  return (
    <section className="panel settings-section" id="devices">
      <h2>Devices</h2>
      <p>
        The Kioku app for Mac keeps a copy of your collection to study offline, and syncs it with this server. So can Anki,
        AnkiDroid and AnkiMobile. Sign in to <code>{address}</code> with your Kioku password; in Anki, enter that address under
        Preferences › Syncing as the self-hosted sync server first (any username will do).
      </p>
      {devices && devices.length > 0 && (
        <ul className="device-list">
          {devices.map((d) => (
            <li key={d.id}>
              <div>
                <strong>{d.name || "Unnamed device"}</strong>
                <span className="muted">
                  {[d.client, `last synced ${ago(d.lastUsed)}`].filter(Boolean).join(" · ")}
                </span>
              </div>
              <button className="btn btn-ghost btn-sm" onClick={() => void remove(d)}>
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
      {devices && devices.length === 0 && <p className="muted">No devices sync with this server yet.</p>}
    </section>
  );
}

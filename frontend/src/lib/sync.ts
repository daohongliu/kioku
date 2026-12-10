import { useSyncExternalStore } from "react";
import { api, DeviceSyncStatus, SyncStatus } from "../api";
import { invalidate, notetypes, settings } from "./store";
import { toast } from "./toast";

/**
 * How syncing stands, for every page.
 *
 * The app asks the backend now and then (`/api/sync/status`). On the server
 * the answer only says when a device's sync changed the collection, so that
 * open pages can reload what they show. In the desktop app it also drives
 * the sync button, and the app nudges the backend to sync when the window
 * comes back into focus or the network returns; the backend decides whether
 * a sync is worth it.
 */

let status: SyncStatus | null = null;
let seenRev: number | null = null;
let timer: number | undefined;
let conflictOpen = false;
const listeners = new Set<() => void>();
const changeListeners = new Set<() => void>();

const emit = () => listeners.forEach((l) => l());

function publish(next: SyncStatus) {
  const previous = status;
  const changed = seenRev !== null && next.rev !== seenRev;
  seenRev = next.rev;
  status = next;
  // A conflict asks for a decision as soon as it appears.
  if (next.mode === "device") {
    const wasConflict = previous?.mode === "device" && previous.state === "conflict";
    if (next.state === "conflict" && !wasConflict) conflictOpen = true;
    if (next.state !== "conflict") conflictOpen = false;
  }
  emit();
  if (changed) {
    invalidate();
    void notetypes.refresh();
    void settings.refresh();
    changeListeners.forEach((l) => l());
  }
  schedule();
}

async function refresh() {
  try {
    publish(await api.syncStatus());
  } catch {
    schedule();
  }
}

function schedule() {
  window.clearTimeout(timer);
  let ms = 30_000;
  if (status?.mode === "device") ms = status.state === "syncing" || status.media.active ? 500 : 4_000;
  timer = window.setTimeout(() => {
    // A server's pages need not ask while nobody looks at them.
    if (document.hidden && status?.mode !== "device") schedule();
    else void refresh();
  }, ms);
}

const isDevice = () => status?.mode === "device";

let watching = false;

/** Start following the sync state. Called once, when the app starts. */
export function watchSync() {
  if (watching) return;
  watching = true;
  void refresh();
  window.addEventListener("focus", () => void (isDevice() ? act(() => api.syncNow("focus"), true) : refresh()));
  document.addEventListener("visibilitychange", () => !document.hidden && void refresh());
  window.addEventListener("online", () => isDevice() && void act(() => api.syncNow("network"), true));
}

async function act(call: () => Promise<DeviceSyncStatus>, quiet = false) {
  try {
    publish(await call());
  } catch (err) {
    if (!quiet) toast.error((err as Error).message);
  }
}

export function useSyncStatus(): SyncStatus | null {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => status,
  );
}

/** Pages that show collection data subscribe, to reload after a sync changed it. */
export function onSynced(fn: () => void) {
  changeListeners.add(fn);
  return () => {
    changeListeners.delete(fn);
  };
}

export const sync = {
  now: () => act(() => api.syncNow("manual")),
  /** Throws with a message for the sign-in form. */
  signIn: async (server: string, password: string) => publish(await api.syncSignIn(server, password)),
  signOut: () => act(api.syncSignOut),
  resolve: (keep: "server" | "local") => {
    conflictOpen = false;
    return act(() => api.syncResolve(keep));
  },
  cancel: () => act(api.syncCancel),
  setAuto: (auto: boolean) => act(() => api.syncSettings(auto)),
  /** Ask the backend again now (after something it should notice). */
  refresh,
};

export function useConflictOpen() {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => conflictOpen,
  );
}

export function setConflictOpen(open: boolean) {
  conflictOpen = open;
  emit();
}

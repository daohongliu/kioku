// The app's own page. It remembers which Kioku server to open, checks that
// the server answers, and then hands the window over to it: from there on
// the app shows the server's web app, exactly as a browser would, with the
// server's own sign-in. The web app's Settings page links back here
// (`?change`) to choose another server.

import { checkServer, displayAddress, normalizeAddress } from "./server.js";

const STORAGE_KEY = "kioku.server";
const TIMEOUT_MS = 10000;

const cap = window.Capacitor;
const native = !!cap?.isNativePlatform?.();
// The page loads no bundle, so @capacitor/core's registerPlugin isn't here:
// the native bridge only offers nativePromise, which calls a native plugin
// method by name.
const call = (plugin, method, options) => cap.nativePromise(plugin, method, options);
const http = native ? { get: (options) => call("CapacitorHttp", "request", { method: "GET", ...options }) } : null;
// The app's own plugin (KiokuShellPlugin on each platform). It keeps the
// server's pages inside the app; links to anywhere else open in the browser.
const shell = native ? { allowServer: (options) => call("KiokuShell", "allowServer", options) } : null;

const $ = (selector) => document.querySelector(selector);
const show = (id) => {
  for (const section of ["opening", "failed", "connect"]) $(`#${section}`).hidden = section !== id;
};

/** GET a URL natively (no CORS in the way), or with fetch in a browser while developing. */
async function get(url) {
  if (http) {
    const response = await http.get({ url, connectTimeout: TIMEOUT_MS, readTimeout: TIMEOUT_MS, responseType: "json" });
    return { status: response.status, data: response.data };
  }
  const response = await fetch(url, { signal: AbortSignal.timeout(TIMEOUT_MS) });
  return { status: response.status, data: await response.text() };
}

async function open(origin) {
  await shell?.allowServer({ url: origin });
  // Replace this page in the history, so that Back on Android doesn't come
  // back here only to be sent on to the server again.
  location.replace(origin);
}

function setAddress(origin) {
  for (const el of document.querySelectorAll(".address")) el.textContent = displayAddress(origin);
}

async function openSaved(origin) {
  setAddress(origin);
  show("opening");
  const result = await checkServer(origin, get);
  if (result.ok) return open(origin);
  $(".reason").textContent = result.reason;
  show("failed");
}

function showForm(saved) {
  show("connect");
  const input = $("#address");
  if (saved) {
    input.value = displayAddress(saved);
    setAddress(saved);
    $("#back").hidden = false;
  }
  input.focus();
}

const saved = localStorage.getItem(STORAGE_KEY);
const changing = new URLSearchParams(location.search).has("change");

$("#retry").addEventListener("click", () => openSaved(saved));
$("#other").addEventListener("click", () => showForm(saved));
$("#back").addEventListener("click", () => openSaved(saved));

$("#connect").addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = $(".error");
  const button = $("#go");
  error.textContent = "";
  let origin;
  try {
    origin = normalizeAddress($("#address").value);
  } catch (e) {
    error.textContent = e.message;
    return;
  }
  button.disabled = true;
  button.textContent = "Connecting…";
  const result = await checkServer(origin, get);
  button.disabled = false;
  button.textContent = "Connect";
  if (!result.ok) {
    error.textContent = result.reason;
    return;
  }
  localStorage.setItem(STORAGE_KEY, origin);
  await open(origin);
});

if (saved && !changing) void openSaved(saved);
else showForm(saved);

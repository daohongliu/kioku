// Choosing the Kioku server the app opens: reading the address someone
// typed, and checking that a Kioku server answers there. Kept apart from the
// page so that the tests can run it without a phone.

/**
 * The server's origin, with a trailing slash, from what was typed.
 * "kioku.example.com" means https://kioku.example.com/. Throws an Error
 * whose message can be shown as it is.
 */
export function normalizeAddress(typed) {
  let text = String(typed ?? "").trim();
  if (!text) throw new Error("Enter your Kioku server's address.");
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(text)) text = `https://${text}`;
  let url;
  try {
    url = new URL(text);
  } catch {
    throw new Error("That doesn't look like a web address.");
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") {
    throw new Error("The address should start with https://.");
  }
  if (url.username || url.password) {
    throw new Error("Leave the password out of the address; the server asks for it.");
  }
  if (url.pathname !== "/" && url.pathname !== "") {
    throw new Error("Kioku has to be at the root of its address, without a path after it.");
  }
  return `${url.origin}/`;
}

/** Whether an address is on the phone's own network, where plain http is usual. */
export function isLocalAddress(origin) {
  const host = new URL(origin).hostname;
  return (
    host === "localhost" ||
    host.endsWith(".local") ||
    /^(127|10)\./.test(host) ||
    /^192\.168\./.test(host) ||
    /^172\.(1[6-9]|2\d|3[01])\./.test(host) ||
    /^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\./.test(host) // Tailscale and other CGNAT ranges
  );
}

/**
 * Checks that a Kioku server answers at `origin`. `get(url)` fetches a URL
 * and resolves to `{ status, data }`, with JSON already parsed; in the app it
 * is native HTTP, which cross-origin rules don't apply to. Resolves to
 * `{ ok: true }` or `{ ok: false, reason }`, where `reason` can be shown.
 *
 * It asks for the web app's manifest, which a Kioku server serves without
 * signing in, so the check works whether or not the server has a password.
 */
export async function checkServer(origin, get) {
  let response;
  try {
    response = await get(`${origin}manifest.webmanifest`);
  } catch {
    return { ok: false, reason: `Couldn't reach ${displayAddress(origin)}. Check the address and your connection.` };
  }
  let data = response.data;
  if (typeof data === "string") {
    try {
      data = JSON.parse(data);
    } catch {
      data = null;
    }
  }
  if (response.status === 200 && data && data.name === "Kioku") return { ok: true };
  return { ok: false, reason: `${displayAddress(origin)} answered, but it doesn't look like a Kioku server.` };
}

/** An origin as people write it: "kioku.example.com", or with http:// if it isn't https. */
export function displayAddress(origin) {
  const url = new URL(origin);
  return url.protocol === "https:" ? url.host : `http://${url.host}`;
}

/**
 * The iPhone and Android app (`mobile/` in the repository). It shows this web
 * app from the server, in its own web view, and marks its requests with
 * "KiokuMobile" in the user agent; that is how the page knows it is there.
 */
const userAgent = typeof navigator === "undefined" ? "" : navigator.userAgent;

export const isMobileApp = /\bKiokuMobile\//.test(userAgent);

const isAndroid = /\bAndroid\b/.test(userAgent);

/**
 * The app's own page, where the server is chosen. It is served from inside
 * the app, at the origin Capacitor gives it on each platform.
 */
export const mobileAppHome = isAndroid ? "https://localhost/" : "capacitor://localhost/";

/** Go back to the app's own page to choose another server. */
export function chooseAnotherServer() {
  location.assign(`${mobileAppHome}?change`);
}

/** A class on <html>, for styles that only apply inside the app. */
export function markMobileApp() {
  if (!isMobileApp) return;
  document.documentElement.classList.add("is-mobile-app");
  // Keep the page at the phone's width: iOS zooms in on a text field with
  // small type, and the page then stays wider than the screen and scrolls
  // sideways. (viewport-fit=cover is in index.html: WebKit only takes it
  // from the page as loaded, not from a later change.)
  document
    .querySelector('meta[name="viewport"]')
    ?.setAttribute("content", "width=device-width, initial-scale=1, maximum-scale=1, viewport-fit=cover");
}

// How `npm run dist` packages the desktop app, with electron-builder.
//
// The app holds the compiled main process (dist/), its loading page
// (assets/) and, as Resources/python, the Python that
// scripts/bundle-python.mjs built for the target's platform and arch.
//
// A Mac build is signed in one of two ways. Given a Developer ID
// certificate (CSC_LINK and CSC_KEY_PASSWORD, or CSC_NAME for one in the
// keychain), it is signed with it under the hardened runtime, and
// notarized when APPLE_ID, APPLE_APP_SPECIFIC_PASSWORD and APPLE_TEAM_ID
// are set too. Without one it is signed ad hoc: it runs on the Mac that
// built it, and on others once macOS is told to trust it (see README.md).

const signed = Boolean(process.env.CSC_LINK || process.env.CSC_NAME);

/** @type {import("electron-builder").Configuration} */
module.exports = {
  appId: "dev.kioku.desktop",
  productName: "Kioku",
  copyright: "Copyright © 2026 the Kioku authors",
  artifactName: "Kioku-${version}-${os}-${arch}.${ext}",
  directories: { output: "release", buildResources: "build" },
  files: ["dist/**/*", "assets/**/*", "package.json"],
  extraResources: [{ from: "python/${os}-${arch}", to: "python" }],
  mac: {
    category: "public.app-category.education",
    target: ["dmg", "zip"],
    icon: "build/icon.png",
    minimumSystemVersion: "13.0",
    darkModeSupport: true,
    identity: signed ? undefined : "-",
    hardenedRuntime: signed,
    entitlements: "build/entitlements.mac.plist",
    entitlementsInherit: "build/entitlements.mac.plist",
    notarize: signed && Boolean(process.env.APPLE_TEAM_ID),
    // In the bundled Python only the interpreter and the libraries are code.
    // The signer would otherwise sign every file it takes for binary (some
    // 1,400 compiled modules, fonts and images) one by one; the app's own
    // signature covers them as resources.
    signIgnore: ["/Contents/Resources/python/(?!bin/)(?!.*\\.(so|dylib)$)"],
  },
  dmg: {
    title: "Kioku ${version}",
  },
  linux: {
    target: ["AppImage"],
    category: "Education",
    icon: "build/icon.png",
    executableName: "kioku",
  },
  publish: null,
};

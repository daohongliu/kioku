# The Kioku mobile app

This folder is the app for iPhone and Android. It is a
[Capacitor](https://capacitorjs.com) shell around Kioku's web app: when it
opens, it asks for the address of your Kioku server, checks that a Kioku
server answers there, and then shows the server's web app in its own window,
with the server's sign-in. Everything the web app does works the same way,
and the web app already lays itself out for a phone's screen.

Unlike the Mac app, it keeps no copy of the collection: every review and edit
goes straight to the server, so it needs a connection. A copy on the phone
that syncs, as the Mac app's does, would need Anki's Rust core built for iOS
and Android, and is left for later.

## How it fits together

The app's own page is `www/`: plain HTML and JavaScript, with no build step.
It remembers the server in local storage, and on later launches checks it and
goes straight there; if the server can't be reached it says so and offers to
try again or choose another. The check (`www/server.js`) asks for the web
app's manifest, which a Kioku server serves without signing in, and uses
Capacitor's native HTTP, so cross-origin rules don't get in the way.

Capacitor normally sends every outside address to the browser. A small plugin
of the app's own, `KiokuShell` (`ios/App/App/KiokuShellPlugin.swift` and
`android/app/src/main/java/io/github/daohongliu/kioku/KiokuShellPlugin.java`),
is told the server's address before the page opens it, and keeps that one
server's pages in the app. Links to anywhere else, such as a link inside a
card, still open in the browser.

The web view adds `KiokuMobile/<version>` to its user agent. The web app
looks for it (`frontend/src/lib/mobile.ts`) and adds a *Server* section to
its Settings page, whose *Use another server* goes back to the app's own page.
On iPhone you can swipe from the edge to go back a page; on Android the back
button does the same, and from the first page puts the app away.

Plain `http://` works for a server on your own network (a `192.168…` address,
or a `.local` name). Anywhere else the server needs `https://`, which iOS
insists on.

## Files

```
www/                      the app's own page, where the server is chosen
capacitor.config.json     the app's name, id, and web view settings
ios/                      the Xcode project
android/                  the Android Studio (Gradle) project
assets/                   the icon and launch screen, from which every size is made
test/                     tests for www/server.js
```

## Building it

You need Node 24 or later. In this folder:

```sh
npm install
npm test                  # tests for the page's logic
npx cap sync              # copies www/ into both native projects
```

**Android.** With Android Studio installed, `npm run android` opens the
project, from which *Run* installs it on a phone or an emulator. Without it,
`cd android && ./gradlew assembleDebug` builds
`app/build/outputs/apk/debug/app-debug.apk` (it needs Java 21 and the Android
SDK). The *Mobile app* workflow builds the same APK on every push; download
it from the run's page, under *Artifacts*, and open it on the phone.

**iPhone.** On a Mac with Xcode 26 or later, `npm run ios` opens the project.
Choose your team under *Signing & Capabilities* (a free Apple account works,
though the app then has to be reinstalled every seven days), plug in the
phone, and press *Run*. The workflow builds for the simulator only, as a
check that the project compiles and opens.

The icons and launch screens come from the pictures in `assets/`. After
changing them, run this to remake every size:

```sh
npx @capacitor/assets generate --ios --android \
  --iconBackgroundColor '#f7f4ee' --iconBackgroundColorDark '#1c1b18' \
  --splashBackgroundColor '#f7f4ee' --splashBackgroundColorDark '#1c1b18'
```

## Not done yet

- A copy of the collection on the phone, so it works offline and syncs.
- Signed release builds for the App Store and Google Play.
- The number of cards due on the app's icon, as the Mac app has on its Dock icon.

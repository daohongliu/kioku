# The Kioku Mac app

This folder is the Mac app: an Electron shell around Kioku's own backend,
with a Python bundled inside so that it needs nothing installed. What it does
for the person using it is described in the main [README](../README.md#the-mac-app);
this file is about how it works and how to build it.

## How it fits together

At launch the main process (`src/main.ts`) starts the backend,
`python -m kioku desktop` (`src/backend.ts`), on a collection of the app's own
in `~/Library/Application Support/Kioku/Collection`. The backend listens on
127.0.0.1, on a port the system picks, and prints a line saying so. Until
then the window shows a plain page with the Kioku mark.

The window then loads `kioku://app/`. The main process answers that protocol
by passing each request on to the backend, adding a token it made for this
launch, and the backend refuses any request without the token, so no other
program on the Mac can use it. The protocol also gives the page the same
origin from one launch to the next, whatever port the backend gets, and with
it the same local storage, where the web app keeps the theme and the
editor's mode.

The page is the web app itself, built from `../frontend`. It finds
`window.kioku` (`src/preload.ts`, used through `frontend/src/lib/desktop.ts`)
and adapts: the top bar makes room for the window's buttons and can drag the
window, the sync button and sign-in appear, and the menus' commands arrive
through it. In the other direction the page sets the Dock badge, the theme of
the window's own parts, and asks for files to be shown in Finder; the main
process checks where each message came from, and only shows files inside the
app's own folder.

Syncing belongs to the backend (`backend/kioku/sync/client.py`). It runs
Anki's sync client, from Anki's Rust core, against a Kioku server's `/sync/`
endpoints, and decides when to sync: at launch, about thirty seconds after
changes stop, every ten minutes, and when asked. The page asks when the
window regains focus or the network returns, and the main process asks when
the Mac wakes. Quitting hides the windows, gives the backend up to thirty
seconds to sync whatever is left, then closes standard input, on which the
backend closes the collection and exits. At logout or shutdown there is no
time for a sync, and the changes go on the next launch.

If the backend stops unexpectedly the app says so and offers to restart it.
Its messages go to `~/Library/Logs/Kioku/backend.log` (*Help › Show Log*).

## Files

```
src/main.ts                   windows, the kioku:// protocol, the backend's life, quitting
src/backend.ts                starting and stopping the Python backend
src/menu.ts                   the menu bar and the Dock menu
src/preload.ts                the page's bridge to the app
src/state.ts                  the window's place and the theme, kept between launches
assets/loading.html           the window while the backend starts
scripts/bundle-python.mjs     builds the Python inside the app
python-constraints.txt        the versions of that Python's packages
electron-builder.config.cjs   packaging and signing
build/                        the icon, and the entitlements for a Developer ID build
test/app.test.mjs             end-to-end tests
test/packaged.mjs             a check of the packaged app, with pictures of its window
```

## Building and testing

The backend serves the frontend, so build that first
(`npm --prefix ../frontend run build`). Then, in this folder:

```sh
npm install
npm start                  # the app, with the backend running on ../.venv
npm test                   # end-to-end tests: a real Kioku server, and the app driven through its window
npm run bundle-python      # python/mac-arm64 (or mac-x64): CPython 3.13 with the backend installed
npm run dist               # release/: the app as a disk image and a zip
npm run test:packaged      # opens the packaged app, and saves pictures of its window in release/screenshots
```

`bundle-python` downloads a standalone CPython from
[python-build-standalone](https://github.com/astral-sh/python-build-standalone),
checks it against the hashes in the script, installs the backend into it with
the versions in `python-constraints.txt`, removes what the app never uses
(Tk, IDLE, headers), and compiles every module ahead of time, since the files
inside a signed app cannot change. It builds for this Mac's processor; Apple
silicon and Intel builds each come from a Mac of their kind, as in the
*Desktop app* workflow.

The app and its tests also run on Linux, which is where they were developed:
there `npm test` needs a display (`xvfb-run -a npm test`), and `npm run dist`
makes an AppImage. Some settings help when running it by hand: `KIOKU_PYTHON`
names the Python to run the backend with; `KIOKU_DESKTOP_DATA` names a folder
to use instead of the app's folders in Library, as the tests do; and
`KIOKU_DEVICE_NAME` sets the name the server shows for this computer, which
is otherwise the Mac's name from System Settings.

## Signing

Without a Developer ID the app is signed ad hoc, which lets it run on the Mac
that built it; other Macs open it once told to (see the main README). With
one, set `CSC_LINK` and `CSC_KEY_PASSWORD` for the certificate (or `CSC_NAME`
for one in the keychain) and the app is signed with it under the hardened
runtime; add `APPLE_ID`, `APPLE_APP_SPECIFIC_PASSWORD` and `APPLE_TEAM_ID` and
it is notarized too. The workflow takes these from repository secrets, listed
at the top of `.github/workflows/desktop.yml`.

## Not done yet

The app does not update itself. Electron's updater needs builds signed with
a Developer ID, so it waits on one; until then a new version is installed by
replacing the old one, which keeps the collection, since that lives outside
the app. Only the Mac app is packaged and tested in the workflow, though
nothing in the code is specific to the Mac beyond the window's title bar.

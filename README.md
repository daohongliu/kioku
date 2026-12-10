# Kioku

Kioku is a flashcard app. It uses the `anki` Python package for scheduling
and storage, and keeps cards in an ordinary Anki collection file. Card fields
are Markdown, and maths is written in LaTeX.

Kioku runs as a web app served by a small Python server. The server is also
a sync server, for Anki's own apps and for a [Mac app](#the-mac-app) that
keeps its own copy of your cards and works offline. An
[app for iPhone and Android](#the-mobile-app) opens the server in a window
of its own.

*Kioku* (記憶) is Japanese for "memory". Kioku is not affiliated with the Anki project.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/study-dark.png">
  <img alt="Studying a card, with the cards still waiting listed on the right" src="docs/study-light.png">
</picture>

## Features

- Decks and subdecks, each with its own daily limits
- Studying one deck, several decks, or all decks together
- Studying ahead: cards due in the next few days, from any decks and tags
- A list of upcoming cards next to the current card
- A rendered preview under each field while editing
- Cloze deletions, including inside maths
- Pasting and resizing images
- Searching, editing and bulk-editing cards, with undo
- Statistics
- LaTeX macros shared by all cards
- Light and dark themes
- Keyboard shortcuts, mostly the same as Anki's
- Syncing with Anki, AnkiDroid and AnkiMobile, which can use a Kioku server as their sync server
- A Mac app that keeps its own copy of the collection, works offline, and syncs with the server
- An app for iPhone and Android that opens your Kioku server

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/browse-dark.png">
  <img alt="Browsing cards, with one open in the editor" src="docs/browse-light.png">
</picture>

## Running it

You need Python 3.10+ and Node 20+.

```sh
git clone https://github.com/daohongliu/kioku.git
cd kioku

python -m venv .venv
.venv/bin/pip install -e "backend[dev]"

cd frontend
npm install
npm run build        # builds into backend/kioku/static
cd ..

.venv/bin/python -m kioku          # http://127.0.0.1:8000
```

The first run creates a small demo collection (a few maths and computer
science decks). Delete the decks whenever you like, or start empty with
`KIOKU_NO_DEMO=1`.

Everything is stored in `data/`: `collection.anki2` holds notes, cards and
review history, and `collection.media/` holds images. To back up, copy that
folder. `--collection path/to/collection.anki2` uses a different
location.

### Installing as an app

If you'd like it in its own window, with a Dock or taskbar icon, open
http://127.0.0.1:8000 while the server is running and:

- **Chrome or Edge:** click the install icon at the right of the address bar,
  or choose *Install Kioku* from the menu.
- **Safari (macOS 14+):** choose *File › Add to Dock*.

The installed app still needs the server running in the background. For a
copy of your cards that works without the server, or without a connection,
use the [Mac app](#the-mac-app).

### Syncing

The server is also a sync server, for Anki's own apps and for the Kioku Mac
app. It speaks Anki's sync protocol at `/sync/` and `/msync/`, against the
same collection the web app shows, so a card reviewed on your phone counts
as reviewed in the browser too. Images sync as well.

A server that other devices can reach should have a password, which the web
app then asks for too:

```sh
.venv/bin/python -m kioku hash-password      # prints a hash for the password you type
export KIOKU_PASSWORD_HASH='...'
```

Devices sign in with that password, under any username. In Anki, enter the
server's address (such as `https://kioku.example.com/`) under *Preferences ›
Syncing* as the self-hosted sync server, then sync; AnkiDroid and AnkiMobile
have the same setting among their sync options. The first sync from a device
that has cards of its own asks which collection to keep, as a first sync with
AnkiWeb does. *Settings › Devices* in the web app lists the devices that
sync, and removes one you no longer use.

Behind a reverse proxy, pass `/sync/` and `/msync/` through to Kioku with
everything else, and keep any password of the proxy's own away from them:
Anki's apps cannot send one. `KIOKU_SYNC=0` turns syncing off.

### Connecting Claude (MCP)

Kioku includes an optional MCP server, so Claude or another agent can search
your cards, add new ones and change existing ones. It needs a few extra
packages and a password:

```sh
.venv/bin/pip install -e "backend[mcp]"
.venv/bin/python -m kioku hash-password      # prints a hash for the password you type
export KIOKU_MCP_PASSWORD_HASH='...'
.venv/bin/python -m kioku --mcp-port 8001
```

The MCP server is then at http://127.0.0.1:8001/mcp. It runs in the same
process as Kioku but on its own port, which only serves the MCP endpoints and
their sign-in page. When Claude connects, it opens that page and you enter the
password. Cards added by the agent go to a deck called "AI inbox" and are
tagged `ai`, unless you ask for another deck.

To use it from claude.ai, the MCP port has to be reachable over HTTPS, for
example behind a reverse proxy. Set `KIOKU_MCP_PUBLIC_URL` to that address.
Other settings: `KIOKU_MCP_INBOX` (the deck name) and `KIOKU_MCP_DB` (where
sign-in tokens are kept, `data/mcp.db` by default).

### Developing

```sh
.venv/bin/python -m kioku --reload   # API on :8000
cd frontend && npm run dev                  # UI on :5173, proxies /api
```

Tests: `.venv/bin/python -m pytest backend` and `cd frontend && npm test`.
The *Tests* workflow runs both on every push and pull request.

## The Mac app

The Mac app keeps its own copy of the collection, so it works without a
connection, and syncs that copy with your Kioku server, much as Anki does
with AnkiWeb. It has everything the web app has, in a window of its own,
with a menu bar, the number of cards due on its Dock icon, and a sync button.

When it first opens it offers to sign in to your server. The collection
there downloads, and from then on the two stay in step: changes sync about
half a minute after you stop making them, when the app opens, before it
quits, every ten minutes, and whenever you press Y. If both copies have
changed in a way that can't be merged (a note type gained a field on each,
say), the app asks which copy to keep, and backs up the one on the Mac before
replacing it. You can also start a collection in the app and sign in later.
It needs macOS 13 (Ventura) or later, on Apple silicon or Intel.

### Building it

The *Desktop app* workflow (`.github/workflows/desktop.yml`) builds the app
on GitHub's Mac runners whenever a push changes it, for Apple silicon and
for Intel, and tests each build. The disk images are at the bottom of each
run's page, under *Artifacts*; pushing a version tag such as `v0.2.0` also
drafts a release with them.

To build it on a Mac of your own, build the frontend first:

```sh
cd frontend && npm install && npm run build && cd ..

cd desktop
npm install
npm run bundle-python      # a standalone Python with the backend, in python/
npm run dist               # release/Kioku-0.1.0-mac-arm64.dmg, or -x64 on Intel
```

`npm start` runs the app from source, with the backend in `.venv`, and
`npm test` runs its end-to-end tests against a temporary server.
[desktop/README.md](desktop/README.md) explains how the app works.

### Opening it the first time

Unless it was signed with an Apple Developer ID (see
`desktop/electron-builder.config.cjs`), macOS won't open a copy of the app
that was downloaded. Move it to Applications and open it once, then choose
*Open Anyway* in *System Settings › Privacy & Security*; or run
`xattr -dr com.apple.quarantine /Applications/Kioku.app`. A copy built on
the same Mac opens straight away.

### Where things are

The collection, its images and the backups are in
`~/Library/Application Support/Kioku/Collection` (*File › Show Collection in
Finder*), and the backend's log is in `~/Library/Logs/Kioku`.

## The mobile app

The app for iPhone and Android, in [mobile/](mobile/), opens your Kioku
server in a window of its own: it asks for the server's address the first
time, and from then on goes straight to it, with the server's own sign-in.
It is the web app, which already fits a phone's screen, so studying, adding
and browsing work as they do in a browser. Unlike the Mac app it keeps no
copy of the collection, so it needs a connection to the server.

The *Mobile app* workflow (`.github/workflows/mobile.yml`) builds an Android
APK on every push that changes the app; download it from the run's page,
under *Artifacts*, and open it on the phone. For an iPhone, open the project
in Xcode on a Mac and run it on the phone with your Apple account.
[mobile/README.md](mobile/README.md) has the steps, and explains how the app
works.

## Layout

```
backend/kioku/
  fields.py       Markdown rendering (maths, image sizes) and field storage
  search.py       plain-text search and sidebar filters
  store.py        the single open collection, behind a lock
  seed.py         the demo collection
  routes/         decks, review, browse, notes, stats, media and settings
  sync/           Anki's sync protocol for the server, and the Mac app's sync client
  desktop.py      the Mac app's backend
  mcp_server/     the optional MCP server and its sign-in
frontend/src/
  editor/         CodeMirror 6 field editor: source view, or live preview in place
  pages/          Decks, DeckOverview, Review, Add, Browse, Stats, Settings
  components/     card editor, card info, charts, command menu
  lib/            KaTeX rendering, API stores, keyboard handling, syncing
desktop/          the Mac app: an Electron shell around the backend, with Python bundled
mobile/           the iPhone and Android app: a Capacitor shell that opens a Kioku server
```

## License

MIT; see [LICENSE](LICENSE). Kioku depends on the
[`anki`](https://pypi.org/project/anki/) package, which is licensed under the
AGPL-3.0, so its terms also apply when you distribute Kioku together with it.

## About

Built largely with [Claude Code](https://claude.com/claude-code).

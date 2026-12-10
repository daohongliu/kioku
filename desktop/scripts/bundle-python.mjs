#!/usr/bin/env node
// Builds the Python that runs inside the desktop app: a standalone CPython
// (from python-build-standalone, checked against the hashes below) with
// Kioku's backend installed into it. electron-builder copies the result,
// python/<os>-<arch>, into the app as Resources/python.
//
//   node scripts/bundle-python.mjs [--arch arm64|x64]
//
// The backend serves the frontend from backend/kioku/static, so build the
// frontend first (npm --prefix ../frontend run build). Dependencies are
// pinned by python-constraints.txt. The arch defaults to this machine's;
// another arch works only where this machine can run its Python (an Intel
// build on Apple silicon needs Rosetta).

import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  cpSync,
  createReadStream,
  createWriteStream,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  renameSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import path from "node:path";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import { fileURLToPath } from "node:url";

const RELEASE = "20251031";
const PYTHON = "3.13.9";
const BUILDS = {
  "darwin-arm64": ["aarch64-apple-darwin", "6924bd5fbf74dba25cf733a91deebe313e91f26f261aec8c1d0dc4cb8a9d8738"],
  "darwin-x64": ["x86_64-apple-darwin", "b79e2e45b38cf4c8743c61745fe33de95912866d8d81bd97ddff3477098420f9"],
  "linux-arm64": ["aarch64-unknown-linux-gnu", "0cbb7b12215e000224f0834543ab4ad02d88c9b772198e2ab80311aff6dbc294"],
  "linux-x64": ["x86_64-unknown-linux-gnu", "a35c4aea02b5caae0c1fc767c8117db515cd5abdbcd7b0b417e3f815190a04a8"],
  "win32-x64": ["x86_64-pc-windows-msvc", "3cdf2ad27fdeea2592b63e5a658aa65733b028a55332fa1aa27be4ce8aef96c0"],
};
// The names electron-builder gives platforms in ${os}.
const OS_NAMES = { darwin: "mac", linux: "linux", win32: "win" };

// Parts of Python the app never uses: Tk, IDLE, headers, manuals and the
// interpreter's own test modules. Relative to the Python folder.
const UNUSED = [
  "include",
  "share",
  "lib/pkgconfig",
  "lib/itcl4.2.4",
  "lib/thread2.8.9",
  "lib/tcl8",
  "lib/tcl8.6",
  "lib/tk8.6",
  "lib/libtcl8.6.so",
  "lib/libtk8.6.so",
  "lib/libtcl8.6.dylib",
  "lib/libtk8.6.dylib",
  "lib/python3.13/ensurepip",
  "lib/python3.13/idlelib",
  "lib/python3.13/pydoc_data",
  "lib/python3.13/tkinter",
  "lib/python3.13/turtledemo",
];
const UNUSED_MODULES = /^(_tkinter|_ctypes_test|_test\w*|_xxtestfuzz|xxlimited\w*|xxsubtype)\./;

const desktop = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repo = path.dirname(desktop);
const arch = option("--arch") ?? process.arch;
const platform = process.platform;
const build = BUILDS[`${platform}-${arch}`];
if (!build) fail(`There is no Python build here for ${platform} on ${arch}.`);
const [triple, expected] = build;

if (!existsSync(path.join(repo, "backend", "kioku", "static", "index.html"))) {
  fail("Build the frontend first: npm --prefix ../frontend run build");
}

const folder = path.join(desktop, "python");
const dest = path.join(folder, `${OS_NAMES[platform]}-${arch}`);
mkdirSync(folder, { recursive: true });

// 1. The standalone Python, downloaded once and checked.
const asset = `cpython-${PYTHON}+${RELEASE}-${triple}-install_only_stripped.tar.gz`;
const downloads = path.join(folder, ".downloads");
const archive = path.join(downloads, asset);
mkdirSync(downloads, { recursive: true });
if (!existsSync(archive)) {
  const url = `https://github.com/astral-sh/python-build-standalone/releases/download/${RELEASE}/${encodeURIComponent(asset)}`;
  console.log(`Downloading ${asset}`);
  const response = await fetch(url);
  if (!response.ok) fail(`Downloading ${url} failed: ${response.status}`);
  const partial = `${archive}.partial`;
  await pipeline(Readable.fromWeb(response.body), createWriteStream(partial));
  const digest = await sha256(partial);
  if (digest !== expected) fail(`${asset} has the wrong SHA-256 (${digest}); it was left at ${partial}.`);
  renameSync(partial, archive);
} else if ((await sha256(archive)) !== expected) {
  fail(`${archive} has the wrong SHA-256. Delete it, and run this again.`);
}

// 2-6 happen in a folder of their own, so that a failure leaves the last good build alone.
const staging = mkdtempSync(path.join(folder, ".staging-"));
try {
  const version = assemble(staging);
  rmSync(dest, { recursive: true, force: true });
  renameSync(path.join(staging, "python"), dest);
  console.log(`Kioku ${version} on Python ${PYTHON} is ready in ${path.relative(desktop, dest)}.`);
} finally {
  rmSync(staging, { recursive: true, force: true });
}

function assemble(staging) {
  // 2. Unpacked.
  execFileSync("tar", ["-xzf", archive, "-C", staging], { stdio: "inherit" });
  const root = path.join(staging, "python");
  const python = platform === "win32" ? path.join(root, "python.exe") : path.join(root, "bin", "python3");
  const lib = platform === "win32" ? path.join(root, "Lib") : path.join(root, "lib", "python3.13");

  // 3. The backend, built from a copy of its source so that the build
  // leaves nothing in the repository. Python runs isolated (-I) throughout,
  // so that packages installed for this machine's own Pythons stay out of it.
  const source = path.join(staging, "backend");
  cpSync(path.join(repo, "backend"), source, {
    recursive: true,
    filter: (src) => !/(__pycache__|\.egg-info|[\\/]tests|[\\/]build|\.pytest_cache)$/.test(src),
  });
  const pip = ["-I", "-m", "pip", "--disable-pip-version-check"];
  const constraints = path.join(desktop, "python-constraints.txt");
  const quiet = ["--root-user-action=ignore"];
  run(python, [...pip, "install", ...quiet, "--no-warn-script-location", "--no-compile", "--constraint", constraints, source]);
  run(python, [...pip, "uninstall", ...quiet, "--yes", "pip"]);

  // 4. What the app never uses goes, the packages' command-line scripts among it
  // (their first lines name the Python in this staging folder).
  for (const part of UNUSED) rmSync(path.join(root, part), { recursive: true, force: true });
  // The interpreter's build settings (config-3.13-darwin and the like), for compiling C extensions.
  for (const name of readdirSync(lib)) {
    if (name.startsWith("config-3.13")) rmSync(path.join(lib, name), { recursive: true, force: true });
  }
  const bin = path.join(root, "bin");
  if (existsSync(bin)) {
    for (const name of readdirSync(bin)) if (!/^python3?(\.\d+)?$/.test(name)) rmSync(path.join(bin, name));
  }
  const dynload = path.join(lib, "lib-dynload");
  if (existsSync(dynload)) {
    for (const name of readdirSync(dynload)) if (UNUSED_MODULES.test(name)) rmSync(path.join(dynload, name));
  }

  // Some Linux wheels (zstandard's, for one) keep their debugging symbols.
  if (platform === "linux") {
    const libraries = execFileSync("find", [lib, "-name", "*.so"], { encoding: "utf8" }).split("\n").filter(Boolean);
    run("strip", ["--strip-debug", ...libraries]);
  }

  // 5. Compiled once, here: the app's files are read-only and signed, so
  // Python must be able to use these as they are, whatever their dates.
  run(python, ["-I", "-m", "compileall", "-q", "-f", "-j", "0", "--invalidation-mode", "unchecked-hash", lib]);

  // 6. A last check that the backend starts.
  const check = "import kioku.app, kioku.desktop; print(kioku.__version__)";
  const version = execFileSync(python, ["-I", "-B", "-c", check], { encoding: "utf8" }).trim();
  const about = { kioku: version, python: PYTHON, build: `${RELEASE}/${triple}` };
  writeFileSync(path.join(root, "kioku-python.json"), JSON.stringify(about, null, 2) + "\n");
  return version;
}

/* ------------------------------- helpers ------------------------------- */

function option(name) {
  const i = process.argv.indexOf(name);
  return i === -1 ? undefined : process.argv[i + 1];
}

function run(command, args) {
  execFileSync(command, args, { stdio: "inherit" });
}

async function sha256(file) {
  const hash = createHash("sha256");
  await pipeline(createReadStream(file), hash);
  return hash.digest("hex");
}

function fail(message) {
  console.error(message);
  process.exit(1);
}

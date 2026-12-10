import { ChildProcess, spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { EventEmitter } from "node:events";
import { createWriteStream, mkdirSync, readFileSync, renameSync, statSync, WriteStream } from "node:fs";
import path from "node:path";
import readline from "node:readline";

/**
 * Kioku's Python backend, run as a child process.
 *
 * It is the same FastAPI app as the server, started with `python -m kioku
 * desktop`, serving a collection of its own on 127.0.0.1 and a port the
 * system picks. It prints one line of JSON once it is listening, answers
 * only requests that carry this launch's token, and shuts down when its
 * standard input closes, so it cannot outlive the app even if the app is
 * killed.
 */

export interface BackendOptions {
  /** The Python interpreter, with Kioku installed. */
  python: string;
  /** The folder for the collection, its media and backups. */
  dataDir: string;
  /** Where the backend's own messages go. */
  logFile: string;
  /** The name the Kioku server shows for this computer. */
  deviceName: string;
}

export class BackendError extends Error {
  constructor(
    message: string,
    readonly log: string,
  ) {
    super(message);
  }
}

const START_TIMEOUT = 90_000;
const STOP_TIMEOUT = 8_000;
const LOG_LIMIT = 2_000_000;

export class Backend extends EventEmitter<{ exit: [BackendError] }> {
  readonly token = randomBytes(32).toString("base64url");
  port = 0;
  private child: ChildProcess | null = null;
  private log: WriteStream | null = null;
  private stopping = false;

  constructor(readonly options: BackendOptions) {
    super();
  }

  get url() {
    return `http://127.0.0.1:${this.port}`;
  }

  get running() {
    return this.child !== null && !this.stopping;
  }

  /** Start the backend and wait until it listens. */
  start(): Promise<void> {
    const { python, dataDir, logFile, deviceName } = this.options;
    mkdirSync(path.dirname(logFile), { recursive: true });
    rotate(logFile);
    this.log = createWriteStream(logFile, { flags: "a" });
    this.log.write(`\n--- ${new Date().toISOString()} starting ${python}\n`);

    const env: NodeJS.ProcessEnv = {
      ...process.env,
      KIOKU_DESKTOP_TOKEN: this.token,
      KIOKU_DEVICE_NAME: deviceName,
      PYTHONUNBUFFERED: "1",
      PYTHONDONTWRITEBYTECODE: "1",
    };
    // Settings meant for a server, or for another Python, stay out.
    for (const name of ["PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "KIOKU_COLLECTION", "KIOKU_DATA"]) delete env[name];

    // -I keeps out the user's site-packages and the current folder.
    const child = spawn(python, ["-I", "-B", "-m", "kioku", "desktop", "--data-dir", dataDir, "--watch-stdin"], {
      env,
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true,
    });
    this.child = child;
    child.stderr!.pipe(this.log, { end: false });

    return new Promise((resolve, reject) => {
      // Settled once the backend is ready or has failed to start.
      let settled = false;
      const fail = (message: string) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        this.stop();
        reject(new BackendError(message, this.tail()));
      };
      const timer = setTimeout(() => fail("Kioku took too long to start."), START_TIMEOUT);

      const lines = readline.createInterface({ input: child.stdout! });
      lines.on("line", (line) => {
        if (settled) {
          this.log?.write(line + "\n");
          return;
        }
        try {
          const message = JSON.parse(line);
          if (message.ready) {
            settled = true;
            clearTimeout(timer);
            this.port = message.port;
            resolve();
            return;
          }
        } catch {
          /* not the ready line */
        }
        this.log?.write(line + "\n");
      });

      child.on("error", (err) => fail(`Kioku couldn't start its backend: ${err.message}`));
      child.on("exit", (code, signal) => {
        this.child = null;
        const how = signal ? `was stopped (${signal})` : `exited with status ${code}`;
        this.log?.write(`--- ${new Date().toISOString()} backend ${how}\n`);
        if (!settled) fail(`Kioku's backend ${how} while starting.`);
        else if (!this.stopping) this.emit("exit", new BackendError(`Kioku's backend ${how}.`, this.tail()));
      });
    });
  }

  /** A request to the backend, from the app itself. */
  async fetch(pathname: string, init: RequestInit = {}, timeoutMs = 15_000): Promise<Response> {
    const headers = new Headers(init.headers);
    headers.set("X-Kioku-Token", this.token);
    if (init.body && !headers.has("content-type")) headers.set("content-type", "application/json");
    return fetch(this.url + pathname, { ...init, headers, signal: AbortSignal.timeout(timeoutMs) });
  }

  /**
   * Shut the backend down: closing its standard input asks it to stop, and
   * it closes the collection (taking a last backup) before it exits.
   */
  stop(): Promise<void> {
    const child = this.child;
    this.stopping = true;
    if (!child) return Promise.resolve();
    return new Promise((resolve) => {
      const done = () => {
        clearTimeout(kill);
        this.log?.end();
        resolve();
      };
      if (child.exitCode !== null || child.signalCode !== null) return done();
      child.once("exit", done);
      child.stdin?.end();
      const kill = setTimeout(() => {
        child.kill("SIGTERM");
        setTimeout(() => child.kill("SIGKILL"), 3_000).unref();
      }, STOP_TIMEOUT);
    });
  }

  /** The end of the log, for an error message. */
  tail(lines = 30): string {
    try {
      const text = readFileSync(this.options.logFile, "utf8");
      return text.trimEnd().split("\n").slice(-lines).join("\n");
    } catch {
      return "";
    }
  }
}

/** Keep the log from growing without end: start afresh past a limit, keeping one old copy. */
function rotate(file: string) {
  try {
    if (statSync(file).size > LOG_LIMIT) renameSync(file, file + ".1");
  } catch {
    /* no log yet */
  }
}

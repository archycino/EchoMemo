import { expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { rm } from "node:fs/promises";
import { createServer } from "node:net";
import { resolve } from "node:path";

// Closing stdin asks the actual Python process to stop like Ctrl+C. Killing the
// Windows virtualenv launcher can return while the worker still holds the library.
const foreground = `
import _thread, os, threading
from echomemo.cli import main

def stop_on_close():
    os.read(0, 1)
    _thread.interrupt_main()

threading.Thread(target=stop_on_close, daemon=True).start()
raise SystemExit(main())
`;

export async function panelTest(home) {
  const python =
    process.env.ECHO_PYTHON ||
    resolve(
      "../.venv",
      process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
    );
  const socket = createServer().listen(0, "127.0.0.1");
  await once(socket, "listening");
  const port = socket.address().port;
  await new Promise((done) => socket.close(done));
  const url = `http://127.0.0.1:${port}`;
  const env = {
    ...process.env,
    ECHOMEMO_PORT: String(port),
    LOCALAPPDATA: home,
    XDG_STATE_HOME: home,
    PYTHONUTF8: "1",
  };

  let server, closed;
  async function start(config, ...others) {
    const extra = others.flatMap((file) => ["--also-config", file]);
    server = spawn(
      python,
      ["-c", foreground, "serve", "--config", config, ...extra],
      { env, stdio: ["pipe", "ignore", "inherit"] },
    );
    closed = once(server, "close");
    await expect
      .poll(
        () =>
          fetch(url + "/health")
            .then((r) => r.status)
            .catch(() => 0),
        { timeout: 30000 },
      )
      .toBe(200);
  }

  async function close() {
    if (server) {
      server.stdin.end();
      expect(await closed).toEqual([0, null]);
    }
    await rm(home, { recursive: true, force: true, maxRetries: 4 });
  }
  return { python, env, url, start, close };
}

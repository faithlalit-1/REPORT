#!/usr/bin/env python3
"""Tiny localhost helper for RECORD's "Go" button.

The browser cannot open Finder/Explorer by itself, so record.html pings this
small server, which reveals (and selects) the file in the native file manager:
  - macOS   -> open -R <file>     (Finder)
  - Windows -> explorer /select,  (File Explorer)
  - Linux   -> xdg-open <folder>  (no universal "select")

Run it from the RECORD folder and leave the window open:
    python3 reveal-helper.py
Then use the Go button in record.html. Press Ctrl+C to stop.

Safety: only paths inside this RECORD folder can be revealed, and it only ever
"reveals" files (it never opens/executes them).

It also powers the terminal panel on the right side of record.html: a real
shell (PTY) started in the folder being browsed - the active tab's folder
(html/, text/, sql/, word/, excel/) plus whatever is picked in the Folder
dropdown - so `codex` or `claude` can be run right next to the records.
Each folder gets its own shell. On Windows this needs:  pip install pywinpty

Terminal safety: the shell is only reachable through the /terminal page this
helper serves itself. Every terminal request must carry a random per-run token
that is embedded in that page (other websites cannot read it), and the Host
header must be 127.0.0.1/localhost (blocks DNS rebinding). The page accepts
exactly one message from the page embedding it: which tab folder to show.
"""
import codecs
import hmac
import json
import os
import platform
import queue
import secrets
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# On Windows the console defaults to a legacy code page (e.g. cp1252) that
# cannot encode non-ASCII characters. The RECORD folder name contains emoji,
# so printing its path would crash with UnicodeEncodeError. Force UTF-8 output
# (and never crash on a stray character) on every platform.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

PORT = int(os.environ.get("RECORD_HELPER_PORT", "47615"))
ROOT = os.path.dirname(os.path.abspath(__file__))
IS_WINDOWS = platform.system() == "Windows"

# ---------------------------------------------------------------- terminal --
TOKEN = secrets.token_urlsafe(24)
# record.html tab key -> folder the tab's terminal starts in
TERMINAL_DIRS = {
    key: os.path.join(ROOT, name)
    for key, name in (("html", "html"), ("text", "text"), ("sql", "sql"),
                      ("docx", "word"), ("excel", "excel"))
}
STATIC = {
    "xterm.js": "text/javascript",
    "xterm.css": "text/css",
    "addon-fit.js": "text/javascript",
}
SCROLLBACK_CHARS = 256 * 1024


class WindowsPty:
    def __init__(self, cwd, rows, cols):
        from winpty import PtyProcess  # pip install pywinpty
        shell = os.environ.get("RECORD_TERMINAL_SHELL") or "powershell.exe -NoLogo"
        self.proc = PtyProcess.spawn(shell, cwd=cwd, dimensions=(rows, cols))

    def read(self):
        """Return text, or None once the shell has exited."""
        try:
            return self.proc.read(4096)
        except Exception:  # noqa: BLE001 - EOFError / closed socket
            return None

    def write(self, text):
        self.proc.write(text)

    def resize(self, rows, cols):
        self.proc.setwinsize(rows, cols)

    def kill(self):
        try:
            self.proc.terminate(force=True)
        except Exception:  # noqa: BLE001
            pass


class PosixPty:
    def __init__(self, cwd, rows, cols):
        import pty
        shell = os.environ.get("RECORD_TERMINAL_SHELL") or os.environ.get("SHELL") or "/bin/bash"
        self.pid, self.fd = pty.fork()
        if self.pid == 0:  # child: becomes the shell
            try:
                os.chdir(cwd)
                os.environ["TERM"] = "xterm-256color"
                os.execvp(shell, [shell])
            finally:
                os._exit(127)
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.resize(rows, cols)

    def read(self):
        try:
            data = os.read(self.fd, 4096)
        except OSError:
            data = b""
        if not data:
            try:
                os.waitpid(self.pid, 0)
            except OSError:
                pass
            return None
        return self.decoder.decode(data)

    def write(self, text):
        os.write(self.fd, text.encode("utf-8"))

    def resize(self, rows, cols):
        import fcntl
        import struct
        import termios
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def kill(self):
        import signal
        try:
            os.kill(self.pid, signal.SIGHUP)
        except OSError:
            pass


class Session:
    """One shell per tab folder. It outlives page reloads; output is kept in a
    scrollback buffer and replayed to whoever (re)connects."""

    def __init__(self, cwd):
        self.cwd = cwd
        self.lock = threading.Lock()
        self.pty = None
        self.alive = False
        self.generation = 0
        self.size = (30, 100)
        self.chunks = []
        self.buffered = 0
        self.subscribers = set()

    def _spawn(self):  # caller holds the lock
        os.makedirs(self.cwd, exist_ok=True)
        self.generation += 1
        self.chunks, self.buffered = [], 0
        pty_class = WindowsPty if IS_WINDOWS else PosixPty
        self.pty = pty_class(self.cwd, *self.size)
        self.alive = True
        threading.Thread(target=self._pump, args=(self.pty, self.generation), daemon=True).start()

    def _pump(self, pty, generation):
        while True:
            text = pty.read()
            if text is None:
                break
            if text:
                self._publish(generation, "data", text)
        self._publish(generation, "exit", "")

    def _publish(self, generation, kind, text):
        with self.lock:
            if generation != self.generation:
                return  # output of a shell that was already replaced
            if kind == "exit":
                self.alive = False
            else:
                self.chunks.append(text)
                self.buffered += len(text)
                while self.buffered > SCROLLBACK_CHARS and len(self.chunks) > 1:
                    self.buffered -= len(self.chunks.pop(0))
            for subscriber in self.subscribers:
                subscriber.put((kind, text))

    def subscribe(self):
        with self.lock:
            if not self.alive:
                self._spawn()
            events = queue.Queue()
            events.put(("reset", ""))
            if self.chunks:
                events.put(("replay", "".join(self.chunks)))
            self.subscribers.add(events)
            return events

    def unsubscribe(self, events):
        with self.lock:
            self.subscribers.discard(events)

    def restart(self):
        with self.lock:
            old = self.pty
            self._spawn()
            for subscriber in self.subscribers:
                subscriber.put(("reset", ""))
        if old:
            old.kill()

    def write(self, text):
        with self.lock:
            pty = self.pty if self.alive else None
        if pty:
            pty.write(text)

    def resize(self, rows, cols):
        with self.lock:
            self.size = (rows, cols)
            pty = self.pty if self.alive else None
        if pty:
            pty.resize(rows, cols)

    def kill(self):
        with self.lock:
            self.generation += 1
            self.alive = False
            pty, self.pty = self.pty, None
        if pty:
            pty.kill()


SESSIONS = {}  # folder path -> Session, created on first use
SESSIONS_LOCK = threading.Lock()


def terminal_cwd(key, folder):
    """Folder for tab `key` + the folder picked in the Folder dropdown ("" = the
    tab's own folder). None unless it is an existing folder inside that tab."""
    base = TERMINAL_DIRS.get(key)
    if base is None:
        return None
    parts = [part for part in folder.replace("\\", "/").split("/") if part]
    if any(part in {".", ".."} or ":" in part for part in parts):
        return None
    os.makedirs(base, exist_ok=True)
    path = os.path.realpath(os.path.join(base, *parts))
    try:
        inside = os.path.commonpath([os.path.realpath(base), path]) == os.path.realpath(base)
    except ValueError:
        inside = False
    return path if inside and os.path.isdir(path) else None


def session_for(cwd):
    with SESSIONS_LOCK:
        if cwd not in SESSIONS:
            SESSIONS[cwd] = Session(cwd)
        return SESSIONS[cwd]


def close_session(cwd):
    with SESSIONS_LOCK:
        session = SESSIONS.pop(cwd, None)
    if session:
        session.kill()


def terminal_problem():
    """Why the terminal cannot run here, or None when it can."""
    if IS_WINDOWS:
        try:
            import winpty  # noqa: F401
        except ImportError:
            return "The terminal needs the pywinpty package. Run:  pip install pywinpty  and restart the helper."
    return None


TERMINAL_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<title>RECORD terminal</title>
<link rel="stylesheet" href="/term/static/xterm.css" />
<style>
  html, body { height: 100%; margin: 0; background: #11151c; color: #e8eaf0;
               font: 13px system-ui, -apple-system, "Segoe UI", sans-serif; }
  body { display: flex; flex-direction: column; }
  #bar { display: flex; align-items: center; gap: .4rem; padding: .35rem .5rem;
         border-bottom: 1px solid #2b333f; }
  #cwd { flex: 1; min-width: 0; color: #9aa3b2; overflow: hidden; white-space: nowrap;
         text-overflow: ellipsis; direction: rtl; text-align: left;
         font-family: ui-monospace, Consolas, Menlo, monospace; }
  button { font: inherit; color: #e8eaf0; background: #1a2029; border: 1px solid #2b333f;
           border-radius: 6px; padding: .25rem .6rem; cursor: pointer; }
  button:hover { border-color: #4f86ff; }
  #terms { flex: 1; min-height: 0; position: relative; }
  .term { position: absolute; inset: 6px; display: none; }
  .term.on { display: block; }
  .xterm-viewport { scrollbar-color: #2b333f #11151c; }
  #msg { padding: 1rem; color: #ffd27a; white-space: pre-wrap; }
</style>
</head>
<body>
<div id="bar">
  <span id="cwd"></span>
  <button type="button" data-run="codex" title="Run codex in this folder">codex</button>
  <button type="button" data-run="claude" title="Run Claude Code in this folder">claude</button>
  <button type="button" id="restart" title="Kill this shell and start a fresh one">Restart</button>
</div>
<div id="msg" hidden></div>
<div id="terms"></div>
<script src="/term/static/xterm.js"></script>
<script src="/term/static/addon-fit.js"></script>
<script>
(() => {
  const TOKEN = "__TOKEN__";
  const DIRS = __DIRS__;
  const PROBLEM = __PROBLEM__;
  const SEP = __SEP__;
  const host = document.getElementById("terms");
  const msg = document.getElementById("msg");
  const cwd = document.getElementById("cwd");
  const terms = {};
  let current = null;

  if (PROBLEM || typeof Terminal === "undefined") {
    msg.hidden = false;
    msg.textContent = PROBLEM || "xterm.js is missing from the vendor/xterm folder.";
    return;
  }

  const url = (path, t, extra) =>
    path + "?dir=" + encodeURIComponent(t.dir) + "&folder=" + encodeURIComponent(t.folder) +
    "&token=" + TOKEN + (extra || "");
  const post = (path, t, extra, body) =>
    fetch(url(path, t, extra), { method: "POST", body: body || "" }).catch(() => {});

  // Keystrokes go out one request at a time so they can never arrive reordered.
  async function flush(t) {
    if (t.sending) return;
    t.sending = true;
    while (t.pending) {
      const data = t.pending;
      t.pending = "";
      await post("/term/input", t, "", data);
    }
    t.sending = false;
  }
  function send(t, data) {
    if (t.dead) { post("/term/restart", t); return; }
    t.pending += data;
    flush(t);
  }
  function fit(t) {
    if (!t.el.classList.contains("on")) return;
    try { t.fitAddon.fit(); } catch (_) {}
    post("/term/resize", t, "&rows=" + t.term.rows + "&cols=" + t.term.cols);
  }

  function create(dir, folder) {
    const el = document.createElement("div");
    el.className = "term on";
    host.appendChild(el);
    const term = new Terminal({
      cursorBlink: true, fontSize: 13, scrollback: 5000,
      fontFamily: '"Cascadia Mono", Consolas, Menlo, monospace',
      theme: { background: "#11151c" },
    });
    const fitAddon = new FitAddon.FitAddon();
    term.loadAddon(fitAddon);
    term.open(el);
    // `used` = the user typed/pasted/ran something here. Untouched shells are
    // closed when you move to another folder; used ones keep running.
    const t = { dir, folder, el, term, fitAddon, pending: "", sending: false, dead: false, used: false };
    el.addEventListener("paste", () => { t.used = true; }, true);
    // Let the browser handle Ctrl+V (paste) and Ctrl+C when text is selected (copy).
    term.attachCustomKeyEventHandler((e) => {
      if (e.type === "keydown") t.used = true;
      if (e.type !== "keydown" || !e.ctrlKey || e.altKey) return true;
      const k = e.key.toLowerCase();
      if (k === "v") return false;
      if (k === "c" && term.hasSelection()) return false;
      return true;
    });
    term.onData((data) => { if (!t.replaying) send(t, data); });
    const stream = t.stream = new EventSource(url("/term/stream", t));
    stream.onmessage = (e) => {
      const m = JSON.parse(e.data);
      if (m.t === "reset") { term.reset(); t.dead = false; fit(t); }
      else if (m.t === "data") term.write(m.d);
      else if (m.t === "replay") {
        // Old output contains terminal queries the shell already got answers to;
        // answering them again would show up as junk typed at the prompt.
        t.replaying = true;
        term.write(m.d, () => { t.replaying = false; });
      }
      else if (m.t === "exit") {
        t.dead = true;
        term.write("\r\n\x1b[33m[shell exited — press any key to start a new one]\x1b[0m\r\n");
      }
    };
    stream.onerror = async () => {
      // CLOSED = the helper answered but refused us (otherwise the browser just retries).
      if (stream.readyState !== EventSource.CLOSED) return;
      const probe = await fetch(url("/term/resize", t, "&rows=30&cols=100"), { method: "POST" })
        .catch(() => null);
      // 403: the helper was restarted and this page holds its old token.
      if (probe && probe.status === 403) setTimeout(() => location.reload(), 1500);
      else term.write("\r\n\x1b[33m[could not open a shell in this folder]\x1b[0m\r\n");
    };
    return t;
  }

  function show(dir, folder, focus) {
    if (!Object.prototype.hasOwnProperty.call(DIRS, dir)) return;
    const id = dir + "\n" + folder;
    if (id === current) return;
    const previous = terms[current];
    if (previous && !previous.used) {  // never touched: don't leave an idle shell behind
      previous.stream.close();
      post("/term/close", previous);
      previous.term.dispose();
      previous.el.remove();
      delete terms[current];
    }
    current = id;
    const path = DIRS[dir] + (folder ? SEP + folder.split("/").join(SEP) : "");
    cwd.textContent = "‎" + path;
    cwd.title = path;
    for (const k in terms) terms[k].el.classList.remove("on");
    const t = terms[id] || (terms[id] = create(dir, folder));
    t.el.classList.add("on");
    fit(t);
    if (focus) t.term.focus();  // not on tab switches: keep focus in the record list
  }

  document.querySelectorAll("[data-run]").forEach((btn) => btn.addEventListener("click", () => {
    const t = terms[current];
    if (!t || t.dead) return;
    t.used = true;
    send(t, btn.dataset.run + "\r");
    t.term.focus();
  }));
  document.getElementById("restart").addEventListener("click", () => {
    const t = terms[current];
    if (!t) return;
    post("/term/restart", t);
    t.term.focus();
  });
  new ResizeObserver(() => { if (terms[current]) fit(terms[current]); }).observe(host);

  // The only thing the embedding page may tell us: which tab + folder to show.
  // (The helper checks that the folder really exists inside that tab's folder.)
  window.addEventListener("message", (e) => {
    if (e.source !== window.parent || !e.data || e.data.type !== "record-dir") return;
    if (typeof e.data.dir === "string" && typeof e.data.folder === "string") {
      show(e.data.dir, e.data.folder, false);
    }
  });

  const params = new URLSearchParams(location.search);
  const wanted = params.get("dir");
  show(Object.prototype.hasOwnProperty.call(DIRS, wanted) ? wanted : "html", params.get("folder") || "", false);
})();
</script>
</body>
</html>
"""


def reveal(path):
    system = platform.system()
    if system == "Darwin":
        subprocess.run(["open", "-R", path], check=False)
    elif system == "Windows":
        # Use the full path to explorer.exe: the Microsoft Store build of Python
        # can't resolve a bare "explorer" on its search path (raises WinError 2).
        explorer = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe")
        subprocess.run([explorer, "/select,", os.path.normpath(path)], check=False)
    else:
        target = path if os.path.isdir(path) else os.path.dirname(path)
        subprocess.run(["xdg-open", target], check=False)


def _inside_root(path):
    try:
        return os.path.commonpath([ROOT, path]) == ROOT
    except ValueError:
        return False


class Handler(BaseHTTPRequestHandler):
    def _send(self, code=200, body=b"ok"):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.end_headers()

    # ------------------------------------------------------------ terminal --
    def _plain(self, code, body=b"", content_type="text/plain; charset=utf-8"):
        """Reply WITHOUT CORS headers: terminal routes are same-origin only."""
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        for start in range(0, len(body), 65536):
            self.wfile.write(body[start:start + 65536])

    def _local_host(self):
        return self.headers.get("Host", "") in {"127.0.0.1:%d" % PORT, "localhost:%d" % PORT}

    def _session(self, query):
        """The session a terminal request addresses, or None after replying with an error."""
        token = (query.get("token") or [""])[0]
        if not hmac.compare_digest(token.encode(), TOKEN.encode()):
            self._plain(403, "bad token")
            return None
        cwd = terminal_cwd((query.get("dir") or [""])[0], (query.get("folder") or [""])[0])
        if cwd is None:
            self._plain(404, "unknown folder")
            return None
        return session_for(cwd)

    def _terminal_page(self):
        page = (TERMINAL_PAGE
                .replace("__TOKEN__", TOKEN)
                .replace("__DIRS__", json.dumps(TERMINAL_DIRS))
                .replace("__SEP__", json.dumps(os.sep))
                .replace("__PROBLEM__", json.dumps(terminal_problem())))
        self._plain(200, page, "text/html; charset=utf-8")

    def _static(self, name):
        content_type = STATIC.get(name)
        path = os.path.join(ROOT, "vendor", "xterm", name)
        if not content_type or not os.path.isfile(path):
            return self._plain(404, "not found")
        with open(path, "rb") as handle:
            self._plain(200, handle.read(), content_type + "; charset=utf-8")

    def _stream(self, session):
        try:
            events = session.subscribe()
        except Exception as exc:  # noqa: BLE001 - e.g. the shell could not start
            return self._plain(500, str(exc))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            while True:
                try:
                    kind, text = events.get(timeout=15)
                    line = "data: " + json.dumps({"t": kind, "d": text}) + "\n\n"
                except queue.Empty:
                    line = ": keep-alive\n\n"  # also notices a closed browser tab
                self.wfile.write(line.encode("utf-8"))
        except OSError:
            pass
        finally:
            session.unsubscribe(events)

    def _terminal_get(self, parsed):
        if not self._local_host():
            return self._plain(403, "bad host")
        if parsed.path == "/terminal":
            return self._terminal_page()
        if parsed.path.startswith("/term/static/"):
            return self._static(parsed.path[len("/term/static/"):])
        if parsed.path == "/term/stream":
            session = self._session(urllib.parse.parse_qs(parsed.query))
            return self._stream(session) if session else None
        return self._plain(404, "not found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if not self._local_host():
            return self._plain(403, "bad host")
        query = urllib.parse.parse_qs(parsed.query)
        session = self._session(query)
        if session is None:
            return None
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8", "replace") if length > 0 else ""
            if parsed.path == "/term/input":
                session.write(body)
            elif parsed.path == "/term/resize":
                rows = max(2, min(500, int(query["rows"][0])))
                cols = max(2, min(1000, int(query["cols"][0])))
                session.resize(rows, cols)
            elif parsed.path == "/term/restart":
                session.restart()
            elif parsed.path == "/term/close":
                close_session(session.cwd)
            else:
                return self._plain(404, "not found")
        except (KeyError, ValueError):
            return self._plain(400, "bad request")
        except Exception as exc:  # noqa: BLE001
            return self._plain(500, str(exc))
        return self._plain(200, "ok")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/terminal" or parsed.path.startswith("/term/"):
            return self._terminal_get(parsed)
        if parsed.path == "/ping":
            return self._send(200, b"record-reveal-helper")
        if parsed.path != "/reveal":
            return self._send(404, b"not found")
        raw = (urllib.parse.parse_qs(parsed.query).get("path") or [""])[0]
        path = os.path.abspath(raw)
        if not _inside_root(path):
            return self._send(403, b"path outside RECORD folder")
        if not os.path.exists(path):
            return self._send(404, b"file not found")
        try:
            reveal(path)
            return self._send(200, b"revealed")
        except Exception as exc:  # noqa: BLE001
            return self._send(500, str(exc))

    def log_message(self, *args):  # keep the console quiet
        pass


if __name__ == "__main__":
    print("RECORD reveal helper running at http://127.0.0.1:%d" % PORT)
    print("Watching folder: %s" % ROOT)
    print("Leave this window open, then use the Go button in record.html. Ctrl+C to stop.")
    print("Terminal panel: %s" % (terminal_problem() or "ready (Terminal button in record.html)"))
    try:
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        for _cwd in list(SESSIONS):
            close_session(_cwd)

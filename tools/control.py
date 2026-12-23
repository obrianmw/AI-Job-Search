"""
AI Job Search - server control. Started by server.cmd.

  window (server.cmd's default) the control window: the server's state, uptime and time (to the second), the live
                               system log, and the actions (Start / Stop / Restart / Open in browser / Change root
                               password / Pause or clear the log / Stop & exit)
  terminal                     the same as a live screen in this console
  start|stop|restart|status    does that one thing in the current console window

Every control except Open in browser needs the server root password. Leaving the control screen or closing the window
backs the server up and stops it. The server checks the password itself (jobs/services/control.py); it is given on the
server's input when starting, and to POST /api/server/stop when stopping. The browser is never opened by itself.

Standard library only. The server imports the password and file helpers from here, so both use the same rules.
"""
import collections
import getpass
import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT_NOTE = "AI Job Search server root password (hash only). Delete this file to choose a new one at the next start."
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

name = "AI Job Search server"
port = 8765
local_url = url = ""        # local_url avoids the slow failed try over IPv6 that "localhost" can cause on Windows
DATA = ROOT_FILE = MARKER_FILE = LOG_FILE = ""


def use_data(folder):
    """Everything the control reads and writes is in the server's own data folder."""
    global DATA, ROOT_FILE, MARKER_FILE, LOG_FILE
    DATA = os.path.abspath(os.path.join(ROOT, folder))
    ROOT_FILE = os.path.join(DATA, "server-root.properties")
    MARKER_FILE = os.path.join(DATA, "server-running.properties")
    LOG_FILE = os.path.join(DATA, "logs", "server.log")


use_data(os.environ.get("JOB_AGENTS_DATA", "data"))
window = None


# ------------------------------------------------------------------ key=value files

def load_props(path):
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def save_props(path, values, note):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("# " + note + "\n")
        for k, v in values.items():
            f.write("%s=%s\n" % (k, str(v).replace("\n", " ").replace("\r", " ")))
    os.replace(tmp, path)


def started_at():
    """When the running server started (data\\server-running.properties, written by the server), or None."""
    value = load_props(MARKER_FILE).get("startedAt")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None
    except ValueError:
        return None


def uptime_text(start):
    """How long the server has run, as 0d 00:00:00, counted from when it started."""
    secs = max(0, int((datetime.now(timezone.utc) - start).total_seconds()))
    return "%dd %02d:%02d:%02d" % (secs // 86400, secs % 86400 // 3600, secs % 3600 // 60, secs % 60)


def server_time_text():
    """This computer's date and time: the control program runs on the server, so it is the server's clock."""
    now = datetime.now().astimezone()
    return now.strftime("%a %d %b %Y  %H:%M:%S") + "  (UTC" + now.strftime("%z")[:3] + ":" + now.strftime("%z")[3:] + ")"


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------ talking to the running server

def running():
    try:
        with OPENER.open(local_url + "/api/health", timeout=3) as r:
            return r.status > 0
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False


def request_stop(password):
    """POST /api/server/stop. Returns None on success, or the reason it was refused."""
    req = urllib.request.Request(local_url + "/api/server/stop", data=json.dumps({"password": password}).encode(),
                                 headers={"Content-Type": "application/json", "X-Job-Search": "1"})
    try:
        with OPENER.open(req, timeout=15):
            return None
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "replace"))["error"]
        except (ValueError, KeyError):
            return "the server did not accept the request (code %d)" % e.code
    except OSError:
        return "the server did not answer"


# ------------------------------------------------------------------ starting the server

def launch_server(lines):
    """The server runs with its console window hidden and its output in data\\logs\\server.log."""
    python = os.path.join(os.path.dirname(sys.executable), os.path.basename(sys.executable).lower().replace("pythonw", "python"))
    args = [python, os.path.join(ROOT, "manage.py"), "serve", "--background", "--port", str(port)]
    env = dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1", JOB_AGENTS_DATA=DATA)
    with open(LOG_FILE, "a", encoding="utf-8") as log:
        p = subprocess.Popen(args, cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=log, stderr=log,
                             creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    # If the port is still being released the server exits first, so this write can fail - that is expected, we retry.
    try:
        p.stdin.write("".join(x + "\n" for x in lines).encode("utf-8"))
        p.stdin.close()
    except OSError:
        pass
    return p


def start_server(lines):
    """Launches the server, feeding it the password on its input. Waits until it answers or fails.
    A just-stopped server can still be releasing its port for a moment, so such a launch is retried a few times."""
    if lines is None:
        return                  # cancelled
    if running():
        say("The server is already running: " + url)
        return
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    for attempt in range(1, 5):
        say("Starting..." if attempt == 1 else "Starting (the port is still being released)...")
        p = launch_server(lines)
        for _ in range(60):
            if p.poll() is not None or running():
                break
            time.sleep(0.5)
        if running():
            say("Server running in the background: " + url)
            return
        tail = log_tail()
        if ("already in use" in tail) and attempt < 4:
            time.sleep(1.5)
            continue
        raise RuntimeError("The server did not start. Check the root password." + ("\n" + tail if tail else ""))


def stop_server(password):
    if password is None:
        return
    if not running():
        say("The server is not running.")
        return
    why = request_stop(password)
    if why is not None:
        raise RuntimeError(why)
    say("Backing up the whole system, then stopping...")
    started = time.time()
    while time.time() - started < 30 * 60:          # the closing backup of a large database can take a while
        if not running():
            say("Backup done. Server stopped.")
            return
        time.sleep(1)
    raise RuntimeError("The server accepted the password but is still answering after 30 minutes. Check data\\logs\\server.log.")


# ------------------------------------------------------------------ root password (change / verify)

def hash_password(password, salt_hex):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8", "replace"), bytes.fromhex(salt_hex), 100000, 32).hex()


def verify(password):
    try:
        if not os.path.exists(ROOT_FILE):
            return False
        p = load_props(ROOT_FILE)
        return hmac.compare_digest(hash_password(password, p.get("salt", "")).encode(), p.get("hash", "").encode())
    except Exception:
        return False


def policy_problem(p):
    if len(p) < 12:
        return "at least 12 characters"
    if not re.search("[A-Z]", p) or not re.search("[a-z]", p):
        return "upper- and lower-case letters"
    if not re.search("[0-9]", p):
        return "a number"
    if not re.search("[^A-Za-z0-9]", p):
        return "a symbol"
    return None


def write_root_password(password):
    """Writes the hash file the server reads (PBKDF2-SHA256)."""
    salt = secrets.token_hex(16)
    save_props(ROOT_FILE, {"algorithm": "PBKDF2WithHmacSHA256", "iterations": 100000, "salt": salt, "hash": hash_password(password, salt),
                           "setAt": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")}, ROOT_NOTE)


# ------------------------------------------------------------------ the control window

# The dashboard's colours, so the window's messages look like the rest of the system.
INK, SOFT, PAPER, EDGE, BRAND, GOLD, BAD = "#17231F", "#56655F", "#FFFFFF", "#8A9A94", "#123F38", "#F4C84A", "#A3341F"


def popup(root, heading, text="", ok="OK", cancel=None, secret=False, warning=False):
    """A message or question in the system's design. Returns what was typed when `secret`, otherwise True; None when cancelled."""
    import tkinter as tk
    answer = []
    d = tk.Toplevel(root, background=PAPER)
    d.withdraw()
    d.title(name)
    d.resizable(False, False)
    d.transient(root)
    scale = root.winfo_fpixels("1i") / 96
    px = lambda n: round(n * scale)
    top = BAD if warning else BRAND
    tk.Label(d, text=heading, background=top, foreground="#FFFFFF", font=("Bahnschrift", 13), anchor="w", justify="left", padx=px(20), pady=px(12), wraplength=px(400)).pack(fill="x")
    tk.Frame(d, background=GOLD, height=px(3)).pack(fill="x")
    body = tk.Frame(d, background=PAPER, padx=px(20), pady=px(16))
    body.pack(fill="both", expand=True)
    if text:
        tk.Label(body, text=text, background=PAPER, foreground=INK, font=("Segoe UI", 10), anchor="w", justify="left", wraplength=px(400)).pack(fill="x", pady=(0, px(14)))
    entry = None
    if secret:
        entry = tk.Entry(body, show="•", font=("Segoe UI", 12), background=PAPER, foreground=INK, insertbackground=INK, relief="flat", highlightthickness=max(1, px(1)), highlightbackground=EDGE, highlightcolor=BRAND, width=36)
        entry.pack(fill="x", ipady=px(5), pady=(0, px(16)))

    def close(done):
        if done:
            answer.append(entry.get() if entry else True)
        d.destroy()

    row = tk.Frame(body, background=PAPER)
    row.pack(fill="x")

    def button(label, done, back, fore, over):
        b = tk.Button(row, text=label, command=lambda: close(done), background=back, foreground=fore, activebackground=over, activeforeground=fore, font=("Segoe UI Semibold", 10), relief="flat", borderwidth=0,
                      highlightthickness=max(2, px(2)), highlightbackground=PAPER, highlightcolor=BRAND, padx=px(18), pady=px(5), cursor="hand2")
        b.pack(side="right", padx=(px(8), 0))
        b.bind("<Return>", lambda e: (close(done), "break")[1])
        return b

    main = button(ok, True, GOLD, "#1D1A08", "#E5BA3C")
    if cancel:
        button(cancel, False, "#E4EAE7", INK, "#D5DDD9")
    d.bind("<Return>", lambda e: close(True))
    d.bind("<Escape>", lambda e: close(not cancel))
    d.protocol("WM_DELETE_WINDOW", lambda: close(not cancel))
    d.update_idletasks()
    w, h = d.winfo_reqwidth(), d.winfo_reqheight()
    x = root.winfo_rootx() + (root.winfo_width() - w) // 2
    y = root.winfo_rooty() + (root.winfo_height() - h) // 3
    d.geometry("+%d+%d" % (max(0, min(x, root.winfo_screenwidth() - w)), max(0, min(y, root.winfo_screenheight() - h))))
    d.deiconify()
    d.update_idletasks()
    if os.name == "nt":
        try:    # Windows 11: the title bar in the same colour. Windows 10 keeps its own.
            import ctypes
            handle = ctypes.windll.user32.GetParent(d.winfo_id())
            for what, colour in ((35, top), (36, "#FFFFFF")):
                r, g, b = (int(colour[i:i + 2], 16) for i in (1, 3, 5))
                ctypes.windll.dwmapi.DwmSetWindowAttribute(handle, what, ctypes.byref(ctypes.c_int(r | g << 8 | b << 16)), 4)
        except Exception:
            pass
    if warning:
        d.bell()
    d.grab_set()
    (entry or main).focus_force()
    root.wait_window(d)
    return answer[0] if answer else None


class Window:
    """Actions run on a worker thread; everything that touches the window goes through on_ui, as tkinter requires."""

    def __init__(self):
        import tkinter as tk
        from tkinter import ttk
        self.tasks = queue.Queue()
        self.busy = self.closed = False
        if os.name == "nt":
            try:
                import ctypes
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass
        self.root = tk.Tk()
        self.root.title(name)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        panel = ttk.Frame(self.root, padding=(24, 18))
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text=name, font=("Segoe UI", 14, "bold"), anchor="center").pack(fill="x")
        ttk.Label(panel, text=url, foreground="#0B5CAD", anchor="center").pack(fill="x", pady=(4, 0))
        self.status = ttk.Label(panel, text="", anchor="center")
        self.status.pack(fill="x", pady=(4, 2))
        # Uptime counts every second while the server runs; the server's own date and time is always shown.
        self.up, self.started = False, None
        self.uptime = ttk.Label(panel, text="", anchor="center", font=("Consolas", 12, "bold"))
        self.uptime.pack(fill="x")
        self.clock = ttk.Label(panel, text="", anchor="center", foreground="gray")
        self.clock.pack(fill="x", pady=(2, 10))
        row = ttk.Frame(panel)
        row.pack()
        self.buttons = {}
        for label, action in (("Start", self.do_start), ("Stop", self.do_stop), ("Restart", self.do_restart),
                              ("Open in browser", self.do_open), ("Change password", self.do_change),
                              ("Pause log", self.do_pause), ("Clear log", self.do_clear), ("Stop & exit", self.on_close)):
            b = ttk.Button(row, text=label, command=action)
            b.pack(side="left", padx=3, pady=6)
            self.buttons[label] = b
        # The system log as it happens , coloured by kind, as on the console screen.
        box = ttk.Frame(panel)
        box.pack(fill="both", expand=True, pady=(4, 0))
        self.log = tk.Text(box, height=20, width=118, wrap="none", font=("Consolas", 9), background="#0F1623",
                           foreground="#D6DEEA", insertbackground="#0F1623", borderwidth=0, padx=8, pady=6)
        bar = ttk.Scrollbar(box, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=bar.set, state="disabled")
        bar.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        for kind, colour_ in (("ERROR", "#FF6B6B"), ("WARN", "#F2C14E"), ("MAIL", "#5FD3E8"), ("AUDIT", "#E28BE8"),
                              ("AGENT", "#7AA7FF"), ("SERVER", "#6BD68A"), ("PY", "#8C97A8")):
            self.log.tag_configure(kind, foreground=colour_)
        self.feed, self.paused, self.shown = LogFeed(), False, None
        self.feed.start()
        ttk.Label(panel, text="Every control except Open in browser needs the server root password. Stop & exit, or closing this window, "
                              "backs the server up and stops it.", foreground="gray", anchor="center").pack(fill="x", pady=(8, 0))
        self.root.update_idletasks()
        w, h = max(980, self.root.winfo_reqwidth()), self.root.winfo_reqheight()
        self.root.geometry("%dx%d+%d+%d" % (w, h, (self.root.winfo_screenwidth() - w) // 2, (self.root.winfo_screenheight() - h) // 2))
        self.root.after(50, self.pump)
        self.root.after(0, self.tick)
        self.root.after(0, self.second)
        self.root.after(200, self.follow)
        log_event("AUDIT", "Server control window opened")

    def follow(self):
        """New log lines, read apart from the window's thread, every 0.7 seconds."""
        self.root.after(700, self.follow)
        if getattr(self, "_reading", False):
            return
        self._reading = True

        def read():
            try:
                self.feed.poll()
                lines = list(self.feed.lines)
                self.tasks.put(lambda: self.draw_log(lines))
            finally:
                self._reading = False
        threading.Thread(target=read, daemon=True).start()

    def draw_log(self, lines):
        if self.paused or lines == self.shown:
            return
        self.shown = lines
        at_end = self.log.yview()[1] > 0.98
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        for line in lines[-500:]:
            self.log.insert("end", line + "\n", line[21:27].strip())
        self.log.configure(state="disabled")
        if at_end:
            self.log.see("end")

    def do_pause(self):
        def step():
            self.require_password()
            self.paused = not self.paused
            self.tasks.put(lambda: self.buttons["Pause log"].configure(text="Resume log" if self.paused else "Pause log"))
        self.run(step)

    def do_clear(self):
        def step():
            self.require_password()
            self.feed.lines.clear()
            self.shown = None
            self.tasks.put(lambda: self.draw_log([]))
        self.run(step)

    def pump(self):
        self.root.after(50, self.pump)      # first, because a dialog opened below runs its own event loop
        while True:
            try:
                task = self.tasks.get_nowait()
            except queue.Empty:
                return
            task()

    def on_ui(self, fn):
        """Runs fn on the window's thread and returns its result to this worker thread."""
        done = threading.Event()
        box = []

        def task():
            try:
                box.append(fn())
            finally:
                done.set()

        self.tasks.put(task)
        done.wait()
        return box[0] if box else None

    def tick(self):
        self.root.after(3000, self.tick)
        if not self.busy:
            threading.Thread(target=self.refresh, daemon=True).start()

    def refresh(self):
        up = running()
        self.tasks.put(lambda: self.show(up))

    def second(self):
        self.root.after(1000, self.second)
        start = self.started if self.up else None
        self.uptime.configure(text="Uptime  " + uptime_text(start) + "   since " + start.astimezone().strftime("%d %b %Y %H:%M:%S") if start else ("Uptime  starting…" if self.up else "Uptime  –  (server stopped)"),
                              foreground="#1E7A1E" if start else "gray")
        self.clock.configure(text="Server time  " + server_time_text())

    def show(self, up):
        self.up, self.started = up, started_at() if up else None
        self.status.configure(text="● " + ("Running" if up else "Stopped"), foreground="#1E7A1E" if up else "gray")
        idle = not self.busy
        self.set_enabled("Start", idle and not up)
        self.set_enabled("Stop", idle and up)
        self.set_enabled("Restart", idle and up)
        self.set_enabled("Open in browser", idle and up)
        self.set_enabled("Change password", idle and os.path.exists(ROOT_FILE))
        for label in ("Pause log", "Clear log", "Stop & exit"):
            self.set_enabled(label, idle)

    def set_enabled(self, label, on):
        self.buttons[label].state(["!disabled"] if on else ["disabled"])

    def say(self, text):
        self.tasks.put(lambda: self.status.configure(text=text))

    def run(self, step):
        if self.busy:
            return
        self.busy = True
        for label in self.buttons:
            self.set_enabled(label, False)
        self.root.configure(cursor="wait")

        def work():
            error = None
            try:
                step()
            except Cancelled:
                pass
            except Exception as e:
                error = str(e)

            def finish():
                self.busy = False
                if self.closed:
                    return
                self.root.configure(cursor="")
                threading.Thread(target=self.refresh, daemon=True).start()
                if error:
                    popup(self.root, "That didn't work", error, warning=True)

            self.tasks.put(finish)

        threading.Thread(target=work, name="server-action", daemon=True).start()

    def ask_password(self, prompt):
        return self.on_ui(lambda: popup(self.root, prompt, cancel="Cancel", secret=True))

    def inform(self, text, warning=False):
        self.on_ui(lambda: popup(self.root, "Nothing was changed" if warning else "Server root password", text, warning=warning))

    def require_password(self):
        pw = self.ask_password("Server root password")
        if pw is None:
            raise Cancelled()
        if not verify(pw):
            raise RuntimeError("Wrong root password.")

    def start_lines(self):
        """New password twice on a fresh install, otherwise the existing one once; None when cancelled."""
        if os.path.exists(ROOT_FILE):
            pw = self.ask_password("Server root password")
            return None if pw is None else [pw]
        self.inform("No server root password is set yet. Choose one now: it is needed every time the server is started, stopped or restarted. Use 12+ characters with upper and lower case, a number and a symbol.")
        a = self.ask_password("New server root password")
        if a is None:
            return None
        problem = policy_problem(a)
        if problem:
            self.inform("The root password needs " + problem + ". Nothing was started.", True)
            return None
        b = self.ask_password("Repeat the root password")
        if b is None:
            return None
        if a != b:
            self.inform("The two passwords do not match. Nothing was started.", True)
            return None
        return [a, b]

    def do_start(self):
        self.run(lambda: start_server(self.start_lines()))

    def do_stop(self):
        self.run(lambda: stop_server(self.ask_password("Server root password")))

    def do_restart(self):
        def step():
            pw = self.ask_password("Server root password")
            if pw is None:
                return
            stop_server(pw)
            start_server([pw])
        self.run(step)

    def do_open(self):
        def step():
            webbrowser.open(url)      # no password: it only opens the page
        self.run(step)

    def do_change(self):
        def step():
            if not os.path.exists(ROOT_FILE):
                raise RuntimeError("No root password is set yet. Use Start to choose one.")
            cur = self.ask_password("Current server root password")
            if cur is None:
                return
            if not verify(cur):
                raise RuntimeError("Wrong root password. Nothing was changed.")
            n1 = self.ask_password("New server root password")
            if n1 is None:
                return
            problem = policy_problem(n1)
            if problem:
                raise RuntimeError("The new root password needs " + problem + ". Nothing was changed.")
            n2 = self.ask_password("Repeat the new root password")
            if n2 is None:
                return
            if n1 != n2:
                raise RuntimeError("The two new passwords do not match. Nothing was changed.")
            write_root_password(n1)
            self.inform("Server root password changed. Use the new one from now on.")
        self.run(step)

    def on_close(self):
        """The window's X: closing needs the root password and stops the server if it is running."""
        if self.busy:
            return
        if not os.path.exists(ROOT_FILE):       # brand new, no password yet
            self.root.destroy()
            return

        def step():
            up = running()
            msg = ("The system is backed up, then the server stops. You'll need the server root password. Cancel keeps both running."
                   if up else "You'll need the server root password. Cancel keeps this window open.")
            if not self.on_ui(lambda: popup(self.root, "Stop the server and close?" if up else "Close this window?", msg, ok="Stop and close" if up else "Close", cancel="Cancel")):
                return
            if up:
                pw = self.ask_password("Server root password")
                if pw is None:
                    return
                if not verify(pw):
                    time.sleep(2)
                    raise RuntimeError("Wrong root password. The server keeps running and this window stays open.")
                stop_server(pw)
            else:
                self.require_password()
            log_event("AUDIT", "Server control window closed with the root password" + (" (server stopped)" if up else ""))
            self.closed = True
            self.tasks.put(self.root.destroy)

        self.run(step)


# ------------------------------------------------------------------ console mode (start/stop/restart from the .cmd)

_console_guard = None   # the Ctrl handler must stay referenced while it is installed


def log_event(kind, text):
    """A line in the system log (data\\logs\\server.log), as the server writes them."""
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("%s  %-6s %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), kind, text))
    except OSError:
        pass


def guard_console(what):
    """While the control screen or menu runs: no close button, Ctrl+C and Ctrl+Break ignored, and a close that
    cannot be stopped is recorded. Returns the function that puts the console back as it was."""
    global _console_guard
    if os.name != "nt":
        return lambda: None
    import ctypes
    k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
    hwnd = k32.GetConsoleWindow()
    if hwnd:
        menu = u32.GetSystemMenu(hwnd, False)
        if menu:
            u32.DeleteMenu(menu, 0xF060, 0)        # SC_CLOSE: the X button and Alt+F4
            u32.DrawMenuBar(hwnd)
    HANDLER = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)

    def handler(event):
        if event in (0, 1):                        # Ctrl+C, Ctrl+Break: ignored
            return True
        if event in (2, 5, 6):                     # closed, signed out, shut down: cannot be refused, so recorded
            log_event("WARN", "The %s was closed without the server root password (%s)."
                      % (what, {2: "its window was closed", 5: "Windows sign-out", 6: "Windows shut down"}[event]))
        return False

    _console_guard = HANDLER(handler)
    k32.SetConsoleCtrlHandler(_console_guard, True)

    def restore():
        global _console_guard
        if hwnd:
            u32.GetSystemMenu(hwnd, True)          # the window's menu as it was, close button included
            u32.DrawMenuBar(hwnd)
        if _console_guard is not None:
            k32.SetConsoleCtrlHandler(_console_guard, False)
            _console_guard = None
    return restore

def console_read(prompt):
    if sys.stdin.isatty():
        try:
            return getpass.getpass("  " + prompt)
        except (EOFError, KeyboardInterrupt):
            return None
    print("  " + prompt, end="", flush=True)
    line = sys.stdin.readline()
    return line.rstrip("\r\n") if line else None


def console_check(what):
    """The root password before a control in this console (all but Open in browser). Nothing to check before the
    first start, when no root password is set yet."""
    if not os.path.exists(ROOT_FILE):
        return
    pw = console_read("Server root password: ")
    if pw is None:
        raise Cancelled()
    if not verify(pw):
        time.sleep(2)                              # slows guessing
        raise RuntimeError("Wrong root password. " + what + " was not done.")
    return pw


def leave_and_stop(what):
    """Leaving the control screen or menu: the root password, then the server is backed up and stopped with it.
    Raises when the password is wrong or the stop fails (the screen then stays)."""
    pw = console_check(what)
    if running():
        stop_server(pw)


def console_password():
    if os.path.exists(ROOT_FILE):
        pw = console_read("Server root password: ")
        return None if pw is None else [pw]
    print("  No server root password is set yet. Choose one now (12+ characters with upper and lower case, a number and a symbol).")
    a = console_read("New server root password: ")
    if a is None:
        return None
    problem = policy_problem(a)
    if problem:
        say("The root password needs " + problem + ". Nothing was started.")
        return None
    b = console_read("Repeat the root password: ")
    if b is None or a != b:
        say("The two passwords do not match. Nothing was started.")
        return None
    return [a, b]


def console_restart():
    if not running():
        say("The server is not running, so it will just be started.")
        start_server(console_password())
        return
    pw = console_read("Server root password: ")
    if pw is None:
        return
    stop_server(pw)
    say("Starting again...")
    start_server([pw])


def console_change_password():
    if not os.path.exists(ROOT_FILE):
        say("No root password is set yet. Use Start to choose one.")
        return
    cur = console_read("Current server root password: ")
    if cur is None:
        return
    if not verify(cur):
        say("Wrong root password. Nothing was changed.")
        return
    n1 = console_read("New server root password: ")
    if n1 is None:
        return
    problem = policy_problem(n1)
    if problem:
        say("The new root password needs " + problem + ". Nothing was changed.")
        return
    n2 = console_read("Repeat the new root password: ")
    if n2 is None or n1 != n2:
        say("The two new passwords do not match. Nothing was changed.")
        return
    write_root_password(n1)
    say("Server root password changed. Use the new one from now on.")


# ------------------------------------------------------------------ terminal (the default for server.cmd)

TERMINAL_MENU = [
    ("1", "Start", lambda: start_server(console_password())),
    ("2", "Stop", lambda: stop_server(console_read("Server root password: "))),
    ("3", "Restart", lambda: console_restart()),
    ("4", "Refresh status", lambda: console_check("Refresh status")),
    ("5", "Open in browser", lambda: webbrowser.open(url)),
    ("6", "Change root password", lambda: console_change_password()),
    ("7", "Show the server log", lambda: console_check("Show the server log") or print("\n" + (log_tail() or "  (the log is empty)") + "\n")),
    ("0", "Stop the server and exit", None),
]


def terminal_status():
    up, start = running(), started_at()
    line = "=" * 64
    print("\n" + line)
    print("  " + name)
    print(line)
    if up:
        print("  State:        RUNNING  at " + url)
        if start:
            print("  Uptime:       " + uptime_text(start) + "  (since " + start.astimezone().strftime("%d %b %Y %H:%M:%S") + ")")
    else:
        print("  State:        STOPPED")
    print("  Server time:  " + server_time_text())
    print(line)


def terminal():
    """A text menu in this console: the terminal version of the control window. Same root password rules: every
    control but Open in browser needs it (leaving the menu too). In a Windows console
    it is the live screen (time and uptime to the second, the system log as it happens); a plain menu otherwise."""
    if os.name == "nt" and sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("JOB_SEARCH_PLAIN_MENU") != "1":
        live()
        return
    restore = guard_console("server control menu")
    try:
        _menu()
    finally:
        restore()


def _menu():
    while True:
        terminal_status()
        for key, label, _ in TERMINAL_MENU:
            print("   %s  %s" % (key, label))
        try:
            choice = input("\n  Choose: ").strip().lstrip("﻿")   # a piped first line can start with a BOM
        except KeyboardInterrupt:
            print()
            say("Ctrl+C is disabled. Choose 0 and give the root password to leave the menu.")
            continue
        except EOFError:
            print()
            return
        item = next((m for m in TERMINAL_MENU if m[0] == choice), None)
        if item is None:
            say("Type one of the numbers in the menu.")
            continue
        if item[2] is None:
            try:
                leave_and_stop("Stopping the server and leaving")
            except Cancelled:
                continue
            except Exception as e:
                say(str(e))
                continue
            say("The server is stopped. Run server.cmd again to start it." if not running() else "The server is still running.")
            return
        try:
            item[2]()
        except Cancelled:
            pass
        except Exception as e:
            say(str(e))


# ------------------------------------------------------------------ live view (the terminal menu, in a console)

STAMPED = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d  ")
COLOURS = {"ERROR": "31", "WARN": "33", "MAIL": "36", "AUDIT": "35", "AGENT": "34", "SERVER": "32", "PY": "90"}


def now_stamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class LogFeed:
    """The system log as it is written (data\\logs\\server.log): what the agents do, every change made on the pages,
    the mailbox, starts, stops, backups and errors. Lines that carry no time (error details) get the time they were seen."""

    def __init__(self, keep=1000):
        self.lines = collections.deque(maxlen=keep)
        self.offset = 0
        self.partial = b""

    def add(self, raw):
        raw = raw.rstrip()
        if raw:
            self.lines.append(raw if STAMPED.match(raw) else "%s  %-6s %s" % (now_stamp(), "PY", raw))

    def start(self, history=40):
        """Begins at the end of the log, after its last lines."""
        try:
            with open(LOG_FILE, "rb") as f:
                self.offset = f.seek(0, os.SEEK_END)
                f.seek(max(0, self.offset - 20000))
                tail = f.read().decode("utf-8", "replace").splitlines()[-history:]
        except OSError:
            return
        for raw in tail:
            if raw.strip():
                self.lines.append(raw.rstrip() if STAMPED.match(raw) else " " * 19 + "  %-6s %s" % ("PY", raw.rstrip()))

    def poll(self):
        try:
            size = os.path.getsize(LOG_FILE)
            if size < self.offset:       # the log was cleared or replaced: read it from the start
                self.offset, self.partial = 0, b""
            if size == self.offset:
                return
            with open(LOG_FILE, "rb") as f:
                f.seek(self.offset)
                chunk = f.read(size - self.offset)
        except OSError:
            return
        self.offset += len(chunk)
        *whole, self.partial = (self.partial + chunk).split(b"\n")      # the last piece is still being written
        for raw in whole:
            self.add(raw.decode("utf-8", "replace"))


def colour(line):
    code = COLOURS.get(line[21:27].strip())
    return "\x1b[%sm%s\x1b[0m" % (code, line) if code else line


LIVE_KEYS = [("1", "Start"), ("2", "Stop"), ("3", "Restart"), ("5", "Open in browser"), ("6", "Change password"),
             ("P", "Pause log"), ("C", "Clear"), ("0", "Stop & exit")]
# Every key but Open in browser asks for the root password (in the action itself, or before it).


def live():
    """The control screen: redrawn every half second. The keys run the same actions as the menu; every one but
    Open in browser needs the root password (pausing or clearing the log and leaving too). Ctrl+C is ignored."""
    import msvcrt
    import signal
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    restore = guard_console("server control screen")
    os.system("")                                  # lets this console understand colours and cursor moves
    feed = LogFeed()
    feed.start()
    state = {"up": None, "start": None, "stop": False}

    def watch():                                   # the server's state, checked apart from the screen's refresh
        while not state["stop"]:
            state["up"], state["start"] = running(), started_at()
            time.sleep(2)

    threading.Thread(target=watch, daemon=True).start()
    paused, frozen, note = False, [], ""
    enter = "\x1b[?1049h\x1b[?25l"                 # a screen of its own, cursor hidden
    leave = "\x1b[?25h\x1b[?1049l"

    def draw():
        width, height = shutil.get_terminal_size((100, 30))
        width = max(40, width - 1)
        up, start = state["up"], state["start"]
        bar = "=" * width
        if up:
            status = "\x1b[1;32mRUNNING\x1b[0m at " + url
        else:
            status = "\x1b[1;31mSTOPPED\x1b[0m" if up is False else "checking..."
        uptime = ("Uptime " + uptime_text(start) + "  since " + start.astimezone().strftime("%d %b %Y %H:%M:%S")) if up and start else ""
        head = [
            bar,
            " " + name + " - server control",
            " Server time  " + server_time_text(),
            " State        " + status,
            (" " + uptime) if uptime else "",
            bar,
            " " + "  ".join("[%s] %s" % k for k in LIVE_KEYS),
            (" " + note) if note else "",
            "-" * width,
            " System log - live%s   (newest at the bottom)" % ("  [PAUSED - P to resume]" if paused else ""),
            "-" * width,
        ]
        room = max(3, height - len(head) - 1)
        lines = (frozen if paused else list(feed.lines))[-room:]
        out = ["\x1b[H"]
        for h in head:
            plain = re.sub(r"\x1b\[[0-9;]*m", "", h)
            out.append((h if len(plain) <= width else plain[:width]) + "\x1b[K\n")
        for line in lines:
            out.append(colour(line[:width]) + "\x1b[K\n")
        out.append("\x1b[J")
        sys.stdout.write("".join(out))
        sys.stdout.flush()

    def allowed(what, check=console_check):
        """Leaves the live screen to ask for the root password; True when it was right (and check did its work)."""
        sys.stdout.write(leave)
        print("\n  " + what + "\n  " + "-" * len(what))
        ok = False
        try:
            check(what)
            ok = True
        except Cancelled:
            pass
        except Exception as e:
            say(str(e))
            print("\n  Press any key to go back to the live screen.")
            msvcrt.getwch()
        sys.stdout.write(enter + "\x1b[2J")
        return ok

    sys.stdout.write(enter + "\x1b[2J")
    try:
        while True:
            feed.poll()
            draw()
            deadline = time.time() + 0.5
            key = None
            while time.time() < deadline and key is None:
                if msvcrt.kbhit():
                    key = msvcrt.getwch()
                    if key in ("\x00", "\xe0"):       # arrows and function keys come as two characters
                        msvcrt.getwch()
                        key = None
                else:
                    time.sleep(0.05)
            if key is None:
                continue
            key = key.upper()
            if key == "\x03":
                note = "Ctrl+C is disabled. Press 0 and give the root password to leave this screen."
                continue
            if key in ("0", "\x1b", "Q"):
                if allowed("Stop the server and leave the control screen", leave_and_stop):
                    break
                continue
            if key == "P":
                if allowed("Resume the log" if paused else "Pause the log"):
                    paused = not paused
                    frozen = list(feed.lines)
                continue
            if key == "C":
                if allowed("Clear the log"):
                    feed.lines.clear()
                continue
            item = next((m for m in TERMINAL_MENU if m[0] == key and m[2] is not None and key not in ("4", "7")), None)
            if item is None:
                note = "Press one of the keys shown."
                continue
            sys.stdout.write(leave)
            print("\n  " + item[1] + "\n  " + "-" * len(item[1]))
            try:
                item[2]()
            except Cancelled:
                pass
            except Exception as e:
                say(str(e))
            print("\n  Press any key to go back to the live screen.")
            msvcrt.getwch()
            note = ""
            state["up"], state["start"] = running(), started_at()
            sys.stdout.write(enter + "\x1b[2J")
    except KeyboardInterrupt:
        pass
    finally:
        state["stop"] = True
        sys.stdout.write(leave)
        sys.stdout.flush()
        restore()
    say("The server is stopped. Run server.cmd again to start it." if not running() else "The server is still running.")


# ------------------------------------------------------------------ small helpers

def say(text):
    if window is not None:
        window.say(text)
    else:
        print("  " + text, flush=True)


def log_tail():
    try:
        with open(LOG_FILE, encoding="utf-8", errors="replace") as f:
            return "\n".join(x.rstrip() for x in f.readlines()[-6:])
    except OSError:
        return ""


def configure(args):
    global name, port, local_url, url
    port = int(os.environ.get("JOB_AGENTS_PORT") or 8765)
    local_url = "http://127.0.0.1:%d" % port
    url = "http://localhost:%d" % port
    if len(args) > 1 and args[1].strip():
        name = args[1]


def main(args):
    global window
    configure(args)
    action = args[0].lower() if args else "terminal"
    try:
        if action in ("terminal", "menu"):
            terminal()
        elif action == "window":
            window = Window()
            window.root.mainloop()
        elif action == "status":
            console_check("The status")
            up, start = running(), started_at()
            print("  The server is running: " + url if up else "  The server is not running.")
            if up and start:
                print("  Uptime: " + uptime_text(start) + "  (since " + start.astimezone().strftime("%d %b %Y %H:%M:%S") + ")")
            print("  Server time: " + server_time_text())
        elif action == "start":
            start_server(console_password())
        elif action == "stop":
            stop_server(console_read("Server root password: "))
        elif action == "restart":
            console_restart()
        else:
            print("Use: start | stop | restart | status, terminal for the menu, or window for the window.")
    except Cancelled:
        pass
    except Exception as e:
        print("  " + str(e))
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])

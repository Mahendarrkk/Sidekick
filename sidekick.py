#!/usr/bin/env python3
"""Sidekick v5: same monochrome GTK3 UI, rebuilt agent core (see agent.py / tools_sys.py / tools_web.py / brain.py)."""
import os, sys, re, time, signal, threading, logging, fcntl, warnings
warnings.filterwarnings("ignore", category=DeprecationWarning)
import gi
gi.require_version("Gtk", "3.0"); gi.require_version("Gdk", "3.0")
try:
    gi.require_version("GdkX11", "3.0"); from gi.repository import GdkX11
except Exception:
    GdkX11 = None
from gi.repository import Gtk, Gdk, GLib, Pango

if os.geteuid() == 0:
    sys.exit("Refusing to run as root.")

import brain, agent, memory
import tools_sys as ts
import tools_web as tw

SHOT = os.environ.get("SIDEKICK_SHOT", "")
RUNDIR = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
APP = None
_lockf = None

logging.basicConfig(filename=os.path.join(ts.CACHE, "sidekick.log"), level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
try: os.chmod(os.path.join(ts.CACHE, "sidekick.log"), 0o600)
except OSError: pass
def _hook(et, ev, tb): logging.error("uncaught", exc_info=(et, ev, tb))
sys.excepthook = _hook
threading.excepthook = lambda a: logging.error("thread crash", exc_info=(a.exc_type, a.exc_value, a.exc_traceback))

def single_instance():
    global _lockf
    _lockf = open(f"{RUNDIR}/sidekick.lock", "a+")
    try: fcntl.flock(_lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError: sys.exit(0)
    with open(f"{RUNDIR}/sidekick.pid", "w") as f: f.write(str(os.getpid()))

def kill_all(*_):
    ts.kill_child()
    try: os.remove(SHOT)
    except Exception: pass
    os._exit(130)

CSS = """
#sk-win { background-color: #000000; }
#sk-card { background-color: #000000; border-radius: 0px; padding: 10px 12px;
           border: 2px solid #ffffff; box-shadow: none; }
* { font-family: monospace; }
label { color: #ffffff; font-size: 12px; }
.title { color: #000000; background-color: #ffffff; font-weight: 700; font-size: 12px; padding: 2px 6px; }
.status { color: #aaaaaa; font-size: 11px; }
.hint { color: #666666; font-size: 10px; }
.sk-entry { background-image: none; background-color: #0a0a0a; color: #ffffff; border-radius: 0px;
            border: 1px solid #ffffff; padding: 6px 8px; font-size: 12px; min-height: 18px;
            caret-color: #ffffff; box-shadow: none; }
.sk-entry:focus { border-color: #ffffff; background-color: #141414; box-shadow: none; }
.btn { background-image: none; background-color: #111111; color: #ffffff; border-radius: 0px;
       border: 1px solid #ffffff; padding: 2px 8px; font-size: 11px; box-shadow: none; text-shadow: none; }
.btn:hover { background-color: #ffffff; color: #000000; }
.stop-btn { background-color: #111111; color: #ffffff; border: 1px solid #ffffff; font-weight: 700; }
.stop-btn:hover { background-color: #ffffff; color: #000000; }
.ok-btn { background-color: #ffffff; color: #000000; border: 1px solid #ffffff; font-weight: 700; }
.ok-btn:hover { background-color: #cccccc; color: #000000; }
.ok-btn label, .btn:hover label, .stop-btn:hover label, .ok-btn:hover label { color: #000000; }
.user { background-color: #1a1a1a; color: #ffffff; border: 1px solid #666666; border-radius: 0px; padding: 5px 8px; font-size: 12px; }
.bot { background-color: #000000; color: #e0e0e0; border-left: 2px solid #ffffff; border-radius: 0px; padding: 4px 8px; font-size: 12px; }
.action { color: #888888; font-size: 11px; padding: 0 2px; }
.err { color: #ffffff; background-color: #222222; border: 1px solid #ffffff; font-size: 11px; padding: 3px 6px; }
.approve-box { background-color: #0d0d0d; border: 2px solid #ffffff; border-radius: 0px; padding: 8px; }
.approve-title { color: #000000; background-color: #ffffff; font-weight: 700; font-size: 11px; padding: 2px 6px; }
.approve-desc { color: #ffffff; font-size: 12px; }
scrolledwindow, viewport { background-color: #000000; }
scrollbar slider { background-color: #ffffff; border-radius: 0px; min-width: 6px; }
"""

def lbl(text, cls, wrap=False):
    l = Gtk.Label(label=text); l.get_style_context().add_class(cls); l.set_xalign(0)
    if wrap:
        l.set_line_wrap(True); l.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        l.set_max_width_chars(80); l.set_selectable(True)
    return l

def btn(text, cls):
    b = Gtk.Button(label=text); c = b.get_style_context(); c.add_class("btn"); c.add_class(cls); return b


LOCAL_RE = re.compile(r"^(!|(min|minimize|close|max|maximize|open)\s)", re.I)

class App(Gtk.Window):
    def __init__(self):
        super().__init__(title="Sidekick")
        self.set_wmclass("sidekick", "sidekick")          # taskbar grouping + .desktop match
        try: self.set_icon_from_file(os.path.expanduser("~/.local/share/icons/hicolor/128x128/apps/sidekick.png"))
        except Exception: pass
        self.gen, self.contents, self.pending, self.busy = 0, [], None, False
        self.mark, self._pos, self._start_img_used = 0, None, False
        self.overlay = self
        self.set_name("sk-win"); self.set_decorated(False); self.set_keep_above(False)
        self.set_skip_taskbar_hint(False); self.set_resizable(False)
        scr = self.get_screen(); vis = scr.get_rgba_visual()
        if vis: self.set_visual(vis)
        self.set_app_paintable(True)
        prov = Gtk.CssProvider(); prov.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_screen(scr, prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.set_name("sk-card"); card.set_size_request(760, -1)
        for m in ("top", "bottom", "start", "end"): getattr(card, f"set_margin_{m}")(0)
        self.add(card)

        hdr = Gtk.EventBox(); hdr.connect("button-press-event", self.on_drag)
        hb = Gtk.Box(spacing=8); hdr.add(hb)
        hb.pack_start(lbl("SIDEKICK.EXE", "title"), False, False, 0)
        self.spinner = Gtk.Spinner(); hb.pack_start(self.spinner, False, False, 0)
        self.status = lbl("Ready", "status"); self.status.set_xalign(0); hb.pack_start(self.status, True, True, 0)
        self.stop_btn = btn("■ Stop", "stop-btn"); self.stop_btn.connect("clicked", lambda *_: self.stop())
        min_btn = btn("_", "btn"); min_btn.connect("clicked", lambda *_: self.iconify())
        close = btn("X", "btn"); close.connect("clicked", kill_all)
        hb.pack_end(close, False, False, 0); hb.pack_end(min_btn, False, False, 0); hb.pack_end(self.stop_btn, False, False, 0)
        card.pack_start(hdr, False, False, 0)

        self.entry = Gtk.Entry(); self.entry.get_style_context().add_class("sk-entry")
        self.entry.set_placeholder_text("> enter command...")
        self.entry.connect("activate", self.on_submit)
        self.entry.connect("key-press-event", self.on_entry_key)
        self.hist, self.hidx = [], 0
        card.pack_start(self.entry, False, False, 0)

        self.sw = Gtk.ScrolledWindow(); self.sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.sw.set_max_content_height(360); self.sw.set_propagate_natural_height(True); self.sw.set_no_show_all(True)
        self.log = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); self.sw.add(self.log)
        adj = self.sw.get_vadjustment(); adj.connect("changed", lambda a: a.set_value(a.get_upper() - a.get_page_size()))
        card.pack_start(self.sw, False, False, 0)

        self.ap_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.ap_box.get_style_context().add_class("approve-box"); self.ap_box.set_no_show_all(True)
        self.ap_box.pack_start(lbl("⚠  Approve this action?", "approve-title"), False, False, 0)
        self.ap_desc = lbl("", "approve-desc", wrap=True); self.ap_box.pack_start(self.ap_desc, False, False, 0)
        row = Gtk.Box(spacing=8); row.set_halign(Gtk.Align.END)
        deny = btn("Deny  (Esc)", "btn"); deny.connect("clicked", lambda *_: self.resolve(False))
        ok = btn("Approve  (Enter)", "ok-btn"); ok.connect("clicked", lambda *_: self.resolve(True))
        row.pack_start(deny, False, False, 0); row.pack_start(ok, False, False, 0)
        self.ap_box.pack_start(row, False, False, 0)
        card.pack_start(self.ap_box, False, False, 0)

        self.connect("key-press-event", self.on_key)
        self.connect("delete-event", kill_all)

    # ---- window plumbing
    def place(self):
        d = Gdk.Display.get_default(); mon = d.get_primary_monitor() or d.get_monitor(0)
        g = mon.get_geometry(); self.move(g.x + (g.width - 800) // 2, g.y + int(g.height * 0.12))
    def hide_overlay(self):
        if self.get_visible(): self._pos = self.get_position()
        self.hide(); return False
    def show_overlay(self):
        self.show()
        if self._pos: self.move(*self._pos)
        self.present(); return False
    def hide_sync(self):            # called from worker threads; returns once the window is really gone
        ev = threading.Event()
        def _h(): self.hide_overlay(); ev.set(); return False
        GLib.idle_add(_h); ev.wait(2); time.sleep(0.35)
    def show_sync(self):
        GLib.idle_add(self.show_overlay)
    def on_drag(self, w, e):
        if e.button == 1: self.begin_move_drag(1, int(e.x_root), int(e.y_root), e.time)
    def grab_self(self):
        xid = 0
        try:
            gw = self.get_window()
            if gw is not None and GdkX11 is not None: xid = gw.get_xid()
        except Exception: pass
        if not xid:
            _, out = ts.sh(["xdotool", "search", "--onlyvisible", "--name", "^Sidekick$"], timeout=4)
            ids = out.split(); xid = int(ids[0]) if ids and ids[0].isdigit() else 0
        ts.SELF = int(xid)
        self._tries = getattr(self, "_tries", 0) + 1
        return (not ts.SELF) and self._tries < 20

    # ---- UI-facing API used by agent.py (thread-safe)
    def say(self, kind, text): self.add_msg(kind, text)
    def add_msg(self, kind, text):
        def _do():
            l = lbl(text, kind, wrap=True); l.set_halign(Gtk.Align.END if kind == "user" else Gtk.Align.START)
            self.log.pack_start(l, False, False, 0); l.show(); self.log.show(); self.sw.show(); return False
        GLib.idle_add(_do)
    def ask(self, desc, alive):
        if not alive(): return False
        p = {"ev": threading.Event(), "ok": False, "desc": desc}
        self.pending = p
        GLib.idle_add(self.show_approval, desc)
        while not p["ev"].wait(0.4):
            if not alive(): return False
        return p["ok"]

    def set_busy(self, b, text=None):
        self.busy = b; self.entry.set_sensitive(not b)
        (self.spinner.start if b else self.spinner.stop)()
        self.status.set_text(text or ("Working…" if b else "Ready"))
        if not b: self.show_overlay(); self.entry.grab_focus()
        return False
    def show_approval(self, desc):
        self.ap_desc.set_text(desc + ("" if desc.startswith("⚠") else "\n\n[A] = approve this kind of action for the rest of this task"))
        self.ap_box.set_no_show_all(False)      # show_all() is a silent no-op while no_show_all is set (the original bug: invisible approvals)
        self.ap_box.show_all()
        self.status.set_text("Waiting for your approval"); self.show_overlay(); return False

    def resolve(self, ok):
        p = self.pending
        if not p: return
        self.pending = None; p["ok"] = ok; self.ap_box.hide()
        first = p["desc"].splitlines()[0][:90]
        self.add_msg("action", ("▸ " if ok else "✗ denied: ") + first + ("  (+ all of this kind this task)" if ok == "all" else ""))
        self.status.set_text("Working…"); p["ev"].set()
    def stop(self):
        if not self.busy: return
        self.gen += 1; self.contents = self.contents[:self.mark]; ts.kill_child()
        p = self.pending
        if p: self.pending = None; p["ok"] = False; p["ev"].set()
        self.ap_box.hide(); self.add_msg("err", "■ Stopped."); self.set_busy(False)
    def on_key(self, w, e):
        k = e.keyval
        if self.pending:
            if k in (Gdk.KEY_Return, Gdk.KEY_KP_Enter): self.resolve(True); return True
            if k in (Gdk.KEY_a, Gdk.KEY_A) and not self.pending["desc"].startswith("⚠"): self.resolve("all"); return True
            if k == Gdk.KEY_Escape: self.resolve(False); return True
            return False
        if k == Gdk.KEY_Escape:
            if self.busy: self.stop()
            else: kill_all()
            return True
        return False

    # ---- local shortcuts (run in the worker thread; return None => hand to the AI)
    def local_exec(self, t):
        if t.startswith("!"):
            cmd = t[1:].strip()
            if ts.SUDO_RE.search(cmd): return "REFUSED: use an AI prompt for pkexec admin commands."
            return ts.sh_text(cmd)
        words = t.split()
        if len(words) < 2 or len(words) > 3 or re.search(r"\b(and|then|with|to)\b|[,;&]", t, re.I): return None
        act, raw = words[0].lower(), " ".join(words[1:])
        if act not in ("min", "minimize", "close", "max", "maximize", "open"): return None
        if act == "open":
            if raw.lower() in ("zen", "browser", "zen browser"): return tw.open_url("about:blank")
            r = ts.resolve_launch(raw)
            if not r or r[1] == "shell": return None          # not a real app/path/URL: let the AI figure it out
            return ts.open_app(raw)
        arg = re.sub(r"^(the|my|a)\s+|\s+(window|app)$", "", raw, flags=re.I).strip()
        return ts.window_action(act, arg)

    def on_entry_key(self, w, e):
        if e.keyval in (Gdk.KEY_Up, Gdk.KEY_Down) and self.hist:
            self.hidx = max(0, min(len(self.hist), self.hidx + (-1 if e.keyval == Gdk.KEY_Up else 1)))
            w.set_text(self.hist[self.hidx] if self.hidx < len(self.hist) else ""); w.set_position(-1); return True
        return False

    def on_submit(self, entry):
        t = entry.get_text().strip()
        if not t or self.busy: return
        if not self.hist or self.hist[-1] != t: self.hist.append(t)
        self.hidx = len(self.hist)
        entry.set_text(""); self.add_msg("user", t)
        self.mark = len(self.contents); self.set_busy(True)
        threading.Thread(target=self.run_job, args=(t, self.gen, self.contents, self.mark), daemon=True).start()

    def run_job(self, task, gen, contents, mark):
        alive = lambda: gen == self.gen
        t0 = time.time()
        try:
            if LOCAL_RE.match(task):
                res = self.local_exec(task)
                if res is not None:
                    self.add_msg("bot", res); return
            prompt = brain.build_sys(ts.env_snapshot(), memory.prompt_block())
            img = None
            if not self._start_img_used and not contents:
                self._start_img_used = True; img = ts.load_image_b64(SHOT)
            agent.run_task(task, contents, self, alive, prompt, start_img=img)
        except brain.Cancelled:
            pass
        except Exception as e:
            logging.exception("task failed")
            if alive():
                self.add_msg("err", f"⚠ {e}"); del contents[mark:]
        finally:
            if alive():
                if time.time() - t0 > 25 and ts.have("notify-send"): ts.sh(["notify-send", "Sidekick", "Task finished"], timeout=5)
                GLib.idle_add(self.set_busy, False)

    def startup_checks(self):
        if os.environ.get("XDG_SESSION_TYPE") == "wayland":
            self.add_msg("err", "You are on a Wayland session: GUI control cannot work. Log out and choose the Cinnamon (X11) session.")
        kp = os.path.expanduser("~/.config/sidekick/key")
        try:
            if os.path.exists(kp) and os.stat(kp).st_mode & 0o077: os.chmod(kp, 0o600)
        except OSError: pass
        req, opt = ts.missing_deps()
        if req: self.add_msg("err", "Missing required tools: " + ", ".join(req) + "\nFix: sudo apt install xdotool wmctrl scrot xclip")
        try: brain.get_key()
        except brain.ConfigError as e: self.add_msg("err", str(e))
        return False

if __name__ == "__main__":
    single_instance()
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, s, kill_all)
    APP = App(); APP.show_all(); APP.place(); APP.present(); APP.entry.grab_focus()
    GLib.timeout_add(400, APP.grab_self)
    GLib.timeout_add(600, APP.startup_checks)
    Gtk.main()

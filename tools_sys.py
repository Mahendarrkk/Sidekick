"""Sidekick system layer: shell, files, apps, windows, X11 GUI primitives.

No GTK imports here, so everything is testable headless. Every function returns a
string that tells the truth about what happened (the model is only as honest as
the tool results it is fed).
"""
import os, re, sys, json, time, shlex, shutil, signal, base64, tempfile, subprocess, threading

HOME = os.path.expanduser("~")
CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME", f"{HOME}/.cache"), "sidekick")
os.makedirs(CACHE, exist_ok=True)
try: os.chmod(CACHE, 0o700)
except OSError: pass

SETTLE = float(os.environ.get("SIDEKICK_SETTLE", "0.7"))   # seconds to let a GUI react before screenshot

def _to_id(s):
    try: return int(str(s).strip(), 0)
    except (ValueError, TypeError): return 0

TARGET = _to_id(os.environ.get("SIDEKICK_WIN", ""))   # window the user was in when Sidekick was summoned
SELF = 0                                              # Sidekick's own X window id (set by the UI)

_active = set()
_lock = threading.Lock()
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")

SUDO_RE = re.compile(r"(^|[;&|(`]|\$\()\s*(sudo|su|pkexec|doas|gksu)(\s|$)|\b(sudo|pkexec|doas|gksu)\s")

# --------------------------------------------------------------------------- env
def clean_env(gui=False):
    """Environment for child processes: no venv leakage, sane PATH, non-interactive."""
    e = dict(os.environ)
    venv = e.pop("VIRTUAL_ENV", None)
    for k in ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "SIDEKICK_WIN", "SIDEKICK_SHOT"):
        e.pop(k, None)
    path = [p for p in e.get("PATH", "").split(":") if p and not (venv and p.startswith(venv))]
    for p in (f"{HOME}/.local/bin", "/usr/local/bin", "/usr/bin", "/bin", "/snap/bin", "/usr/local/sbin", "/usr/sbin", "/sbin"):
        if p not in path: path.append(p)
    e["PATH"] = ":".join(path)
    e.setdefault("DISPLAY", ":0")
    if not gui:
        e.update(TERM="dumb", PAGER="cat", GIT_PAGER="cat", GIT_TERMINAL_PROMPT="0",
                 DEBIAN_FRONTEND="noninteractive", NO_COLOR="1")
    return e

def have(binary):
    return shutil.which(binary, path=clean_env()["PATH"]) is not None

# --------------------------------------------------------------------------- shell
def _kill_group(p):
    try: os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError): pass
    try: p.wait(2)
    except Exception: pass

def kill_child():
    with _lock: procs = list(_active)
    for p in procs: _kill_group(p)

def _read_tail(path, head=1500, tail=4500):
    try: size = os.path.getsize(path)
    except OSError: return ""
    with open(path, "rb") as f:
        if size <= head + tail:
            raw = f.read(); note = ""
        else:
            a = f.read(head); f.seek(size - tail); b = f.read()
            raw = a + b"\n...[%d bytes omitted]...\n" % (size - head - tail) + b; note = ""
    return _ANSI.sub("", raw.decode("utf-8", "replace")).strip()

def sh(cmd, timeout=60, cwd=None, env=None):
    """Run a command; returns (exit_code, output). Never raises.

    Output goes to a temp FILE (not a pipe) so a backgrounded child (`foo &`) that
    keeps the descriptor open can't make us wait for EOF. stdin is closed so nothing
    can sit waiting for a prompt.
    """
    shell = isinstance(cmd, str)
    fd, path = tempfile.mkstemp(prefix="sk_out_", suffix=".txt", dir=CACHE)
    try:
        try:
            p = subprocess.Popen(cmd, shell=shell, executable="/bin/bash" if shell else None,
                                 stdin=subprocess.DEVNULL, stdout=fd, stderr=subprocess.STDOUT,
                                 cwd=cwd or HOME, env=env or clean_env(), start_new_session=True)
        except FileNotFoundError as e:
            return 127, f"not found: {e.filename or (cmd if shell else cmd[0])}"
        except OSError as e:
            return 126, f"cannot start: {e}"
        finally:
            os.close(fd)
        with _lock: _active.add(p)
        timed_out = False
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_group(p); rc = 124; timed_out = True
        finally:
            with _lock: _active.discard(p)
        out = _read_tail(path)
        if timed_out: out += f"\n[timeout after {timeout}s - process killed]"
        return rc, out or "[no output]"
    finally:
        try: os.remove(path)
        except OSError: pass

def sh_text(cmd, timeout=60, cwd=None):
    t = time.time()
    rc, out = sh(cmd, timeout=timeout, cwd=cwd)
    return f"[exit {rc}] ({time.time()-t:.1f}s)\n{out}"

def run_background(cmd, cwd=None):
    """Start a long-lived process detached; report pid + log + first output honestly."""
    log = os.path.join(CACHE, f"bg_{int(time.time())}_{os.getpid()}.log")
    f = open(log, "wb")
    try:
        p = subprocess.Popen(cmd, shell=True, executable="/bin/bash", stdin=subprocess.DEVNULL, stdout=f,
                             stderr=subprocess.STDOUT, cwd=cwd or HOME, env=clean_env(), start_new_session=True)
    except OSError as e:
        return f"FAILED to start: {e}"
    finally:
        f.close()
    time.sleep(1.5)
    rc = p.poll()
    head = _read_tail(log, 1500, 1500)
    if rc is not None:
        return f"[exit {rc}] process ended within 1.5s (it did NOT stay running)\n{head or '[no output]'}"
    return f"started in background: pid {p.pid}, log {log}\nfirst output:\n{head or '[none yet]'}"

# --------------------------------------------------------------------------- screen / windows
SCREEN = (1920, 1080)
def refresh_screen():
    global SCREEN
    rc, out = sh(["xdotool", "getdisplaygeometry"], timeout=4)
    try:
        w, h = (int(x) for x in out.split()[:2]); SCREEN = (w, h)
    except Exception: pass
    return SCREEN
refresh_screen()

def px(x, y):
    x, y = float(x), float(y)
    if not (0 <= x <= 1000 and 0 <= y <= 1000):
        raise ValueError(f"coordinates must be normalized 0-1000, got ({x}, {y})")
    return min(SCREEN[0] - 1, int(x / 1000 * SCREEN[0])), min(SCREEN[1] - 1, int(y / 1000 * SCREEN[1]))

def windows():
    """[{id:int, desk, wclass, title}] of managed windows (includes Sidekick's own)."""
    rc, out = sh(["wmctrl", "-lx"], timeout=5)
    res = []
    if rc != 0: return res
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4: continue
        res.append({"id": _to_id(parts[0]), "desk": parts[1], "wclass": parts[2],
                    "title": parts[4] if len(parts) > 4 else ""})
    return res

def active_window():
    rc, out = sh(["xdotool", "getactivewindow"], timeout=4)
    wid = _to_id(out) if rc == 0 else 0
    title = ""
    if wid:
        _, t = sh(["xdotool", "getwindowname", str(wid)], timeout=4)
        title = t.strip()
    return wid, title

def window_line():
    wid, title = active_window()
    if not wid: return "Active window: (none detected)"
    if wid == SELF: return "Active window: Sidekick overlay itself (your action may not have reached the target app)"
    return f"Active window: '{title}'"

def find_window(query):
    q = (query or "").strip().lower()
    if not q: return None
    ws = [w for w in windows() if w["id"] != SELF]
    for test in (lambda w: q == w["title"].lower(), lambda w: q in w["title"].lower(),
                 lambda w: q in w["wclass"].lower()):
        hits = [w for w in ws if test(w)]
        if hits: return hits[-1]
    return None

def topmost_window():
    ws = {w["id"] for w in windows() if w["id"] != SELF}
    rc, out = sh(["xprop", "-root", "_NET_CLIENT_LIST_STACKING"], timeout=4)
    if rc == 0:
        for tok in reversed(re.findall(r"0x[0-9a-fA-F]+", out)):
            if _to_id(tok) in ws: return _to_id(tok)
    return max(ws) if ws else 0

def activate(wid, wait=2.0):
    if not wid: return False
    sh(["xdotool", "windowactivate", str(wid)], timeout=5)
    end = time.time() + wait
    while time.time() < end:
        if active_window()[0] == wid: return True
        time.sleep(0.12)
    sh(["wmctrl", "-i", "-a", hex(wid)], timeout=5)
    time.sleep(0.2)
    return active_window()[0] == wid

def ensure_focus():
    """Return the id of the real window that will receive keystrokes (never Sidekick)."""
    global TARGET
    wid, _ = active_window()
    known = {w["id"] for w in windows()}
    if wid and wid != SELF and (not known or wid in known):
        TARGET = wid; return wid
    cand = TARGET if TARGET in known else topmost_window()
    if cand and activate(cand): TARGET = cand; return cand
    return 0

def list_windows_text():
    aw, _ = active_window()
    lines = []
    for w in windows():
        if w["id"] == SELF: continue
        lines.append(f"{'*' if w['id']==aw else ' '} {hex(w['id'])}  [{w['wclass']}]  {w['title']}")
    return "\n".join(lines) or "(no windows found - is wmctrl installed and a window manager running?)"

def focus_window(title):
    w = find_window(title)
    if not w:
        return f"ERROR: no window matches '{title}'. Open windows:\n{list_windows_text()}"
    global TARGET
    ok = activate(w["id"]); TARGET = w["id"]
    if ok: return f"focused: '{w['title']}' [{w['wclass']}]"
    return f"WARNING: asked WM to focus '{w['title']}' but active window is different. {window_line()}"

def close_window(title):
    w = find_window(title)
    if not w: return f"ERROR: no window matches '{title}'. Open windows:\n{list_windows_text()}"
    sh(["wmctrl", "-i", "-c", hex(w["id"])], timeout=5)
    time.sleep(1.0)
    still = any(x["id"] == w["id"] for x in windows())
    return (f"close requested for '{w['title']}' but it is still open (maybe an unsaved-changes dialog) - check screenshot"
            if still else f"closed: '{w['title']}'")

def wait_for_window(title, timeout=10):
    end = time.time() + max(1, min(float(timeout), 60))
    while time.time() < end:
        w = find_window(title)
        if w: return f"window present: '{w['title']}' [{w['wclass']}]"
        time.sleep(0.4)
    return f"TIMEOUT: no window matching '{title}' after {timeout}s. Open windows:\n{list_windows_text()}"

def window_action(act, query):
    """min/close/max by fuzzy name. Returns text or None if nothing matched."""
    w = find_window(query)
    if not w: return None
    if act in ("min", "minimize"):
        sh(["xdotool", "windowminimize", str(w["id"])], timeout=5); return f"minimized: {w['title']}"
    if act == "close": return close_window(w["title"])
    if act in ("max", "maximize"):
        sh(["wmctrl", "-i", "-r", hex(w["id"]), "-b", "add,maximized_vert,maximized_horz"], timeout=5)
        return f"maximized: {w['title']}"
    return None

def hidden(fn, overlay):
    """Run fn() with Sidekick's overlay hidden so it never blocks/appears in the target."""
    if overlay: overlay.hide_sync()
    try: return fn()
    finally:
        if overlay: overlay.show_sync()

# --------------------------------------------------------------------------- screenshots
def _maybe_shrink(path):
    try:
        from PIL import Image
        im = Image.open(path)
        if im.width > 1920:
            im = im.convert("RGB").resize((1920, int(im.height * 1920 / im.width)))
            im.save(path, "JPEG", quality=60)
    except Exception: pass

PRIVATE_RE = re.compile(os.environ.get("SIDEKICK_PRIVATE", r"bitwarden|keepass|1password|lastpass|proton pass|password manager|private browsing|incognito|online banking|\bbank\b|wallet"), re.I)
LAST_SIG = None        # thumbnail of the most recent screenshot (for change detection)
LAST_NOTE = ""         # extra info about the last screenshot (e.g. grid unavailable)

def private_reason():
    """Title of the active window if it looks private (screenshots of it are never sent to the model)."""
    if os.environ.get("SIDEKICK_ALLOW_PRIVATE") == "1": return ""
    wid, title = active_window()
    return title if (wid and wid != SELF and PRIVATE_RE.search(title or "")) else ""

def _thumb(path):
    try:
        from PIL import Image
        return Image.open(path).convert("L").resize((320, 180)).tobytes()
    except Exception: return None

def screen_sig():
    """Cheap local snapshot used only to tell whether an action changed the screen (never sent anywhere)."""
    if not have("scrot"): return None
    fd, f = tempfile.mkstemp(suffix=".jpg", prefix="sig_", dir=CACHE); os.close(fd); os.remove(f)
    try:
        rc, _ = sh(["scrot", "-o", "-q", "30", f], timeout=10)
        return _thumb(f) if rc == 0 and os.path.exists(f) else None
    finally:
        try: os.remove(f)
        except OSError: pass

def change_note(before, after=None):
    after = after or LAST_SIG
    if not before or not after or len(before) != len(after): return ""
    pct = 100.0 * sum(1 for a, b in zip(before, after) if abs(a - b) > 20) / len(before)
    if pct < 0.06: return f"[screen change: ~0% - little or NO visible change; the action may not have worked]"
    return f"[screen change: {pct:.1f}% of pixels changed]"

def _decorate(path, grid, region):
    """Crop/zoom to region and/or draw a 0-1000 coordinate grid, labelled in GLOBAL screen coordinates."""
    from PIL import Image, ImageDraw
    im = Image.open(path).convert("RGB"); W, H = im.size
    x1, y1, x2, y2 = region if region else (0, 0, 1000, 1000)
    if region:
        im = im.crop((int(x1 / 1000 * W), int(y1 / 1000 * H), int(x2 / 1000 * W), int(y2 / 1000 * H)))
        scale = max(1.0, min(4.0, 1400 / max(1, im.width)))
        im = im.resize((int(im.width * scale), int(im.height * scale)))
    d = ImageDraw.Draw(im); w, h = im.size
    span = max(x2 - x1, y2 - y1); step = 100 if span > 600 else (50 if span > 300 else (25 if span > 120 else 10))
    gx = (int(x1 // step) + 1) * step
    while gx < x2:
        X = int((gx - x1) / (x2 - x1) * w); d.line([(X, 0), (X, h)], fill=(255, 60, 60), width=1)
        d.rectangle([X + 1, 0, X + 30, 11], fill=(0, 0, 0)); d.text((X + 2, 0), str(gx), fill=(255, 255, 0)); gx += step
    gy = (int(y1 // step) + 1) * step
    while gy < y2:
        Y = int((gy - y1) / (y2 - y1) * h); d.line([(0, Y), (w, Y)], fill=(255, 60, 60), width=1)
        d.rectangle([0, Y + 1, 30, Y + 12], fill=(0, 0, 0)); d.text((2, Y + 1), str(gy), fill=(255, 255, 0)); gy += step
    im.save(path, "JPEG", quality=70)

def screenshot_raw(grid=False, region=None):
    """-> (mime, base64). Raises RuntimeError with a useful message. region=(x1,y1,x2,y2) in 0-1000 zooms in."""
    global LAST_SIG, LAST_NOTE
    LAST_NOTE = ""
    why = private_reason()
    if why: raise RuntimeError(f"WITHHELD: the active window ('{why}') looks private, so no screenshot was sent. "
                               "Tell the user; they can switch windows or set SIDEKICK_ALLOW_PRIVATE=1.")
    err = ""
    for tool, args, ext in (("scrot", ["-o", "-p", "-q", "60"], ".jpg"), ("scrot", ["-o", "-q", "60"], ".jpg"),
                            ("gnome-screenshot", ["-f"], ".png"), ("import", ["-window", "root"], ".png")):
        if not have(tool): continue
        fd, f = tempfile.mkstemp(suffix=ext, prefix="sk_", dir=CACHE); os.close(fd); os.remove(f)
        try:
            rc, out = sh([tool, *args, f], timeout=15)
            if rc == 0 and os.path.exists(f) and os.path.getsize(f) > 0:
                if ext == ".jpg": _maybe_shrink(f)
                if not region: LAST_SIG = _thumb(f)
                if grid or region:
                    try:
                        if ext != ".jpg": raise RuntimeError("png source")
                        _decorate(f, grid, region)
                    except Exception as e:
                        LAST_NOTE = f"(grid/zoom unavailable: {e}; install python3-pil. Plain screenshot sent.)"
                mime = "image/jpeg" if ext == ".jpg" else "image/png"
                return mime, base64.b64encode(open(f, "rb").read()).decode()
            err = out
        finally:
            try: os.remove(f)
            except OSError: pass
    raise RuntimeError(err or "no screenshot tool found (sudo apt install scrot)")

def try_screenshot(grid=False, region=None):
    try: return screenshot_raw(grid, region), ""
    except Exception as e: return None, str(e)

def load_image_b64(path, limit=1_500_000):
    """Read an existing image file for attaching (used for the 'screen when summoned' shot)."""
    try:
        if not path or not os.path.exists(path): return None
        tmp = None
        try:
            from PIL import Image
            im = Image.open(path).convert("RGB")
            if im.width > 1600: im = im.resize((1600, int(im.height * 1600 / im.width)))
            tmp = tempfile.mktemp(suffix=".jpg", dir=CACHE); im.save(tmp, "JPEG", quality=60)
            path = tmp
        except Exception: pass
        data = open(path, "rb").read()
        if tmp:
            try: os.remove(tmp)
            except OSError: pass
        if len(data) > limit: return None
        return ("image/jpeg" if path.endswith(".jpg") else "image/png"), base64.b64encode(data).decode()
    except Exception: return None

# --------------------------------------------------------------------------- GUI input
_TERMS = ("terminal", "konsole", "xterm", "kitty", "alacritty", "tilix", "urxvt", "terminator", "wezterm", "foot", "gnome-terminal")
_KEYMAP = {"enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape", "del": "Delete", "delete": "Delete",
           "backspace": "BackSpace", "pgup": "Prior", "pageup": "Prior", "page_up": "Prior", "pgdn": "Next",
           "pagedown": "Next", "page_down": "Next", "tab": "Tab", "space": "space", "up": "Up", "down": "Down",
           "left": "Left", "right": "Right", "home": "Home", "end": "End", "insert": "Insert", "ctrl": "ctrl",
           "control": "ctrl", "alt": "alt", "shift": "shift", "super": "super", "win": "super", "windows": "super",
           "cmd": "super", "meta": "super", "caps": "Caps_Lock", "print": "Print", "plus": "plus", "minus": "minus"}

def norm_keys(keys):
    out = []
    for chord in str(keys).split():
        toks = []
        for t in re.split(r"\+(?=.)", chord):
            lt = t.lower()
            if lt in _KEYMAP: toks.append(_KEYMAP[lt])
            elif re.fullmatch(r"f([1-9]|1[0-2])", lt): toks.append(lt.upper())
            elif len(t) == 1 and t.isalpha(): toks.append(lt)     # 'Ctrl+S' must not become ctrl+shift+s
            else: toks.append(t)
        out.append("+".join(toks))
    return out

def _xdo(*args, timeout=10):
    return sh(["xdotool", *[str(a) for a in args]], timeout=timeout)

def click(x, y, double=False, right=False):
    try: X, Y = px(x, y)
    except (ValueError, TypeError) as e: return f"ERROR: {e}"
    rc, out = _xdo("mousemove", X, Y)      # NOT --sync: it hangs when the pointer is already there
    if rc: return f"ERROR: mousemove failed: {out}"
    time.sleep(0.15)
    rc, out = _xdo("click", "--repeat", "2" if double else "1", "--delay", "90", "3" if right else "1")
    if rc: return f"ERROR: click failed: {out}"
    time.sleep(SETTLE)
    return f"{'double-' if double else ''}{'right-' if right else ''}clicked at ({X},{Y}). {window_line()}"

def drag(x1, y1, x2, y2):
    try: A, B = px(x1, y1), px(x2, y2)
    except (ValueError, TypeError) as e: return f"ERROR: {e}"
    for args in (("mousemove", *A), ("mousedown", 1), ("mousemove_relative", 1, 1), ("mousemove", *B), ("mouseup", 1)):
        rc, out = _xdo(*args)
        if rc:
            _xdo("mouseup", 1); return f"ERROR: drag failed at {args[0]}: {out}"
        time.sleep(0.08)
    time.sleep(SETTLE)
    return f"dragged {A} -> {B}. {window_line()}"

def scroll(x, y, direction, amount=5):
    try: X, Y = px(x, y)
    except (ValueError, TypeError) as e: return f"ERROR: {e}"
    n = max(1, min(int(float(amount or 5)), 50))
    _xdo("mousemove", X, Y); time.sleep(0.1)
    rc, out = _xdo("click", "--repeat", n, "--delay", "30", "5" if direction == "down" else "4")
    if rc: return f"ERROR: scroll failed: {out}"
    time.sleep(SETTLE * 0.6)
    return f"scrolled {direction} x{n} at ({X},{Y}). {window_line()}"

def _set_clipboard(text):
    try:
        subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode(), timeout=5,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=clean_env(gui=True))
        return True
    except Exception: return False

def type_text(text):
    wid = ensure_focus()
    if not wid: return "ERROR: no real window to type into. Use focus_window/open_app first, then retry."
    text = str(text)
    wclass = next((w["wclass"].lower() for w in windows() if w["id"] == wid), "")
    if (len(text) > 60 or not text.isascii()) and have("xclip") and _set_clipboard(text):
        paste = "ctrl+shift+v" if any(t in wclass for t in _TERMS) else "ctrl+v"
        rc, out = _xdo("key", "--clearmodifiers", paste)
        how = f"pasted via clipboard ({paste})"
    else:
        rc, out = _xdo("type", "--clearmodifiers", "--delay", "12", "--", text, timeout=20 + int(len(text) * 0.05))
        how = "typed"
    if rc: return f"ERROR: {how} failed: {out}"
    time.sleep(SETTLE * 0.6)
    return f"{how} {len(text)} chars into '{active_window()[1]}'."

def press_key(keys):
    chords = norm_keys(keys)
    if not chords: return "ERROR: no keys given"
    wid = ensure_focus()
    if not wid: return "ERROR: no real window to send keys to. Use focus_window/open_app first."
    rc, out = _xdo("key", "--clearmodifiers", *chords)
    if rc or "No such key" in out: return f"ERROR: xdotool rejected keys {chords}: {out}"
    time.sleep(SETTLE)
    return f"pressed {' '.join(chords)}. {window_line()}"

# --------------------------------------------------------------------------- accessibility tree
_A11Y = r'''
import sys, time, pyatspi
SW, SH = int(sys.argv[1]), int(sys.argv[2]); want = sys.argv[3].lower()
T0, LIMIT, out = time.time(), 400, []
def walk(n, d):
    if len(out) >= LIMIT or d > 30 or time.time() - T0 > 8: return
    try:
        st = n.getState()
        if not st.contains(pyatspi.STATE_SHOWING): return
        role = n.getRoleName(); name = (n.name or "").strip()
        e = n.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
        if e.width > 0 and e.height > 0 and (name or role in ("text", "entry", "password text")):
            fl = ""
            if st.contains(pyatspi.STATE_FOCUSED): fl += " [focused]"
            if st.contains(pyatspi.STATE_CHECKED): fl += " [checked]"
            if st.contains(pyatspi.STATE_SELECTED): fl += " [selected]"
            if st.contains(pyatspi.STATE_EDITABLE): fl += " [editable]"
            out.append("%s '%s' @(%d,%d)%s" % (role, name[:60], int((e.x + e.width / 2) / SW * 1000), int((e.y + e.height / 2) / SH * 1000), fl))
        for i in range(n.childCount): walk(n.getChildAt(i), d + 1)
    except Exception: pass
wins = []
for app in pyatspi.Registry.getDesktop(0):
    try:
        for w in app:
            nm = (w.name or "")
            if nm in ("", "Sidekick"): continue
            if w.getState().contains(pyatspi.STATE_ACTIVE) or (want and want in nm.lower()): wins.append(w)
    except Exception: pass
for w in wins[:2]:
    out.append("== window: %s ==" % w.name); walk(w, 0)
print("\n".join(out) if len(out) > len(wins) else "NOACC")
'''

def a11y_target():
    ensure_focus()
    why = private_reason()
    if why: return f"WITHHELD: active window ('{why}') looks private; accessibility text not read."
    py = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
    _, title = active_window()
    rc, out = sh([py, "-c", _A11Y, str(SCREEN[0]), str(SCREEN[1]), title or ""], timeout=15)
    if "No module named 'pyatspi'" in out:
        return "AT-SPI unavailable (sudo apt install python3-pyatspi); use screenshot instead."
    if rc == 124: return "Accessibility tree timed out (app not responding to AT-SPI); use screenshot."
    if rc != 0: return f"Accessibility dump failed: {out[-300:]}. Use screenshot."
    if out.strip() == "NOACC":
        return "No accessible elements (app may not expose accessibility); use screenshot."
    return out

# --------------------------------------------------------------------------- apps
APP_DIRS = ["/usr/share/applications", "/usr/local/share/applications", f"{HOME}/.local/share/applications",
            "/var/lib/flatpak/exports/share/applications", f"{HOME}/.local/share/flatpak/exports/share/applications",
            "/var/lib/snapd/desktop/applications"]
_app_cache = {"t": 0, "apps": []}

def _parse_desktop(path):
    d, main = {}, False
    try:
        for line in open(path, encoding="utf-8", errors="replace"):
            line = line.strip()
            if line.startswith("["): main = (line == "[Desktop Entry]"); continue
            if main and "=" in line:
                k, v = line.split("=", 1)
                if k not in d: d[k] = v
    except OSError: pass
    return d

def desktop_apps():
    if time.time() - _app_cache["t"] < 60 and _app_cache["apps"]: return _app_cache["apps"]
    apps, seen = [], set()
    for dpath in APP_DIRS:
        try: names = os.listdir(dpath)
        except OSError: continue
        for fn in names:
            if not fn.endswith(".desktop") or fn in seen: continue
            d = _parse_desktop(os.path.join(dpath, fn))
            if d.get("Type", "Application") != "Application" or d.get("NoDisplay", "").lower() == "true" or d.get("Hidden", "").lower() == "true":
                continue
            seen.add(fn)
            apps.append({"id": fn[:-8], "name": d.get("Name", fn[:-8]), "generic": d.get("GenericName", ""),
                         "exec": d.get("Exec", ""), "kw": d.get("Keywords", ""), "wm": d.get("StartupWMClass", "")})
    _app_cache.update(t=time.time(), apps=apps)
    return apps

def find_apps(query, limit=8):
    q = re.sub(r"^(the|my|a)\s+|\s+(app|application|program)$", "", (query or "").strip().lower())
    if not q: return []
    scored = []
    for a in desktop_apps():
        n, i, g, k = a["name"].lower(), a["id"].lower(), a["generic"].lower(), a["kw"].lower()
        s = 0
        if q == n or q == i or q == i.split(".")[-1]: s = 100
        elif n.startswith(q): s = 85
        elif q in n: s = 70
        elif q in i: s = 60
        elif q in g: s = 55
        elif q in k: s = 40
        if s: scored.append((s, a))
    scored.sort(key=lambda t: (-t[0], len(t[1]["name"])))
    return [(s, a) for s, a in scored[:limit]]

def list_apps_text(query):
    res = find_apps(query, 10)
    if not res: return f"No installed app matches '{query}'. (If it isn't installed: web_search then run_sudo apt install, or flatpak.)"
    return "\n".join(f"{a['name']}  (id: {a['id']})  exec: {a['exec'][:80]}" for _, a in res)

_META = re.compile(r"[;&|<>$`\n]")

def resolve_launch(spec):
    """-> (shell_command, kind, label) or None.  kind: app|desktop|path|url|shell"""
    s = (spec or "").strip()
    if not s: return None
    if re.match(r"^[a-z][a-z0-9+.-]*://", s, re.I) or s.startswith("mailto:"):
        return f"xdg-open {shlex.quote(s)}", "url", s
    if _META.search(s): return s, "shell", s
    try: toks = shlex.split(s)
    except ValueError: return None
    if not toks: return None
    head = toks[0]
    p = os.path.realpath(os.path.expanduser(s)) if s.startswith(("/", "~", "./")) else ""
    if p and os.path.exists(p):
        if os.path.isfile(p) and os.access(p, os.X_OK): return shlex.quote(p), "app", p
        return f"xdg-open {shlex.quote(p)}", "path", p
    if have(head) or (os.path.isfile(os.path.expanduser(head)) and os.access(os.path.expanduser(head), os.X_OK)):
        return s, "app", head
    res = find_apps(s) or (find_apps(head) if len(toks) > 1 else [])
    if res and res[0][0] >= 55:
        a = res[0][1]
        if have("gtk-launch"): return f"gtk-launch {shlex.quote(a['id'])}", "desktop", a["name"]
        ex = re.sub(r"%[a-zA-Z]", "", a["exec"]).strip()
        if ex: return ex, "desktop", a["name"]
    return None

def open_app(spec, timeout=10):
    r = resolve_launch(spec)
    if not r:
        apps = list_apps_text(spec)
        return (f"FAILED: '{spec}' is not an installed command, file, URL or known app, so NOTHING was launched.\n"
                f"Closest installed apps:\n{apps}")
    cmd, kind, label = r
    head = label.split()[0].lower() if kind in ("app", "shell") else label.lower()
    before = {w["id"] for w in windows()}
    errlog = os.path.join(CACHE, f"launch_{os.getpid()}.log")
    ef = open(errlog, "wb")
    try:
        p = subprocess.Popen(cmd, shell=True, executable="/bin/bash", stdin=subprocess.DEVNULL, stdout=ef,
                             stderr=subprocess.STDOUT, cwd=HOME, env=clean_env(gui=True), start_new_session=True)
    except OSError as e:
        return f"FAILED to launch '{spec}': {e}"
    finally:
        ef.close()
    global TARGET
    end, can_see = time.time() + timeout, have("wmctrl")
    while time.time() < end:
        if can_see:
            new = [w for w in windows() if w["id"] not in before and w["id"] != SELF]
            if new:
                w = new[-1]; time.sleep(0.4); activate(w["id"]); TARGET = w["id"]
                return f"launched ({kind}: {label}). New window: '{w['title']}' [{w['wclass']}]. It is now focused."
        rc = p.poll()
        if rc not in (None, 0):
            return f"FAILED: '{spec}' exited with code {rc}.\n{_read_tail(errlog)}"
        if rc == 0 and time.time() > end - timeout + 2.5: break    # launcher exited, give window a short grace period
        time.sleep(0.35)
    err = _read_tail(errlog)
    try: os.remove(errlog)
    except OSError: pass
    w = find_window(head) if can_see else None
    if w:
        activate(w["id"]); TARGET = w["id"]
        return f"'{spec}' launched; no NEW window appeared but an existing one matches: '{w['title']}' [{w['wclass']}] - brought to front."
    if p.poll() is None:
        return f"WARNING: '{spec}' is running (pid {p.pid}) but no window appeared within {timeout}s. Check with list_windows/screenshot; do not assume it opened."
    return (f"WARNING: '{spec}' exited cleanly but no window appeared within {timeout}s - it may have failed silently, "
            f"opened elsewhere, or still be starting. Verify with list_windows/screenshot.\n{err}".strip())

# --------------------------------------------------------------------------- files
def expand(path): return os.path.realpath(os.path.expanduser(str(path)))
def in_home(p): return p.startswith(HOME + os.sep)
SENSITIVE = re.compile(r"(^|/)(\.ssh|\.gnupg|\.aws|\.netrc|\.password-store|\.kube|\.docker/config\.json|id_rsa|id_ed25519|logins\.json|key4\.db|cookies\.sqlite)(/|$)|/etc/shadow|\.config/sidekick/key")

def hidden_path(p):
    rel = os.path.relpath(p, HOME) if in_home(p) else p
    return any(part.startswith(".") for part in rel.split(os.sep) if part not in ("", "."))

def _backup(p):
    try:
        d = os.path.join(CACHE, "backups"); os.makedirs(d, exist_ok=True)
        base = os.path.join(d, time.strftime("%Y%m%d-%H%M%S_") + os.path.basename(p)); dst, i = base, 0
        while os.path.exists(dst): i += 1; dst = f"{base}.{i}"
        shutil.copy2(p, dst)
        with open(os.path.join(d, "index.jsonl"), "a") as f: f.write(json.dumps({"b": dst, "o": p, "t": time.time()}) + "\n")
        files = sorted(x for x in os.listdir(d) if x != "index.jsonl")
        for o in files[:-200]: os.remove(os.path.join(d, o))
    except OSError: pass

def undo_edit(path):
    """Restore the version of a file from before Sidekick's last write/edit (the undo itself is backed up too)."""
    p = expand(path)
    if not in_home(p): return "REFUSED: only files inside your home folder."
    try: rows = [json.loads(l) for l in open(os.path.join(CACHE, "backups", "index.jsonl")) if l.strip()]
    except (OSError, ValueError): rows = []
    rows = [r for r in rows if r.get("o") == p and os.path.exists(r.get("b", ""))]
    if not rows: return f"ERROR: no backup exists for {p} (only files Sidekick itself overwrote or edited are backed up)."
    r = rows[-1]
    if os.path.exists(p): _backup(p)
    try: shutil.copy2(r["b"], p)
    except OSError as e: return f"ERROR: {e}"
    return f"restored {p} to the version from {time.strftime('%H:%M:%S', time.localtime(r['t']))}. (The version before this undo was backed up too - undo again to redo.)"

def _atomic_write(p, content):
    d = os.path.dirname(p)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".sk_tmp_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f: f.write(content)
        if os.path.exists(p): shutil.copymode(p, tmp)
        os.replace(tmp, p)
    except BaseException:
        try: os.remove(tmp)
        except OSError: pass
        raise

def _lint(p):
    try:
        if p.endswith(".py"): cmd = [sys.executable, "-m", "py_compile", p]
        elif p.endswith(".sh"): cmd = ["bash", "-n", p]
        elif p.endswith(".json"): cmd = [sys.executable, "-c", "import json,sys;json.load(open(sys.argv[1]))", p]
        else: return ""
        rc, out = sh(cmd, timeout=15)
        return "" if rc == 0 else f"\nWARNING: syntax check failed:\n{out[-600:]}"
    except Exception: return ""

def write_file(path, content):
    p = expand(path); content = str(content)
    if not in_home(p): return "REFUSED: only files inside your home folder."
    if os.path.isdir(p): return f"ERROR: {p} is a directory."
    existed = os.path.exists(p)
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if existed: _backup(p)
        _atomic_write(p, content)
        back = open(p, encoding="utf-8", newline="").read()
    except OSError as e: return f"ERROR: {e}"
    if back != content: return "ERROR: verification failed - file on disk differs from what was written."
    return f"{'overwrote' if existed else 'created'} {p} ({len(content)} chars, {content.count(chr(10)) + 1} lines), verified on disk.{_lint(p)}"

def edit_file(path, old_text, new_text, replace_all=False):
    p = expand(path)
    if not in_home(p): return "REFUSED: only files inside your home folder."
    if not os.path.isfile(p): return f"ERROR: file not found: {p}"
    old_text, new_text = str(old_text), str(new_text)
    if not old_text: return "ERROR: old_text is empty."
    try: data = open(p, encoding="utf-8", newline="").read()
    except UnicodeDecodeError: return "ERROR: not a UTF-8 text file."
    except OSError as e: return f"ERROR: {e}"
    if old_text not in data and "\r\n" in data:
        old_text, new_text = old_text.replace("\r\n", "\n").replace("\n", "\r\n"), new_text.replace("\r\n", "\n").replace("\n", "\r\n")
    n = data.count(old_text)
    if n == 0:
        first = old_text.strip().splitlines()[0].strip() if old_text.strip() else ""
        near = [f"{i+1}: {l.strip()[:100]}" for i, l in enumerate(data.splitlines()) if first and first in l][:4]
        return "ERROR: old_text not found (must match exactly, including whitespace)." + (f"\nSimilar lines:\n" + "\n".join(near) if near else "")
    if n > 1 and not replace_all:
        lines = [str(data.count("\n", 0, m.start()) + 1) for m in re.finditer(re.escape(old_text), data)][:8]
        return f"ERROR: old_text matches {n} places (lines {', '.join(lines)}). Add more surrounding context or set replace_all=true."
    line = data.count("\n", 0, data.find(old_text)) + 1
    new = data.replace(old_text, new_text) if replace_all else data.replace(old_text, new_text, 1)
    try: _backup(p); _atomic_write(p, new)
    except OSError as e: return f"ERROR: {e}"
    return f"edited {p}: replaced {n if replace_all else 1} occurrence(s) (first at line {line}).{_lint(p)}"

def read_file(path, offset=0, limit=8000):
    p = expand(path)
    if os.path.isdir(p): return f"ERROR: {p} is a directory - use list_dir."
    if not os.path.exists(p): return f"ERROR: file not found: {p}"
    try:
        raw = open(p, "rb").read()
    except OSError as e: return f"ERROR: {e}"
    if b"\x00" in raw[:4096]: return f"binary file ({len(raw)} bytes) - not readable as text."
    text = raw.decode("utf-8", "replace")
    offset, limit = max(0, int(offset or 0)), max(1, min(int(limit or 8000), 30000))
    chunk = text[offset:offset + limit]
    hdr = f"[chars {offset}-{offset+len(chunk)} of {len(text)}]" + (" more available: call again with offset=%d" % (offset + len(chunk)) if offset + len(chunk) < len(text) else " [end of file]")
    return hdr + "\n" + chunk

def list_dir(path="~"):
    p = expand(path or "~")
    if not os.path.isdir(p): return f"ERROR: not a directory: {p}"
    try: names = sorted(os.listdir(p), key=str.lower)
    except OSError as e: return f"ERROR: {e}"
    rows = []
    for n in names[:300]:
        fp = os.path.join(p, n)
        try:
            st = os.lstat(fp); kind = "d" if os.path.isdir(fp) else ("l" if os.path.islink(fp) else "f")
            rows.append(f"{kind} {st.st_size:>10}  {n}{'/' if kind == 'd' else ''}")
        except OSError: rows.append(f"? {n}")
    return f"{p}  ({len(names)} entries)\n" + "\n".join(rows) + ("\n...[more entries not shown]" if len(names) > 300 else "")

# --------------------------------------------------------------------------- environment description
def missing_deps():
    req = [b for b in ("xdotool", "wmctrl", "scrot") if not have(b)]
    opt = [b for b in ("xclip", "xprop", "gtk-launch", "pkexec") if not have(b)]
    return req, opt

def env_snapshot():
    refresh_screen()
    info = [f"USER={os.environ.get('USER', '?')}", f"HOME={HOME}", f"SCREEN={SCREEN[0]}x{SCREEN[1]}",
            f"NOW={time.strftime('%A %Y-%m-%d %H:%M %Z')}"]
    try:
        for line in open("/etc/os-release"):
            if line.startswith("PRETTY_NAME="): info.append("OS=" + line.split("=", 1)[1].strip().strip('"')); break
    except OSError: pass
    info.append(f"DESKTOP={os.environ.get('XDG_CURRENT_DESKTOP', 'unknown')}")
    info.append("PKG_MANAGERS=" + ",".join(m for m in ("apt", "flatpak", "snap", "pip3", "npm", "cargo") if have(m)))
    info.append("CLI_TOOLS=" + ",".join(t for t in ("git", "python3", "node", "docker", "curl", "wget", "code", "nemo", "xed", "gnome-terminal",
                                                    "playerctl", "pactl", "nmcli", "brightnessctl", "xclip", "notify-send", "ffmpeg") if have(t)))
    try:
        import tools_web
        info.append("BROWSER=Zen Browser" + ("" if tools_web.zen_cmd()[0] != "xdg-open" else " (not found; xdg-open fallback)"))
    except Exception: info.append("BROWSER=Zen Browser")
    wid, title = active_window()
    if wid and wid != SELF: info.append(f"ACTIVE_WINDOW={'(private window, hidden)' if PRIVATE_RE.search(title or '') else title}")
    elif TARGET:
        info.append(f"LAST_USER_WINDOW={next((w['title'] for w in windows() if w['id']==TARGET), '?')}")
    return " | ".join(info)


def check_setup():
    """Report what's missing for each Sidekick capability, with the exact fix command."""
    req, opt = missing_deps()
    lines = []
    def row(ok, what, fix=""): lines.append(("OK    " if ok else "MISSING ") + what + (f"  -> fix: {fix}" if not ok and fix else ""))
    for b in ("xdotool", "wmctrl", "scrot"): row(b not in req, b, "run_sudo: apt install -y xdotool wmctrl scrot")
    row(have("xclip"), "xclip (long-text paste)", "run_sudo: apt install -y xclip")
    row(have("xprop"), "xprop", "run_sudo: apt install -y x11-utils")
    row(have("notify-send"), "notify-send (reminders)", "run_sudo: apt install -y libnotify-bin")
    row(os.environ.get("XDG_SESSION_TYPE", "x11") != "wayland", "X11 session (Wayland blocks all GUI control)", "log out, pick 'Cinnamon' (not Wayland) on the login screen")
    row(have("pkexec"), "pkexec (admin commands)", "run_sudo: apt install -y policykit-1")
    try:
        import PIL; row(True, "PIL (zoom/grid/change detection)")
    except ImportError: row(False, "python3-pil (zoom/grid/change detection)", "run_sudo: apt install -y python3-pil  (then restart Sidekick)")
    rc, _ = sh(["/usr/bin/python3", "-c", "import pyatspi"]); row(rc == 0, "pyatspi (read_ui_tree)", "run_sudo: apt install -y python3-pyatspi")
    rc, out = sh("gsettings get org.gnome.desktop.interface toolkit-accessibility"); row("true" in out, "accessibility enabled", "run_command: gsettings set org.gnome.desktop.interface toolkit-accessibility true")
    row(have("soffice") or have("libreoffice"), "LibreOffice", "run_sudo: apt install -y libreoffice-writer")
    try:
        import tools_web; row(tools_web.zen_cmd()[0] != "xdg-open", "Zen Browser found", "tell the user where Zen is installed")
    except Exception: pass
    return "\n".join(lines)


# --------------------------------------------------------------------------- clipboard / reminders / window control
def get_clipboard():
    if not have("xclip"): return "ERROR: xclip not installed (sudo apt install xclip)"
    try:
        r = subprocess.run(["xclip", "-selection", "clipboard", "-o"], capture_output=True, timeout=5, env=clean_env(gui=True))
    except Exception as e: return f"ERROR: {e}"
    if r.returncode != 0: return "clipboard is empty or holds non-text data (e.g. an image)"
    t = r.stdout.decode("utf-8", "replace")
    return (t[:8000] + (f"\n[truncated, {len(t)} chars total]" if len(t) > 8000 else "")) or "[clipboard empty]"

def set_clipboard(text):
    if not have("xclip"): return "ERROR: xclip not installed (sudo apt install xclip)"
    return f"clipboard set ({len(str(text))} chars)" if _set_clipboard(str(text)) else "ERROR: could not set clipboard"

def remind(seconds, message):
    try: sec = int(float(seconds))
    except (TypeError, ValueError): return "ERROR: seconds must be a number"
    if not 1 <= sec <= 7 * 86400: return "ERROR: delay must be between 1 second and 7 days"
    msg = " ".join(str(message).split())[:200] or "Reminder"
    if not have("notify-send"): return "ERROR: notify-send missing (sudo apt install libnotify-bin)"
    env = clean_env(gui=True); env["SK_MSG"] = msg
    subprocess.Popen(["bash", "-c", f'sleep {sec}; notify-send -u critical -t 0 "Sidekick reminder" "$SK_MSG"'], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=env)
    return f"reminder set for {time.strftime('%H:%M', time.localtime(time.time() + sec))} (in {sec}s): '{msg}'. It fires only while the computer is on and you stay logged in."

def window_state(wid):
    rc, out = sh(["xprop", "-id", str(wid), "_NET_WM_STATE"], timeout=4)
    return ", ".join(re.findall(r"_NET_WM_STATE_(\w+)", out)) or "normal"

def window_control(title, action):
    w = find_window(title)
    if not w: return f"ERROR: no window matches '{title}'. Open windows:\n{list_windows_text()}"
    a, wid, hid = str(action).lower().strip(), w["id"], hex(w["id"])
    if a in ("close",): return close_window(w["title"])
    if a in ("minimize", "min"): sh(["xdotool", "windowminimize", str(wid)], timeout=5)
    elif a in ("maximize", "max"): sh(["wmctrl", "-i", "-r", hid, "-b", "add,maximized_vert,maximized_horz"], timeout=5)
    elif a == "restore":
        sh(["wmctrl", "-i", "-r", hid, "-b", "remove,maximized_vert,maximized_horz"], timeout=5)   # wmctrl honors max 2 props per call
        sh(["wmctrl", "-i", "-r", hid, "-b", "remove,fullscreen"], timeout=5); activate(wid)
    elif a == "fullscreen": sh(["wmctrl", "-i", "-r", hid, "-b", "add,fullscreen"], timeout=5)
    elif a == "unfullscreen": sh(["wmctrl", "-i", "-r", hid, "-b", "remove,fullscreen"], timeout=5)
    elif a.startswith("workspace:"):
        try: n = int(a.split(":")[1]) - 1
        except ValueError: return "ERROR: use workspace:N (1-based)"
        sh(["wmctrl", "-i", "-r", hid, "-t", str(max(0, n))], timeout=5)
    else: return "ERROR: action must be minimize|maximize|restore|fullscreen|unfullscreen|close|workspace:N"
    time.sleep(0.4)
    return f"'{w['title']}': {a} requested. State now: {window_state(wid)}"

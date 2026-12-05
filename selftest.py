#!/usr/bin/env python3
"""Run on your Mint box:  ~/sidekick/venv/bin/python ~/sidekick/selftest.py [--api]
Checks every layer Sidekick depends on and tells you exactly what's broken."""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tools_sys as ts, tools_web as tw
bad = 0
def t(name, ok, detail=""):
    global bad; bad += (not ok); print(("  ok   " if ok else "  FAIL ") + name + (f"  -> {detail}" if detail and not ok else ""))
print("Dependencies")
req, opt = ts.missing_deps()
t("required tools (xdotool wmctrl scrot)", not req, "sudo apt install xdotool wmctrl scrot xclip  | missing: " + ",".join(req))
t("notify-send (reminders)", ts.have("notify-send"), "sudo apt install libnotify-bin")
t("X11 session (not Wayland)", os.environ.get("XDG_SESSION_TYPE", "x11") != "wayland", "log out and pick the Cinnamon (X11) session")
t("optional tools (xclip xprop gtk-launch pkexec)", not opt, "missing: " + ",".join(opt))
try: import gi; gi.require_version("Gtk", "3.0"); t("GTK3 python bindings in this python", True)
except Exception as e: t("GTK3 python bindings", False, f"venv needs --system-site-packages ({e})")
try: import PIL; t("PIL (zoom / grid / change detection)", True)
except ImportError: t("PIL (zoom / grid / change detection)", False, "sudo apt install python3-pil")
t("LibreOffice (documents)", ts.have("soffice") or ts.have("libreoffice"), "sudo apt install libreoffice-writer")
rc, out = ts.sh(["/usr/bin/python3", "-c", "import pyatspi"]); t("pyatspi (read_ui_tree)", rc == 0, "sudo apt install python3-pyatspi")
rc, out = ts.sh("gsettings get org.gnome.desktop.interface toolkit-accessibility"); t("toolkit accessibility enabled", "true" in out, "gsettings set org.gnome.desktop.interface toolkit-accessibility true  (then restart apps)")
print("Shell"); t0 = time.time(); ts.sh("sleep 20 &", timeout=10); t("background command returns immediately", time.time() - t0 < 3)
print("Desktop")
t("window list", bool(ts.windows()), "wmctrl found no windows"); img, err = ts.try_screenshot(); t("screenshot", bool(img), err)
print("Apps"); t("app lookup finds something", bool(ts.desktop_apps()))
print("Web"); r = tw.web_search("linux mint cinnamon version"); t("web_search", not r.startswith("ERROR"), r[:200])
r = tw.fetch_url("https://example.com"); t("fetch_url", "Example Domain" in r, r[:200]); print("       zen command:", tw.zen_cmd())
if "--api" in sys.argv:
    import brain; print("Gemini"); 
    try: r = brain.call([{"role": "user", "parts": [{"text": "Reply with the single word: pong"}]}], "Be brief."); t(f"API reachable via {r['_model']}", True)
    except Exception as e: t("Gemini API", False, str(e))
print("\nAll good." if not bad else f"\n{bad} problem(s) above."); sys.exit(1 if bad else 0)

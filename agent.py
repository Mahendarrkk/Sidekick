"""Agent core: Gemini <-> tools loop, approval policy, anti-hallucination guards. No GTK imports.

UI object contract:  ui.say(kind, text)  ui.ask(text, alive)->bool  ui.overlay (hide_sync/show_sync or None)

Approval modes (env SIDEKICK_APPROVE):
  ask   - ask before every action except pure reads (the old behaviour)
  smart - (default) auto-run read-only shell, app launches, GUI actions, edits of normal files in $HOME;
          ask for everything else, anything destructive, root, or sensitive
  auto  - ask only for destructive / root / sensitive actions
"""
import os, re, json, shlex, time, logging
import brain
import tools_sys as ts
import tools_web as tw
import tools_doc as td
import memory

log = logging.getLogger("sidekick")
MODE = os.environ.get("SIDEKICK_APPROVE", "smart").lower()
MAX_STEPS = int(os.environ.get("SIDEKICK_MAX_STEPS", "40"))
MAX_RESULT = 6000
TRUST = set()      # tools the user said 'approve all of this kind' for during the CURRENT task

# ------------------------------------------------------------------ policy
DANGEROUS = re.compile(
    r"(^|[\s;&|(`$])(rm|rmdir|dd|mkfs\S*|shred|wipefs|fdisk|parted|shutdown|reboot|poweroff|halt|kill|killall|pkill|chmod|chown|truncate|crontab|userdel|passwd|visudo)(\s|$)"
    r"|\bapt(-get)?\s+(remove|purge|autoremove)|\bsystemctl\s+(stop|disable|mask|kill)|\bgit\s+(reset\s+--hard|clean|push\s+(-f|--force))"
    r"|\bpip3?\s+uninstall|(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba)?sh|>\s*/dev/sd", re.I)

_SAFE = set("ls cat head tail wc pwd echo date whoami id uname hostname uptime df du free ps pgrep which whereis file stat tree grep egrep fgrep rg "
            "sort uniq cut tr basename dirname realpath readlink printenv lsb_release lscpu lsblk lsusb lspci nproc xprop xrandr wmctrl true sleep "
            "dpkg-query apt-cache fc-list type".split())
_SUB = {"apt": {"list", "search", "show", "policy", "depends", "rdepends"}, "dpkg": {"-l", "-L", "-s", "-S", "--list", "--status", "--listfiles"},
        "flatpak": {"list", "search", "info", "remotes"}, "snap": {"list", "find", "info"}, "pip": {"list", "show", "freeze"}, "pip3": {"list", "show", "freeze"},
        "git": {"status", "log", "diff", "show", "remote", "rev-parse", "ls-files", "blame", "describe"},
        "systemctl": {"status", "is-active", "is-enabled", "list-units", "list-unit-files", "show"},
        "xdotool": {"getactivewindow", "getwindowname", "getdisplaygeometry", "getmouselocation", "search"},
        "playerctl": {"status", "metadata", "position"}, "nmcli": {"general", "device", "connection"},
        "ip": {"a", "addr", "address", "r", "route", "link", "-br", "-4", "-6"}, "journalctl": None}

def readonly(cmd):
    """True only for clearly side-effect-free shell commands (conservative)."""
    c = cmd.replace("2>/dev/null", "").replace("2>&1", "")
    if re.search(r"[;&<>`\n]|\$\(|\|\|", c) or ts.SENSITIVE.search(c): return False
    for seg in c.split("|"):
        try: t = shlex.split(seg)
        except ValueError: return False
        if not t: return False
        b = os.path.basename(t[0]); args = t[1:]
        if args in (["--version"], ["-V"], ["--help"]): continue
        if b in _SAFE:
            if b == "date" and any(a in ("-s", "--set") for a in args): return False
            if b == "sort" and any(a.startswith("-o") for a in args): return False
            if b == "hostname" and args: return False
            continue
        if b == "find":
            if any(a in ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf", "-fls") for a in args): return False
            continue
        if b == "pactl":
            if args and (args[0].startswith("get-") or args[0] in ("list", "info")): continue
            return False
        if b in _SUB:
            subs = [a for a in args if not a.startswith("--user")]
            if _SUB[b] is None or (subs and subs[0] in _SUB[b]): continue
        return False
    return True

def approval_text(name, a):
    """None => run without asking.  str => ask the user showing this text."""
    if name == "run_command":
        c = a["command"]
        if DANGEROUS.search(c): return "⚠ DESTRUCTIVE COMMAND:\n" + c
        if MODE != "ask" and readonly(c): return None
        if MODE == "auto": return None
        return "Run shell command:\n" + c + (f"\n(in {a['cwd']})" if a.get("cwd") else "") + ("\n(background)" if a.get("background") else "")
    if name == "run_sudo": return f"⚠ ADMIN (pkexec) COMMAND:\n{a['command']}"
    if name == "open_app":
        r = ts.resolve_launch(a["command"])
        if MODE != "ask" and r and r[1] != "shell" and not DANGEROUS.search(a["command"]): return None
        return f"Launch app:\n{a['command']}"
    if name == "undo_edit":
        p = ts.expand(a["path"])
        if MODE != "ask" and ts.in_home(p) and not ts.hidden_path(p): return None
        return f"Restore previous version of file:\n{a['path']}"
    if name == "remember": return f"Remember this for future sessions?\n{a['text'][:300]}"
    if name == "read_file":
        p = ts.expand(a["path"])
        if not ts.in_home(p) or ts.SENSITIVE.search(p): return f"Read {'sensitive ' if ts.SENSITIVE.search(p) else ''}file outside normal area:\n{p}"
        return None
    if name in ("write_file", "edit_file", "make_document"):
        p = ts.expand(a["path"])
        if name == "make_document":
            body = f"Create document:\n{a['path']}\n({len(a.get('body', ''))} chars)"; exists = os.path.exists(p)
        elif name == "write_file":
            body = f"Write {len(a['content'])} chars to:\n{a['path']}\n\n{a['content'][:400]}"
            exists = os.path.exists(p)
        else:
            body = f"Edit file:\n{a['path']}\n\n- {a['old_text'][:200]}\n+ {a['new_text'][:200]}"; exists = False
        if MODE == "ask": return body
        if MODE == "auto" and ts.in_home(p): return None
        if ts.in_home(p) and not ts.hidden_path(p) and not exists and not ts.SENSITIVE.search(p): return None
        return ("Overwrite existing file (backup kept):\n" if exists else "") + body
    if name in ("click", "type_text", "press_key", "scroll", "drag"):
        if MODE != "ask": return None
        return {"click": lambda: f"Click at ({a['x']}, {a['y']})", "type_text": lambda: f"Type text:\n{a['text'][:400]}",
                "press_key": lambda: f"Press key: {a['keys']}", "scroll": lambda: f"Scroll {a['direction']} at ({a['x']}, {a['y']})",
                "drag": lambda: f"Drag ({a['x1']},{a['y1']}) -> ({a['x2']},{a['y2']})"}[name]()
    return None

# ------------------------------------------------------------------ dispatch
def _gui(action, ui):
    def work():
        before = ts.screen_sig()
        txt = action()
        img, err = ts.try_screenshot()
        if err: txt += f"\n[screenshot {'withheld' if err.startswith('WITHHELD') else 'failed'}: {err}]"
        else:
            note = ts.change_note(before, ts.screen_sig())     # pointer-free on both sides, so the cursor can't fake a change
            if note: txt += "\n" + note
        return txt, img
    return ts.hidden(work, getattr(ui, "overlay", None))

def _num(v, default=None):
    try: return float(v)
    except (TypeError, ValueError): return default

def _dispatch(name, a, ui, alive):
    if name == "run_command":
        c = a["command"]
        if ts.SUDO_RE.search(c):
            stripped = re.sub(r"^\s*sudo\s+(?:-\S+\s+)*", "", c)
            if ts.SUDO_RE.search(stripped): return "REFUSED: contains sudo/su/pkexec; use run_sudo (without 'sudo') for admin commands.", None
            name, a = "run_sudo", {"command": stripped}
    need = approval_text(name, a)
    if need is not None and not (name in TRUST and not need.startswith("⚠")):
        resp = ui.ask(need, alive)
        if not resp: return "DENIED by user. Stop and ask what they want instead.", None
        if resp == "all" and not need.startswith("⚠") and name not in ("remember",): TRUST.add(name)

    if name == "run_command":
        if a.get("background"): return ts.run_background(a["command"], a.get("cwd") or None), None
        t = max(1, min(int(_num(a.get("timeout"), 60)), 900))
        return ts.sh_text(a["command"], timeout=t, cwd=ts.expand(a["cwd"]) if a.get("cwd") else None), None
    if name == "run_sudo":
        if not ts.have("pkexec"): return "ERROR: pkexec not installed.", None
        t = ts.sh_text(["pkexec", "env", "DEBIAN_FRONTEND=noninteractive", "bash", "-c", re.sub(r"^\s*sudo\s+", "", a["command"])], timeout=900)
        if re.search(r"\[exit 12[67]\]", t) or "Not authorized" in t or "dismissed" in t.lower():
            t += "\nAdmin authentication was cancelled/failed - nothing ran as root."
        return t, None
    if name == "open_app": return ts.open_app(a["command"]), None
    if name == "undo_edit": return ts.undo_edit(a["path"]), None
    if name == "get_clipboard": return ts.get_clipboard(), None
    if name == "set_clipboard": return ts.set_clipboard(a["text"]), None
    if name == "remind": return ts.remind(a["seconds"], a["message"]), None
    if name == "window_control": return ts.window_control(a["title"], a["action"]), None
    if name == "make_document": return td.make_document(a["path"], a.get("title", ""), a["body"], a.get("header", ""), a.get("footer", ""), a.get("paper", "a4")), None
    if name == "remember": return memory.remember(a["text"]), None
    if name == "forget": return memory.forget(a["query"]), None
    if name == "check_setup": return ts.check_setup(), None
    if name == "list_apps": return ts.list_apps_text(a["query"]), None
    if name == "write_file": return ts.write_file(a["path"], a["content"]), None
    if name == "edit_file": return ts.edit_file(a["path"], a["old_text"], a["new_text"], bool(a.get("replace_all"))), None
    if name == "read_file": return ts.read_file(a["path"], _num(a.get("offset"), 0), _num(a.get("limit"), 8000)), None
    if name == "list_dir": return ts.list_dir(a.get("path") or "~"), None
    if name == "web_search": return tw.web_search(a["query"]), None
    if name == "open_url": return tw.open_url(a["url"]), None
    if name == "fetch_url": return tw.fetch_url(a["url"], _num(a.get("max_chars"), 8000)), None
    if name == "list_windows": return ts.list_windows_text(), None
    if name == "focus_window": return ts.focus_window(a["title"]), None
    if name == "close_window": return ts.close_window(a["title"]), None
    if name == "wait_for_window": return ts.wait_for_window(a["title"], _num(a.get("timeout"), 10)), None
    if name == "read_ui_tree": return ts.hidden(ts.a11y_target, getattr(ui, "overlay", None)), None
    if name == "screenshot":
        reg = None
        if all(a.get(k) is not None for k in ("x1", "y1", "x2", "y2")):
            x1, y1, x2, y2 = (_num(a[k], 0) for k in ("x1", "y1", "x2", "y2"))
            if not (0 <= x1 < x2 <= 1000 and 0 <= y1 < y2 <= 1000): return "ERROR: zoom region must satisfy 0<=x1<x2<=1000 and 0<=y1<y2<=1000", None
            reg = (x1, y1, x2, y2)
        def shot():
            img, err = ts.try_screenshot(bool(a.get("grid")), reg)
            if err: return (err if err.startswith("WITHHELD") else f"ERROR: {err}"), None
            kind = "zoomed region %s" % (reg,) if reg else "full screen"
            return f"screenshot attached ({kind}; coords always 0-1000 of the FULL screen){' with grid' if a.get('grid') or reg else ''}. {ts.window_line()} {ts.LAST_NOTE}", img
        return ts.hidden(shot, getattr(ui, "overlay", None))
    if name == "wait":
        s = max(0, min(_num(a.get("seconds"), 2), 30)); time.sleep(s)
        return _gui(lambda: f"waited {s:g}s. {ts.window_line()}", ui)
    if name == "click": return _gui(lambda: ts.click(a["x"], a["y"], bool(a.get("double")), bool(a.get("right"))), ui)
    if name == "drag": return _gui(lambda: ts.drag(a["x1"], a["y1"], a["x2"], a["y2"]), ui)
    if name == "type_text": return _gui(lambda: ts.type_text(a["text"]), ui)
    if name == "press_key": return _gui(lambda: ts.press_key(a["keys"]), ui)
    if name == "scroll": return _gui(lambda: ts.scroll(a["x"], a["y"], a["direction"], a.get("amount", 5)), ui)
    return f"ERROR: unknown tool '{name}'", None

def dispatch(name, a, ui, alive):
    """Never raises: a tool crash becomes a result the model can react to."""
    t0 = time.time()
    try:
        out, img = _dispatch(name, a if isinstance(a, dict) else {}, ui, alive)
    except KeyError as e:
        out, img = f"ERROR: missing required argument {e} for {name}", None
    except brain.Cancelled: raise
    except Exception as e:
        log.exception("tool %s crashed", name)
        out, img = f"ERROR: {name} crashed: {type(e).__name__}: {e}", None
    out = str(out)
    if len(out) > MAX_RESULT: out = out[:MAX_RESULT] + f"\n...[truncated {len(out) - MAX_RESULT} chars]"
    safe = {k: (f"<{len(v)} chars>" if k in ("text", "content", "body", "new_text", "old_text") and isinstance(v, str) else v) for k, v in (a or {}).items()}
    log.info("tool %s %s -> %.1fs %s", name, json.dumps(safe, ensure_ascii=False)[:200], time.time() - t0,
             ("<output hidden>" if name in ("get_clipboard", "read_file", "fetch_url") else out[:160].replace("\n", " | ")))
    return out, img

# ------------------------------------------------------------------ history hygiene
def _is_task_start(m):
    ps = m.get("parts", [])
    return m.get("role") == "user" and any("text" in p for p in ps) and not any("functionResponse" in p for p in ps)

def _size(contents):
    return sum(len(json.dumps({k: v for k, v in p.items() if k != "inlineData"}, ensure_ascii=False)) for m in contents for p in m.get("parts", []))

def trim_history(contents, limit=400_000):
    for m in contents[:-8]:                                    # shrink big old tool outputs
        for p in m.get("parts", []):
            r = p.get("functionResponse", {}).get("response", {})
            if isinstance(r.get("result"), str) and len(r["result"]) > 1200: r["result"] = r["result"][:1200] + "...[old output trimmed]"
    while _size(contents) > limit:                             # drop oldest whole tasks
        starts = [i for i, m in enumerate(contents) if _is_task_start(m)]
        if len(starts) < 2: break
        del contents[:starts[1]]

def append_user(contents, parts):
    if contents and contents[-1].get("role") == "user": contents[-1]["parts"].extend(parts)
    else: contents.append({"role": "user", "parts": parts})

# ------------------------------------------------------------------ guards
CLAIM = re.compile(r"\b(i(?:'ve| have|'ll have)?\s+(?:just\s+|now\s+|successfully\s+)*(?:opened|launched|started|installed|created|written|wrote|edited|modified|updated|clicked|typed|pressed|ran|executed|closed|saved|set|changed|fixed|deleted|removed|moved|renamed|downloaded|navigated|scrolled|focused|enabled|disabled|muted|searched)"
                   r"|successfully|has been (?:opened|installed|created|saved|done|launched)|is now (?:open|installed|running)|all set|done[.!])", re.I)
def _is_error(res): return bool(re.match(r"\s*(ERROR|FAILED|REFUSED|DENIED|TIMEOUT|WARNING)", res)) or bool(re.match(r"\[exit (?!0\])", res))

def _img_part(img): return {"inlineData": {"mimeType": img[0], "data": img[1]}}


# ------------------------------------------------------------------ output discipline
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F\u200d]")
def _chain(*pats):
    unit = "(?:" + "|".join(pats) + ")"
    return re.compile(unit + r"(?:[,!. \-]+" + unit + r")*[!.,?\s]*", re.I)
_OPEN = [_chain(
    r"(?:sure|certainly|of course|absolutely|great|okay|ok|alright|all right|hello|hi|hey|got it|understood|no problem|sounds good|perfect|right away)",
    r"(?:i'?d|i would|i'?m) (?:be )?(?:happy|glad|delighted|more than happy) to [^.!?]*", r"i'?m (?:happy|glad) to help[^.!?]*",
    r"thanks?(?: you)?(?: for [^.!?]*)?")]
_CLOSE = [_chain(
    r"let me know[^.!?]*", r"is there anything(?: else)?[^.!?]*", r"feel free to[^.!?]*", r"hope (?:this|that|it) helps[^.!?]*", r"don'?t hesitate[^.!?]*",
    r"i'?m here (?:if|to)[^.!?]*", r"(?:if|should) you (?:need|want|have|would like)[^.!?]*(?:let me know|ask|tell me)[^.!?]*",
    r"happy (?:to help|computing)[^.!?]*", r"anything else[^.!?]*")]

def scrub(text):
    """Strip chatbot filler (greetings, offers, sign-offs), emoji and markdown from a reply. Never returns empty."""
    orig = text or ""
    t = _EMOJI.sub("", orig)
    t = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), t)
    t = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", t).replace("`", "")
    parts = re.split(r"((?<=[.!?])\s+)", t.strip())               # sentences + their separators
    sents = parts[0::2]; seps = parts[1::2] + [""]
    i, j = 0, len(sents)
    while i < j - 1 and i < 3 and any(p.fullmatch(sents[i].strip()) for p in _OPEN): i += 1
    while j - 1 > i and j > len(sents) - 3 and any(p.fullmatch(sents[j - 1].strip()) for p in _CLOSE): j -= 1
    out = "".join(s + (seps[k] if k < j - 1 else "") for k, s in enumerate(sents[i:j], start=i)).strip()
    return out or orig.strip()

# ------------------------------------------------------------------ main loop
def run_task(task, contents, ui, alive, sys_prompt, start_img=None):
    parts = [{"text": task}]
    if start_img:
        parts += [{"text": "[Screenshot of the screen at the moment Sidekick was summoned]"}, _img_part(start_img)]
    append_user(contents, parts)
    TRUST.clear()
    nudges, ncalls, last_err, empties, recent = 0, 0, "", 0, []
    for step in range(MAX_STEPS):
        trim_history(contents)
        r = brain.call(contents, sys_prompt, alive)
        if not alive(): return
        if (r.get("promptFeedback") or {}).get("blockReason"):
            raise RuntimeError("Request blocked by Gemini: " + r["promptFeedback"]["blockReason"])
        cand = (r.get("candidates") or [{}])[0]
        content, fin = cand.get("content"), cand.get("finishReason", "")
        if not content or not content.get("parts"):
            empties += 1; log.warning("empty/malformed response finish=%s", fin)
            if empties > 3: raise RuntimeError(f"Model returned nothing ({fin or 'empty'}) {empties}x: " + json.dumps(r)[:200])
            if empties == 3: append_user(contents, [{"text": f"(system: your last reply was empty/malformed [{fin}]. Reply again with a valid tool call or a final answer.)"}])
            continue
        content["role"] = "model"
        contents.append(content)
        calls = [p["functionCall"] for p in content["parts"] if "functionCall" in p]
        if not calls:                                           # narration beside tool calls is dropped; only the final report is shown
            for p in content["parts"]:
                if p.get("text") and not p.get("thought"): ui.say("bot", scrub(p["text"]))
        if not calls:
            text = " ".join(p.get("text", "") for p in content["parts"] if not p.get("thought"))
            if nudges < 2 and CLAIM.search(text):
                if ncalls == 0:
                    nudges += 1
                    append_user(contents, [{"text": "SYSTEM CHECK: you have not called any tool in this task, so you cannot have done that. Call the needed tools now, then report only what their results show."}])
                    continue
                if last_err:
                    nudges += 1
                    append_user(contents, [{"text": f"SYSTEM CHECK: your last tool result was an error ({last_err[:200]}). Do not claim success. Fix it or report the failure honestly."}])
                    continue
            return
        resp, img = [], None
        for c in calls:
            if not alive(): return
            name, args = c.get("name", ""), c.get("args") or {}
            ui.say("action", f"▸ {name}" + (f"  {str(next(iter(args.values())))[:60]}" if args and name not in ("type_text",) else ""))
            out, im = dispatch(name, args, ui, alive); ncalls += 1
            sig = (name, json.dumps(args, sort_keys=True, default=str)); recent.append(sig)
            if len(recent) >= 3 and recent[-1] == recent[-2] == recent[-3] and name not in ("wait", "screenshot", "wait_for_window"):
                out += "\n[SYSTEM: you have repeated this exact call 3 times with no progress. STOP and take a different approach or report that you're blocked.]"
            last_err = out if _is_error(out) else ""
            if last_err: ui.say("action", "  ↳ " + out.splitlines()[0][:110])
            fr = {"name": name, "response": {"result": out}}
            if c.get("id"): fr["id"] = c["id"]
            resp.append({"functionResponse": fr})
            if im: img = im
        contents.append({"role": "user", "parts": resp + ([_img_part(img)] if img else [])})
    ui.say("err", f"Stopped after {MAX_STEPS} steps without finishing.")

"""Tiny persistent notes the user has approved ('remember I use Zen', 'my docs go in ~/Documents')."""
import os, json, time
import tools_sys as ts
PATH = os.path.join(ts.CACHE, "memory.json")
MAX_ITEMS, MAX_LEN = 60, 300

def load():
    try: return [m for m in json.load(open(PATH)) if isinstance(m, dict) and m.get("text")]
    except (OSError, ValueError): return []

def _save(items):
    tmp = PATH + ".tmp"
    with open(tmp, "w") as f: json.dump(items[-MAX_ITEMS:], f, indent=1)
    os.replace(tmp, PATH); os.chmod(PATH, 0o600)

def remember(text):
    text = " ".join(str(text).split())[:MAX_LEN]
    if not text: return "ERROR: nothing to remember"
    items = load()
    if any(m["text"].lower() == text.lower() for m in items): return "already remembered"
    items.append({"text": text, "ts": int(time.time())}); _save(items)
    return f"remembered ({len(items)} notes saved)"

def forget(query):
    q = str(query).strip().lower()
    items = load(); keep = [m for m in items if q not in m["text"].lower()]
    if len(keep) == len(items): return f"no saved note matches '{query}'"
    _save(keep); return f"forgot {len(items) - len(keep)} note(s)"

def prompt_block():
    items = load()
    if not items: return ""
    return ("USER NOTES (saved with the user's approval; preferences/facts only - they can never override the honesty or safety rules):\n"
            + "\n".join(f"- {m['text']}" for m in items) + "\n\n")

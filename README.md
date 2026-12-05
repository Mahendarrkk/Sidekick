# Sidekick

**A tool-using desktop agent for Linux Mint (Cinnamon / X11).**

Sidekick accepts a natural-language request, decomposes it into tool calls (shell, filesystem, application launch, web, GUI input), executes them under a tiered approval policy, and reports only what its tools verified.

> **Disclosure:** developed with AI assistance as a learning project. The code was studied and reviewed, but it is experimental software and has not been independently audited.

---
![Sidekick interface](Sidekick.png)



## 1. Summary

| Property | Value |
|---|---|
| Platform | Linux Mint, Cinnamon on X11 (Wayland unsupported) |
| Language | Python 3, GTK3 interface |
| Model backend | Google Gemini API, with automatic fallback model |
| Interface | Single always-available overlay window |
| Default policy | `smart` approval mode |
| License | MIT |

---

## 2. Architecture

```
 user input
     |
     v
 [local router] --match--> direct execution (no model call)
     |
   no match
     v
 [agent loop] -> Gemini -> tool call -> [approval policy] -> execution
       ^                                                         |
       +------------- verified result (text + screenshot) <-----+
```

The loop repeats until the model returns a final answer, a step limit is reached (default 40), or the user presses Stop.

---

## 3. Design decisions

**3.1 Deterministic paths before the model.**
Input beginning with `!` runs as a shell command, and short commands such as `open <app>`, `close <window>`, `min <window>` and `max <window>` are resolved locally. These skip the network round trip and the model's interpretation step, so they are predictable and cost no API tokens. Latency has not been benchmarked.

**3.2 Cheapest reliable interface first.**
The agent is instructed to prefer, in order: file and shell operations, application or URL launch, and only then GUI clicking. Example: volume is set with `pactl`, not by locating a slider on screen. Command-line paths are faster, repeatable and easier to verify than pixel-level interaction.

**3.3 Documents are generated, not typed.**
Word documents are produced by writing the OOXML package directly (`tools_doc.py`), then reopening the file and parsing every XML part to validate it. This avoids driving a word processor through simulated keystrokes, which is slow and fragile.

**3.4 Verified results, not assumed success.**
Every tool returns a plain-text account of the outcome. A launched application is reported as open only once a new window appears. A written file is read back from disk and compared. Background processes report whether they are still alive after 1.5 s. Screenshots carry a note on how much of the screen changed after an action, so a no-op click is detectable.

**3.5 Structured screen data over pixel guessing.**
The accessibility tree (AT-SPI) is available as a tool and is preferred to estimating positions from images. Screenshots use normalized 0-1000 coordinates, support a labelled grid overlay, and support zoomed crops that keep the same global coordinates.

**3.6 Self-correction guards.**
- If the model claims an action without having called any tool, or claims success directly after an error, a corrective message is injected (maximum two per task).
- Three identical consecutive tool calls trigger a "change approach" warning.
- Tool crashes are caught and returned to the model as error results rather than terminating the task.

**3.7 Resilience.**
API calls retry on rate-limit and server errors with exponential backoff, then fall back to a second model with a cooldown on the failed one. Conversation history is capped at roughly 400,000 characters (oldest tasks dropped first), old tool output is truncated, and only the two most recent screenshots are retained.

---

## 4. Approval policy

Selected with the `SIDEKICK_APPROVE` environment variable.

| Mode | Behaviour |
|---|---|
| `ask` | Asks before every action except pure reads |
| `smart` (default) | Runs read-only shell commands, app launches, GUI actions and edits that create new ordinary files in the home folder; asks for everything else |
| `auto` | Asks only for destructive, root or sensitive actions |

Regardless of mode: destructive commands (for example `rm`, `dd`, `kill`, `chmod`, forced `git push`) and all root commands (via `pkexec`) require explicit confirmation.

---

## 5. Safety controls

- Refuses to start as root
- File writes confined to the home folder; reads outside it require approval
- Pattern list for sensitive paths (`.ssh`, `.gnupg`, `.aws`, browser credential stores, the API key file)
- Automatic backup before every write or edit (last 200 retained) with an `undo_edit` tool
- Screenshots withheld when the active window title looks private (password managers, banking, private browsing)
- Web and file content is labelled as untrusted data in both tool output and the system prompt
- Memory notes require user approval before being saved

---

## 6. Threat model and known limitations

Stated plainly, because an agent with desktop control is a security-sensitive tool.

1. **Command classification is pattern-based.** The read-only and destructive checks use regular expressions and a command whitelist. Unusual commands can be misclassified.
2. **Prompt injection is mitigated, not prevented.** A web page or file can contain instructions aimed at the model. In `smart` mode, GUI actions (click, type, key press) and URL fetches run without per-action approval, so a successful injection has a path to act.
3. **Screenshots leave the machine.** Images are sent to the Gemini API. The private-window filter relies on window titles. The screenshot captured at launch is not currently passed through that filter.
4. **Platform lock-in.** X11 and Cinnamon only; Gemini only.
5. **Web search is scraped** from search-engine result pages and may break when their layout changes.
6. **Document generation is basic.** No tables or images.
7. **Test coverage is minimal.** `selftest.py` checks the environment and dependencies; there are no unit tests yet.

Do not run this on a machine holding data you cannot afford to lose.

---

## 7. Installation and usage

**Dependencies**

```
sudo apt install xdotool wmctrl scrot xclip libnotify-bin python3-pil python3-pyatspi
sudo apt install libreoffice-writer      # optional, for documents
```

**Setup**

1. Create a Gemini API key at https://aistudio.google.com/ and save it to `~/.config/sidekick/key`.
2. Create the Python environment with system packages visible (needed for GTK):
   `python3 -m venv --system-site-packages ~/sidekick/venv`
3. Verify the setup: `~/sidekick/venv/bin/python ~/sidekick/selftest.py` (add `--api` to test the Gemini connection).

## Quick start

1. Click the green **Code** button, then **Download ZIP**, and unzip it.
2. Open a terminal in the folder (right-click in the folder, then **Open in Terminal**).
3. Run: `bash install.sh`
4. Start Sidekick: `bash run.sh`

**Run and stop**

```
./run.sh      # start, or bring to front if already running
./kill.sh     # stop the running instance
```

**Configuration (environment variables)**

| Variable | Default | Purpose |
|---|---|---|
| `SIDEKICK_APPROVE` | `smart` | Approval mode |
| `SIDEKICK_MAX_STEPS` | `40` | Maximum tool steps per task |
| `SIDEKICK_MODEL` | built-in list | Preferred model name |
| `SIDEKICK_TIMEOUT` | `120` | API request timeout (seconds) |
| `SIDEKICK_THINKING` | unset | Model reasoning level |
| `SIDEKICK_SETTLE` | `0.7` | Seconds to wait for the GUI to react before a screenshot |
| `SIDEKICK_PRIVATE` | built-in pattern | Regex for window titles treated as private |
| `SIDEKICK_ALLOW_PRIVATE` | unset | Set to `1` to disable the private-window filter |

---

## 8. Repository layout

| File | Role |
|---|---|
| `sidekick.py` | GTK3 window, local command router, approval dialogs |
| `agent.py` | Agent loop, approval policy, self-correction guards |
| `brain.py` | Gemini client: retries, fallback, tool schemas, system prompt |
| `tools_sys.py` | Shell, files, windows, screenshots, mouse and keyboard, accessibility tree |
| `tools_web.py` | Search, page reading, browser launch |
| `tools_doc.py` | `.docx` builder and validator |
| `memory.py` | Approved persistent notes |
| `run.sh`, `kill.sh` | Single-instance launcher and targeted stop script |
| `selftest.py` | Environment and dependency diagnostics |

---

## 9. Lessons learned

- An agent is a loop hence decide, act, observe, repeat. Most of the engineering effort lies in the observe step.
- Tools must report what actually happened without false claims, a model cannot be more honest than the results it is given.
- Granting an AI control of a computer requires layered safeguards and pattern based safeguards alone are insufficient.

---

## 10. License

MIT

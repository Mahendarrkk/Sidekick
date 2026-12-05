#!/usr/bin/env bash
# Sidekick installer for Linux Mint (Cinnamon / X11).
# Run from inside the Sidekick folder:  bash install.sh
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"

echo "== Sidekick installer =="

if [ "${XDG_SESSION_TYPE:-x11}" = "wayland" ]; then
  echo "WARNING: you are on a Wayland session. Sidekick needs X11."
  echo "Log out and choose the Cinnamon (X11) session at the login screen."
fi

echo
echo "1/4  Installing required packages (asks for your password)..."
sudo apt update
sudo apt install -y xdotool wmctrl scrot xclip libnotify-bin \
  python3-pil python3-pyatspi python3-gi gir1.2-gtk-3.0

echo
echo "2/4  Making the scripts runnable..."
chmod +x "$DIR/run.sh" "$DIR/kill.sh"

echo
echo "3/4  Gemini API key"
KEYFILE="$HOME/.config/sidekick/key"
if [ -s "$KEYFILE" ]; then
  echo "A key is already saved at $KEYFILE - keeping it."
else
  echo "Get a free key at https://aistudio.google.com/ and paste it below."
  echo "(Typing is hidden. Press Enter to skip and add it later.)"
  read -rsp "API key: " KEY; echo
  if [ -n "$KEY" ]; then
    mkdir -p "$HOME/.config/sidekick"
    printf '%s\n' "$KEY" > "$KEYFILE"
    chmod 600 "$KEYFILE"
    echo "Saved to $KEYFILE"
  else
    echo "Skipped. Save your key later in $KEYFILE"
  fi
fi

echo
echo "4/4  Checking the setup..."
python3 "$DIR/selftest.py" || echo "Some checks failed - read the lines above for the fix."

echo
echo "Done. Start Sidekick with:  bash $DIR/run.sh"

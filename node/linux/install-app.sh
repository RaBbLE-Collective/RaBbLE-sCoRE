#!/usr/bin/env bash
# install-app.sh: put "RaBbLE" in this user's application menu. It opens a terminal that runs the local
# app (node/app_server.py) and opens its page in the browser; closing the terminal stops the app and
# its model. No root. Undo: delete the .desktop file it names.
set -euo pipefail
node="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
entry="${XDG_DATA_HOME:-$HOME/.local/share}/applications/rabble-app.desktop"

# the first terminal found; each of these takes the command after -e
terminal=""
for name in kitty foot alacritty; do
    if command -v "$name" >/dev/null; then
        terminal="$name"
        break
    fi
done
[[ -n "$terminal" ]] || { echo "install-app: no kitty, foot or alacritty found" >&2; exit 1; }

# Aether's style sheet and NeBuLA's face are built here, from the checkouts beside this one
python3 "$node/app/build_assets.py"

mkdir -p "$(dirname "$entry")"
cat > "$entry" <<DESKTOP
[Desktop Entry]
Type=Application
Name=RaBbLE
Comment=Local RaBbLE: talk and agent on this computer
Exec=$terminal -e python3 $node/app_server.py
Icon=utilities-terminal
Categories=Utility;
Terminal=false
DESKTOP
echo "installed $entry"

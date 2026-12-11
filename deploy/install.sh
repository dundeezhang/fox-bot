#!/bin/bash
# Install or update fox-bot on a Linux machine (Ubuntu 24.04, Debian 12+). Run as root from a checkout, NOT from
# /opt/fox-bot (that is the installed copy):
#   sudo bash /opt/fox-bot-src/deploy/install.sh [--privacy-file PATH] [--apparmor-bwrap]
# Safe to re-run; re-run it after every git pull. It starts nothing and creates no account, token or login:
# README.md has the steps, `foxbotctl start` starts the bot.
#   --privacy-file PATH   copy your privacy pattern to /etc/foxbot/forbidden.regex
#   --apparmor-bwrap      install deploy/apparmor/bwrap, so /usr/bin/bwrap (only) may create user namespaces. Ubuntu
#                         24.04 needs it for the picture sandbox; without it photos are saved without names.
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
APP=/opt/fox-bot; VENV=/opt/foxbot-venv; STATE=/var/lib/foxbot; CONF=/etc/foxbot
privacy=""; aa=0
while [ $# -gt 0 ]; do
  case "$1" in
    --privacy-file) privacy="${2:?--privacy-file needs a path}"; shift 2 ;;
    --apparmor-bwrap) aa=1; shift ;;
    *) echo "unknown option $1" >&2; exit 64 ;;
  esac
done
[ "$(uname)" = Linux ] || { echo "this installer is for Linux; on a Mac run the bot by hand (README.md)" >&2; exit 1; }
[ "$(id -u)" = 0 ] || { echo "run it with sudo" >&2; exit 1; }
[ "$SRC" != "$APP" ] || { echo "run it from a separate checkout (e.g. /opt/fox-bot-src): $APP is replaced by this script" >&2; exit 1; }
for t in git python3 curl; do
  command -v "$t" >/dev/null || { echo "missing: $t (README.md, step 5)" >&2; exit 1; }
done
command -v bwrap >/dev/null || echo "note: bubblewrap is missing (apt install bubblewrap); faces won't be recognised without it" >&2
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' || { echo "need Python 3.12+" >&2; exit 1; }
umask 022
[ -z "$privacy" ] || privacy="$(realpath -e "$privacy")"
cd /

# 1. the bot's own user: it holds the tokens and nothing else runs as it
id foxbot >/dev/null 2>&1 || useradd --system --user-group --create-home --home-dir /home/foxbot --shell /usr/sbin/nologin foxbot
chmod 700 /home/foxbot

# 2. state: the bot's only
install -d -o foxbot -g foxbot -m 755 "$STATE" "$STATE/run"
install -d -o foxbot -g foxbot -m 700 "$STATE/state"

# 3. secrets: root owns them, the bot's group reads them
install -d -o root -g foxbot -m 750 "$CONF"
if [ ! -f "$CONF/foxbot.env" ]; then
  install -o root -g foxbot -m 640 "$SRC/deploy/foxbot.env.example" "$CONF/foxbot.env"
  sed -i "s|^FOXBOT_SESSION_SECRET=.*|FOXBOT_SESSION_SECRET=$(python3 -c 'import secrets; print(secrets.token_hex(32))')|" "$CONF/foxbot.env"
  echo "created $CONF/foxbot.env (with a fresh session secret): fill in the tokens"
fi
chown root:foxbot "$CONF/foxbot.env"; chmod 640 "$CONF/foxbot.env"
if [ -n "$privacy" ]; then
  [ -s "$privacy" ] || { echo "privacy file $privacy is missing or empty" >&2; exit 1; }
  install -o root -g foxbot -m 640 "$privacy" "$CONF/forbidden.regex"
elif [ ! -s "$CONF/forbidden.regex" ]; then
  echo "WARNING: no privacy pattern yet; the bot won't start without one. Re-run with --privacy-file PATH (README.md, step 4)" >&2
fi

# 4. code: a root-owned snapshot of the committed HEAD, so the bot's user can't change it
g() { git -c safe.directory="$SRC" -C "$SRC" "$@"; }
[ -z "$(g status --porcelain --untracked-files=no)" ] || echo "note: uncommitted changes in $SRC are not installed"
rm -rf "$APP.new"; mkdir -p "$APP.new"
g archive HEAD | tar -x -C "$APP.new"
g rev-parse --short HEAD > "$APP.new/INSTALLED_COMMIT"
chown -R root:root "$APP.new"; chmod -R go-w "$APP.new"; chmod -R a+rX "$APP.new"
want="$(sha256sum "$APP.new/requirements.txt" | cut -c1-64) $(python3 -c 'import sys; print(sys.version.split()[0])')"
if [ ! -x "$VENV/bin/python" ] || [ "$(cat "$VENV/.foxbot-reqs" 2>/dev/null)" != "$want" ]; then
  # beside the old one, then swapped: a failed download changes nothing
  rm -rf "$VENV.new"; python3 -m venv "$VENV.new"
  "$VENV.new/bin/python" -m pip install --quiet --disable-pip-version-check --require-hashes -r "$APP.new/requirements.txt"
  echo "$want" > "$VENV.new/.foxbot-reqs"
  rm -rf "$VENV.old"; [ ! -d "$VENV" ] || mv "$VENV" "$VENV.old"
  mv "$VENV.new" "$VENV"; rm -rf "$VENV.old"
  echo "new libraries: restart the bot right away"
fi
rm -rf "$APP.old"; [ ! -d "$APP" ] || mv "$APP" "$APP.old"
mv "$APP.new" "$APP"; rm -rf "$APP.old"

# 5. the models that find and recognise faces (foxbot/faces.py) and measure them (/mog); free, pinned, they run here.
#    Without them photos are saved without names, so a failed download stops nothing.
MODELS=/opt/foxbot-models; ZOO=https://media.githubusercontent.com/media/opencv/opencv_zoo/48b10fa505aeb51fbd127fc60a5c660040e823b7/models
install -d -o root -g root -m 755 "$MODELS"
while read -r sum path; do
  f="$MODELS/${path##*/}"
  [ "$(sha256sum "$f" 2>/dev/null | cut -c1-64)" != "$sum" ] || continue
  if curl -fsSL --max-time 300 -o "$f.new" "$ZOO/$path" && [ "$(sha256sum "$f.new" | cut -c1-64)" = "$sum" ]; then
    chmod 644 "$f.new"; mv "$f.new" "$f"; echo "installed $f"
  else
    rm -f "$f.new"; echo "WARNING: couldn't get ${path##*/} (or it isn't the pinned file); no names by face until the next install" >&2
  fi
done <<'MODELS_EOF'
ebafce4e3c118d6554634be5c27ab333b4c047a9a8c3faf1d7cf93101c22f0f0 face_detection_yunet/face_detection_yunet_2026may.onnx
0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79 face_recognition_sface/face_recognition_sface_2021dec.onnx
MODELS_EOF
f="$MODELS/face_landmarker.task"; sum=64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff      # Google's face mesh, for /mog
if [ "$(sha256sum "$f" 2>/dev/null | cut -c1-64)" != "$sum" ]; then
  if curl -fsSL --max-time 300 -o "$f.new" https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task &&
     [ "$(sha256sum "$f.new" | cut -c1-64)" = "$sum" ]; then
    chmod 644 "$f.new"; mv "$f.new" "$f"; echo "installed $f"
  else
    rm -f "$f.new"; echo "WARNING: couldn't get face_landmarker.task (or it isn't the pinned file); no /mog until the next install" >&2
  fi
fi

# 6. systemd unit and foxbotctl
install -o root -g root -m 644 "$APP/deploy/foxbot.slice" "$APP/deploy/foxbot.service" /etc/systemd/system/
install -o root -g root -m 755 "$APP/deploy/foxbotctl" /usr/local/bin/foxbotctl
[ ! -d /run/systemd/system ] || systemctl daemon-reload

# 7. the picture sandbox (foxbot/bwrap.py)
if [ "$aa" = 1 ]; then
  if [ -d /etc/apparmor.d ] && command -v apparmor_parser >/dev/null; then
    install -o root -g root -m 644 "$APP/deploy/apparmor/bwrap" /etc/apparmor.d/bwrap
    apparmor_parser -r /etc/apparmor.d/bwrap
    echo "installed /etc/apparmor.d/bwrap: /usr/bin/bwrap may create user namespaces; nothing else changed"
  else
    echo "no AppArmor here: --apparmor-bwrap has nothing to do"
  fi
fi
echo "Installed $(cat "$APP/INSTALLED_COMMIT") into $APP. Next: sudo foxbotctl doctor, then sudo foxbotctl start. Nothing was started."
if systemctl is-active --quiet foxbot 2>/dev/null; then echo "The bot is running the old code: sudo foxbotctl restart"; fi

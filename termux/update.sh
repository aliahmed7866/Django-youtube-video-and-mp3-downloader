#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR"
# Refuse to discard local edits or deploy an unrelated branch.
[ -z "$(git -c core.fileMode=false status --porcelain --untracked-files=no)" ] || { echo 'Local changes found; update stopped.' >&2; exit 1; }
[ "$(git branch --show-current)" = master ] || { echo 'Switch to master before updating.' >&2; exit 1; }
git -c core.fileMode=false pull --ff-only origin master
# The watcher can have already installed this revision. A live process may
# also be one revision behind the files on disk after a deferred update.
if [ -x .venv/bin/python ] && [ -f termux/recover.py ] &&
   [ -x "${PREFIX:?}/var/service/mediahub/run" ] &&
   [ ! -e "$PREFIX/var/service/mediahub/down" ] &&
   .venv/bin/python -S termux/recover.py --current; then
  echo 'Media Hub is up to date and healthy. No restart needed.'
  exit 0
fi
exec bash termux/install-service.sh

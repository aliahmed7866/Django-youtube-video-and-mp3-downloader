#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
: "${PREFIX:?Run this installer inside Termux}"
export MEDIAHUB_PORT="${MEDIAHUB_PORT:-8083}"
CONFIG_DIR="${MEDIAHUB_CONFIG_DIR:-$HOME/.config/mediahub}"
STATE_DIR="${MEDIAHUB_STATE_DIR:-$HOME/.local/state/mediahub}"
SERVICE_DIR="$PREFIX/var/service/mediahub"
cd "$APP_DIR"

# Walk only explicitly deferred releases on the first-parent chain. A
# skipped normal backend, registration or dependency change needs installation.
can_apply_in_place() {
  local previous="$1" baseline=HEAD revision
  if [ "$(git log -1 --format='%(trailers:key=MediaHub-Activation,valueonly)' HEAD)" = next-start ]; then
    for _ in {1..12}; do
      revision="$(git rev-parse --verify "$baseline^1")" || return 1
      git merge-base --is-ancestor "$previous" "$revision" || return 1
      git diff --quiet "$revision" "$baseline" -- requirements.txt termux/register.py termux/service-control.sh || return 1
      baseline="$revision"
      [ "$baseline" != "$previous" ] || break
      [ "$(git log -1 --format='%(trailers:key=MediaHub-Activation,valueonly)' "$baseline")" = next-start ] || break
    done
  elif [ -z "$(git diff --name-only "$previous" HEAD -- mediahub/static/service-worker.js)" ]; then
    return 1
  fi
  git diff --quiet "$previous" "$baseline" -- . ':!mediahub/static/service-worker.js' \
    ':!termux/recover.py' ':!termux/share.py' ':!termux/install-service.sh' ':!README.md' ':!tests/'
}

# An older watcher can try to install a manual update a second time when
# the success stamp is absent. Require a healthy, matching running revision.
if [ "${MEDIAHUB_FROM_DEPLOY:-0}" = 1 ] && [ -x "$SERVICE_DIR/run" ] &&
   [ ! -e "$SERVICE_DIR/down" ] && [ -x .venv/bin/python ] &&
   [ -f mediahub/runtime.py ] && .venv/bin/python -S termux/recover.py --current; then
  echo 'The current Media Hub revision is already running.'
  exit 0
fi

if [ "${MEDIAHUB_FROM_DEPLOY:-0}" = 1 ] && [ -s "$STATE_DIR/last-successful-sha" ] &&
   [ -x "$SERVICE_DIR/run" ] && [ ! -e "$SERVICE_DIR/down" ] && [ -f "$CONFIG_DIR/env" ]; then
  previous="$(<"$STATE_DIR/last-successful-sha")"
  if [[ "$previous" =~ ^[0-9a-f]{40}$ ]] &&
     git merge-base --is-ancestor "$previous" HEAD &&
     can_apply_in_place "$previous"; then
    # Fail safely on a port mismatch or slow response. The watcher will retry.
    exec .venv/bin/python termux/recover.py
  fi
fi

# Even "pkg install" of an installed package can refresh every enabled
# repository. A code update shouldn't depend on the state of a mirror.
missing=()
require_tools() {
  local package="$1" tool
  shift
  for tool in "$@"; do
    if ! command -v "$tool" >/dev/null 2>&1; then
      missing+=("$package")
      break
    fi
  done
}

install_missing() {
  if [ "${#missing[@]}" -eq 0 ]; then return 0; fi
  printf 'Required Termux packages missing: %s\n' "${missing[*]}" >&2
  if [ "${MEDIAHUB_FROM_DEPLOY:-0}" = 1 ]; then
    echo 'Run bash termux/install-service.sh in the Media Hub checkout to install them.' >&2
    exit 1
  fi
  if ! pkg install -y "${missing[@]}"; then
    echo 'Package installation failed before restart. For mirror errors, run termux-change-repo, select another mirror for Main and any enabled X11 repository, then run pkg update and retry.' >&2
    exit 1
  fi
  missing=()
}

require_tools util-linux flock
require_tools python python
require_tools ffmpeg ffmpeg ffprobe
require_tools nodejs node
require_tools termux-services sv runsv svlogd
install_missing
if ! ffmpeg -version >/dev/null 2>&1; then
  echo 'FFmpeg cannot run. Run pkg upgrade, then retry installation.' >&2
  exit 1
fi
[ -x .venv/bin/python ] || python -m venv .venv
# Check the actual requirements (including extras) locally first. Only
# dependency changes or a new environment might need packages built on-device.
if ! .venv/bin/python -m pip install --no-index --disable-pip-version-check -r requirements.txt >/dev/null 2>&1; then
  if [ "${MEDIAHUB_FROM_DEPLOY:-0}" != 1 ]; then
    require_tools clang clang
    require_tools make make
    install_missing
  fi
  .venv/bin/python -m pip install -r requirements.txt
fi
mkdir -p "$CONFIG_DIR" "$STATE_DIR" "$SERVICE_DIR/log"
chmod 700 "$CONFIG_DIR" "$STATE_DIR"
if [ ! -f "$CONFIG_DIR/env" ]; then
  printf 'export MEDIAHUB_PORT=%q\nexport MEDIAHUB_DATA_DIR=%q\n' "$MEDIAHUB_PORT" "${MEDIAHUB_DATA_DIR:-$HOME/.local/share/mediahub}" > "$CONFIG_DIR/env"
  chmod 600 "$CONFIG_DIR/env"
fi
# Reinstall uses the persisted settings, keeping the registry and service aligned.
. "$CONFIG_DIR/env"
export MEDIAHUB_PORT
.venv/bin/python termux/register.py
{
  printf '#!%s/bin/bash\nexec 2>&1\n' "$PREFIX"
  printf '[ ! -e %q ] || { sv down %q; exit 0; }\n' "$SERVICE_DIR/down" "$SERVICE_DIR"
  printf 'cd %q\n. %q\nexec %q run.py\n' "$APP_DIR" "$CONFIG_DIR/env" "$APP_DIR/.venv/bin/python"
} > "$SERVICE_DIR/run.new"
{
  printf '#!%s/bin/sh\n' "$PREFIX"
  printf 'exec svlogd -tt "%s"\n' "$STATE_DIR"
} > "$SERVICE_DIR/log/run"
chmod +x "$SERVICE_DIR/run.new" "$SERVICE_DIR/log/run"
mv "$SERVICE_DIR/run.new" "$SERVICE_DIR/run"
export SVDIR="$PREFIX/var/service"
. "$APP_DIR/termux/service-control.sh"
# Serialize the final state change with Admin Hub. Dependencies can install while stopped.
exec 8>"$SERVICE_DIR/.control.lock"
flock -w 20 8 || { echo 'Service control is busy. Retry the update.' >&2; exit 1; }
# Migrate a Stop issued by an older hub (runsv's wanted-state byte is "d").
if supervisor_ready "$SERVICE_DIR" && [ -r "$SERVICE_DIR/supervise/status" ] && [ "$(dd if="$SERVICE_DIR/supervise/status" bs=1 skip=17 count=1 2>/dev/null)" = d ]; then
  touch "$SERVICE_DIR/down"
fi
ensure_supervisor "$SERVICE_DIR"
if [ -e "$SERVICE_DIR/down" ]; then
  sv -w 10 down "$SERVICE_DIR"
  echo 'Updated service files. The app is set to Off.'
  exit 0
fi
sv -w 15 restart "$SVDIR/mediahub"
flock -u 8
for attempt in {1..15}; do
  if .venv/bin/python -c 'import json, sys, urllib.request as u; sys.exit(json.load(u.urlopen(sys.argv[1], timeout=3)).get("service") != "mediahub")' "http://127.0.0.1:$MEDIAHUB_PORT/health" 2>/dev/null; then
    printf 'Media Hub ready: http://127.0.0.1:%s\n' "$MEDIAHUB_PORT"
    if [ "${MEDIAHUB_FROM_DEPLOY:-0}" != 1 ]; then
      DEPLOY_DIR="$PREFIX/var/service/mediahub-deploy"
      mkdir -p "$DEPLOY_DIR/log" "$STATE_DIR/deploy"
      {
        printf '#!%s/bin/bash\nexec 2>&1\n' "$PREFIX"
        printf 'cd %q\n. %q\nexec %q termux/deploy.py\n' "$APP_DIR" "$CONFIG_DIR/env" "$APP_DIR/.venv/bin/python"
      } > "$DEPLOY_DIR/run"
      printf '#!%s/bin/sh\nexec svlogd -tt "%s/deploy"\n' "$PREFIX" "$STATE_DIR" > "$DEPLOY_DIR/log/run"
      chmod +x "$DEPLOY_DIR/run" "$DEPLOY_DIR/log/run"
      ensure_supervisor "$DEPLOY_DIR"
      if [ ! -e "$DEPLOY_DIR/down" ]; then sv -w 15 up "$DEPLOY_DIR"; fi
    fi
    exit 0
  fi
  sleep 1
done
printf 'Health check failed. Inspect %s/current\n' "$STATE_DIR" >&2
exit 1

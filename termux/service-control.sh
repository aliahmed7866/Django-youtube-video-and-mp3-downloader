# Shared recovery contract: callers hold the app's .control.lock.
# A stale FIFO does not prove that runsv is alive.
supervisor_ready() {
  local observed
  observed="$(sv status "$1" 2>/dev/null)" || return 1
  case "$observed" in run:*|down:*) return 0 ;; *) return 1 ;; esac
}

ensure_supervisor() {
  local directory="$1" created=0
  supervisor_ready "$directory" && return 0
  command -v runsv >/dev/null || { echo 'runsv is missing; install termux-services.' >&2; return 1; }
  # Start only this supervisor, holding the app down until its caller decides.
  if [ ! -e "$directory/down" ]; then touch "$directory/down"; created=1; fi
  nohup runsv "$directory" </dev/null >>"$directory/supervisor-recovery.log" 2>&1 8>&- 9>&- &
  for attempt in {1..60}; do
    if supervisor_ready "$directory"; then
      [ "$created" != 1 ] || rm -f "$directory/down"
      return 0
    fi
    sleep 0.1
  done
  echo "Supervisor recovery failed for $directory; app held off. See supervisor-recovery.log." >&2
  return 1
}

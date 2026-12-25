"""Coordinate the isolated Media Hub browser processes on Termux."""
from contextlib import contextmanager
import os
from pathlib import Path
import time

from .runtime import on_phone


@contextmanager
def browser_slot(wait=20):
    """One Media Hub Chromium session, including discovery and fallback paths."""
    if not on_phone():
        yield
        return
    import fcntl

    # A lock shared by child processes from this installation. Closing the
    # descriptor, including on an abrupt exit, releases it without a lock daemon.
    state = Path(os.environ.get('MEDIAHUB_STATE_DIR', '~/.local/state/mediahub')).expanduser()
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / 'chromium.lock').open('a') as fd:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ValueError('Media Hub is using Chromium. Wait for the current browser task to finish and retry.') from None
                time.sleep(.2)
        yield

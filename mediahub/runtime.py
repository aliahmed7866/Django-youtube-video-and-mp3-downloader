"""Small, local runtime facts. No shell commands or background monitors."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time


def on_phone():
    return (sys.platform == 'android' or bool(os.environ.get('TERMUX_VERSION'))
            or os.environ.get('PREFIX', '').endswith('/com.termux/files/usr'))


def revision(root):
    """Read the normal Termux checkout without forking Git during cold start."""
    repo = root / '.git'
    try:
        value = (repo / 'HEAD').read_text().strip()
        if value == 'ref: refs/heads/master':
            try:
                value = (repo / 'refs/heads/master').read_text().strip()
            except FileNotFoundError:
                with (repo / 'packed-refs').open() as refs:
                    value = next((line.split()[0] for line in refs
                                  if line.strip().endswith(' refs/heads/master')), '')
        if re.fullmatch('[0-9a-f]{40}', value):
            return value
    except (OSError, ValueError, IndexError):
        pass
    return ''


def visible_processes(proc=Path('/proc')):
    """A lower bound for this UID, never a claim about Android's system limit."""
    count = 0
    try:
        uid = os.getuid()
        for entry in proc.iterdir():
            if entry.name.isdecimal():
                try:
                    count += entry.stat().st_uid == uid
                except OSError:
                    pass
    except (OSError, AttributeError):
        return None
    return count or None


def history(root):
    try:
        with (root / 'service-history.json').open() as stream:
            items = json.loads(stream.read(8192))
        if isinstance(items, list):
            return [item for item in items[-6:] if isinstance(item, dict)
                    and isinstance(item.get('state'), str) and isinstance(item.get('start'), str)]
    except (OSError, ValueError, RecursionError):
        pass
    return []


class ServiceHistory:
    """Write transitions only under the exclusive service lock, never job details."""

    def __init__(self, root):
        self.root = root
        self.items = history(root)[-5:]
        if self.items and self.items[-1]['state'] in ('starting', 'ready'):
            self.items[-1]['state'] = 'interrupted'

    def record(self, state, **fields):
        if state == 'starting':
            self.items.append({'start': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                               'visible': visible_processes()})
        self.items[-1].update(state=state, **fields)
        path = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.root, mode='w', delete=False) as out:
                path = Path(out.name)
                json.dump(self.items, out)
            os.replace(path, self.root / 'service-history.json')
        except (OSError, ValueError):
            # Diagnostics must never prevent the server from starting or stopping.
            if path:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    @contextmanager
    def track(self):
        start = time.monotonic()
        self.record('starting')
        try:
            yield
        except SystemExit as exc:
            self.record('stopped' if exc.code in (None, 0) else 'error', seconds=int(time.monotonic()-start))
            raise
        except BaseException as exc:
            self.record('error', reason=type(exc).__name__, seconds=int(time.monotonic()-start))
            raise
        else:
            self.record('stopped', seconds=int(time.monotonic()-start))

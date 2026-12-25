"""Check Media Hub locally. Start only a missing, enabled Media Hub service."""
import argparse
import fcntl
from http.client import HTTPConnection, HTTPException
import json
import os
import re
from pathlib import Path
import shlex
import subprocess
import time

if __package__:
    from .share import configured_port, configured_value
else:
    from share import configured_port, configured_value

ROOT = Path(__file__).resolve().parents[1]


def probe(port, details=None):
    """Refuse redirects, proxy environment settings and unrelated listeners."""
    conn = HTTPConnection('127.0.0.1', port, timeout=3)
    try:
        try:
            conn.connect()
        except ConnectionRefusedError:
            return 'missing', f'No listener on port {port}.'
        conn.request('GET', '/health')
        response = conn.getresponse()
        data = json.loads(response.read(8192))
        if not isinstance(data, dict) or data.get('service') != 'mediahub':
            return 'blocked', f'Port {port} did not identify itself as Media Hub.'
        if details is not None and isinstance(data.get('revision'), str) and re.fullmatch('[0-9a-f]{40}', data['revision']):
            details['revision'] = data['revision']
        if response.status != 200 or data.get('ok') is not True:
            return 'blocked', f'Media Hub is reachable on port {port} but reports a problem.'
        return 'ready', f'Media Hub ready: http://127.0.0.1:{port}/'
    except TimeoutError:
        return 'slow', f'Timed out waiting for port {port}. No service changes made.'
    except (OSError, HTTPException, ValueError, RecursionError) as exc:
        return 'blocked', f'Could not verify port {port} ({type(exc).__name__}).'
    finally:
        conn.close()


def owns_launcher(directory, config):
    # Compare the generated working directory, config and executable as data.
    try:
        commands = [shlex.split(line) for line in (directory / 'run').read_text().splitlines()
                    if line.strip() and not line.startswith('#')]
    except (OSError, ValueError):
        return False
    return len(commands) == 5 and commands[:2] == [
        ['exec', '2>&1'],
        ['[', '!', '-e', str(directory / 'down'), ']', '||', '{', 'sv', 'down',
         str(directory) + ';', 'exit', '0;', '}']
    ] and commands[-3:] == [
        ['cd', str(ROOT)], ['.', str(config)], ['exec', str(ROOT / '.venv/bin/python'), 'run.py']
    ]


def wait_for_ready(port):
    """Wait through a cold start without issuing more service commands."""
    print(f'Waiting for Media Hub on port {port} (up to 25 seconds)…', flush=True)
    deadline = time.monotonic() + 25
    for _ in range(50):
        if time.monotonic() >= deadline:
            break
        time.sleep(.5)
        state, message = probe(port)
        if state not in ('missing', 'slow'):
            return state == 'ready', message
    return False, f'No response on port {port}. Check the Media Hub service log. No restart performed.'


def recover(port, directory, config):
    if directory.is_symlink() or not owns_launcher(directory, config):
        return False, 'No matching Media Hub launcher. Check the app in Admin Hub.'
    with (directory / '.control.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False, 'Media Hub is being updated or controlled. Try again shortly.'
        if (directory / 'down').exists():
            return False, 'Media Hub is set to Off. Choose Start in Admin Hub to turn it on.'
        state, message = probe(port)
        if state != 'missing':
            return state == 'ready', message
        # Do not run service-daemon, restart a live process, or disturb any
        # other supervisor. The parent holds .control.lock during setup.
        status = subprocess.run(['sv', 'status', str(directory)], capture_output=True,
                                text=True, timeout=4)
        if status.returncode == 0 and status.stdout.startswith('down:'):
            state_file = directory / 'supervise/status'
            if state_file.is_file() and state_file.read_bytes()[17:18] == b'd':
                return False, 'Media Hub was stopped. Choose Start in Admin Hub to turn it on.'
        if not status.stdout.startswith('run:') or status.returncode:
            subprocess.run(['bash', '-c', 'source "$1" && ensure_supervisor "$2"',
                            'recover', str(ROOT / 'termux/service-control.sh'), str(directory)],
                           timeout=10, check=True)
            state, message = probe(port)
            if state != 'missing':
                return state == 'ready', message
            subprocess.run(['sv', '-w', '8', 'up', str(directory)], timeout=12, check=True)
    # A runit PID alone does not establish readiness. Allow cold starts time.
    return wait_for_ready(port)


def running_current(config, root=ROOT):
    """Only a positive match can skip installation. Never start a service here."""
    from mediahub.runtime import revision

    build = revision(root)
    if not build:
        return False
    try:
        port = configured_port(config)
        observed = {}
        state, _ = probe(port, observed)
        return state == 'ready' and observed.get('revision') == build
    except (OSError, ValueError):
        return False


def diagnosis(config, port):
    """Read a small, shareable report even when the web process is unavailable."""
    from mediahub.runtime import history, revision, visible_processes

    details = {}
    state, message = probe(port, details)
    print(message)
    saved = configured_value(config, 'MEDIAHUB_DATA_DIR', '~/.local/share/mediahub')
    prefix = os.environ.get('PREFIX')
    if prefix:
        directory = Path(prefix) / 'var/service/mediahub'
        print('Off marker:', 'present' if (directory / 'down').exists() else 'absent')
    print('Checkout:', revision(ROOT)[:12] or 'unknown', '  Running:', details.get('revision', '')[:12] or 'unknown')
    print('Visible processes for this user:', visible_processes() or 'unknown')
    latest = history(Path(saved).expanduser())
    if not latest:
        print('No startup history yet.')
    for item in latest:
        # Only known fields and enumerated values, never arbitrary log lines.
        stamp = item['start']
        label = item['state']
        if label not in {'starting', 'ready', 'interrupted', 'error', 'stopped'} or not re.fullmatch(
                r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00', stamp):
            continue
        if item is latest[-1] and state == 'missing' and label in ('starting', 'ready'):
            label = 'no recorded stop'
        count = item.get('visible')
        duration = item.get('seconds')
        print(stamp[:19] + 'Z', label,
              ('processes=' + str(count)) if type(count) is int else '',
              (str(duration) + 's') if type(duration) is int else '')
    return state == 'ready'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    read_only = parser.add_mutually_exclusive_group()
    read_only.add_argument('--check', action='store_true', help='Only check HTTP readiness')
    read_only.add_argument('--wait', action='store_true', help='Check HTTP for up to 25 seconds without starting anything')
    read_only.add_argument('--diagnose', action='store_true', help='Show local health and recent starts without changing anything')
    read_only.add_argument('--current', action='store_true', help='Check whether the live service runs this checkout')
    args = parser.parse_args()
    config = Path(os.environ.get('MEDIAHUB_CONFIG_DIR', '~/.config/mediahub')).expanduser() / 'env'
    try:
        port = configured_port(config)
        if args.diagnose:
            return 0 if diagnosis(config, port) else 1
        if args.current:
            return 0 if running_current(config) else 1
        state, message = probe(port)
        ok = state == 'ready'
        if not args.check and (state == 'slow' or (state == 'missing' and args.wait)):
            ok, message = wait_for_ready(port)
        elif state == 'missing' and not args.check:
            directory = Path(os.environ['PREFIX']) / 'var/service/mediahub'
            ok, message = recover(port, directory, config)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        ok, message = False, f'Check Termux, the saved configuration and service setup ({type(exc).__name__}).'
    print(message)
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())

"""No device access, real loopback servers with isolated libraries and launchers."""
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest

from mediahub.editor import Editor
from mediahub.store import Store
from mediahub.worker import Worker
from termux import deploy, recover
from test_installer_supervisor import installer

ROOT = Path(__file__).resolve().parents[1]


def launch(root, port):
    return subprocess.Popen([sys.executable, 'run.py'], cwd=ROOT,
                            env={**os.environ, 'MEDIAHUB_PORT': str(port), 'MEDIAHUB_DATA_DIR': str(root)},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def test_busy_port_preserves_library_and_existing_listener(tmp_path):
    store = Store(tmp_path)
    pending = store.add('https://example.org/sample', 'video', '720')
    active = store.claim()
    assert pending['id'] == active['id']
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        port = listener.getsockname()[1]
        child = launch(tmp_path, port)
        output, _ = child.communicate(timeout=12)
        assert child.returncode and 'Address already in use' in output
        assert store.get(active['id']) == active
        with socket.create_connection(('127.0.0.1', port), timeout=2):
            pass


def test_cold_start_survives_early_health_check_and_second_launch(tmp_path):
    store = Store(tmp_path)
    store.pause(True)
    entry = store.add('https://example.org/sample', 'video', '720')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    child = launch(tmp_path, port)
    try:
        assert recover.wait_for_ready(port)[0]
        duplicate = launch(tmp_path, port)
        output, _ = duplicate.communicate(timeout=12)
        assert duplicate.returncode and 'already owns this library' in output
        assert recover.probe(port)[0] == 'ready'
        assert store.summary()['paused']
    finally:
        child.terminate()
        output, _ = child.communicate(timeout=12)
    assert child.returncode == 0 and 'serving on port' in output
    assert store.get(entry['id']) == entry


def test_browser_control_library_is_not_loaded_by_web_start(tmp_path):
    script = """
import sys
from mediahub.app import create_app
app = create_app(sys.argv[1])
client = app.test_client()
assert client.get('/').status_code == 200
assert client.get('/health').json['service'] == 'mediahub'
assert 'mediahub.browser_probe' not in sys.modules
"""
    subprocess.run([sys.executable, '-c', script, str(tmp_path)], check=True, timeout=15, cwd=ROOT)


@pytest.mark.parametrize('backlog', [True, False])
def test_backlog_can_be_stopped_before_claim_without_delaying_an_empty_queue(tmp_path, backlog):
    store = Store(tmp_path)
    editor = Editor(tmp_path)
    worker = Worker(store)
    if backlog:
        item = store.add('https://example.org/one', 'video', '720')
        with editor.connect() as db:
            db.execute('INSERT INTO exports(id, recipe, status, created) VALUES(?,?,?,?)',
                       ('export', '{"profile":"lossless"}', 'queued', time.time()))
    worker.start(backlog_delay=20)
    editor.start(backlog_delay=30)
    try:
        assert (worker.backlog_delay, editor.backlog_delay) == ((20, 30) if backlog else (0, 0))
        assert worker.thread.is_alive() and editor.thread.is_alive()
    finally:
        for queue in (worker, editor):
            queue.stop.set()
            queue.thread.join(timeout=3)
            assert not queue.thread.is_alive()
    if backlog:
        assert store.get(item['id']) == item
        assert editor.job('export')['status'] == 'queued'


def test_worker_resumes_after_brief_startup_grace(tmp_path, monkeypatch):
    store = Store(tmp_path)
    item = store.add('https://example.org/sample', 'video', '720')
    worker = Worker(store)
    claimed = threading.Event()
    monkeypatch.setattr(worker, 'process', lambda job: claimed.set())
    worker.start(backlog_delay=.2)
    try:
        assert claimed.wait(4)
        assert store.get(item['id'])['status'] == 'downloading'
    finally:
        worker.stop.set()
        worker.thread.join(3)


def test_plain_check_does_not_control_services_during_slow_start(tmp_path, monkeypatch):
    (tmp_path / 'env').write_text('export MEDIAHUB_PORT=8084\n')
    monkeypatch.setenv('MEDIAHUB_CONFIG_DIR', str(tmp_path))
    monkeypatch.setattr(sys, 'argv', ['recover.py', '--wait'])
    states = iter([('missing', ''), ('slow', ''), ('missing', ''), ('ready', 'ready')])
    monkeypatch.setattr(recover, 'probe', lambda port: next(states))
    monkeypatch.setattr(recover.time, 'sleep', lambda _: None)
    monkeypatch.setattr(recover, 'recover', lambda *a: pytest.fail('read-only command attempted startup'))
    assert recover.main() == 0


def test_watcher_keeps_git_out_of_startup_and_then_polls_normally(tmp_path, monkeypatch):
    calls = []
    def sleep(delay):
        calls.append(delay)
        if delay == 300:
            raise SystemExit()

    monkeypatch.setattr(deploy, 'STATE', tmp_path)
    monkeypatch.setattr(deploy.time, 'sleep', sleep)
    monkeypatch.setattr(deploy, 'deploy', lambda: calls.append('deploy') or 'healthy')
    with pytest.raises(SystemExit):
        deploy.watch()
    assert calls == [60, 'deploy', 300]


@pytest.mark.parametrize('extra_change', [None, 'previous_backend', 'requirements.txt', 'deferred_pair'])
def test_only_opted_in_compatible_release_can_wait_for_next_start(installer, extra_change):
    root, prefix, home, run = installer
    assert run().returncode == 0
    (prefix / 'bin/git').symlink_to(shutil.which('git'))

    def git(*args):
        return subprocess.check_output(['git', '-c', 'user.name=Test', '-c', 'user.email=a@example.org',
                                        *args], cwd=root, text=True).strip()

    git('init', '-q')
    git('add', 'termux')
    git('commit', '-qm', 'installed')
    (home / '.local/state/mediahub/last-successful-sha').write_text(git('rev-parse', 'HEAD') + '\n')
    for name in ('runtime-calls', 'python-calls'):
        (home / name).unlink()
    if extra_change == 'previous_backend':
        (root / 'app.py').write_text('previous')
        git('add', 'app.py')
        git('commit', '-qm', 'requires restart')
    if extra_change == 'deferred_pair':
        (root / 'app.py').write_text('previous compatible')
        git('add', 'app.py')
        git('commit', '-qm', 'previous release', '-m', 'MediaHub-Activation: next-start')
    if extra_change == 'requirements.txt':
        (root / 'requirements.txt').write_text('new-dependency')
        git('add', 'requirements.txt')
    (root / 'run.py').write_text('boot')
    git('add', 'run.py')
    git('commit', '-qm', 'stagger service startup', '-m', 'MediaHub-Activation: next-start')
    result = run(MEDIAHUB_FROM_DEPLOY='1')
    assert result.returncode == 0, result.stderr
    if extra_change in (None, 'deferred_pair'):
        assert not (home / 'runtime-calls').exists()
        assert (home / 'python-calls').read_text().strip() == 'termux/recover.py'
    else:
        assert 'restart ' in (home / 'runtime-calls').read_text()

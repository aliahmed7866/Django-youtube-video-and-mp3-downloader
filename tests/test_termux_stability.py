"""Termination, live updates and Android process budgets in disposable folders."""
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from io import BytesIO

import pytest

from mediahub import browser_probe, runtime
from mediahub.phone import browser_slot
from mediahub.store import Store
from termux import deploy, recover
from test_hub_recovery import endpoint

ROOT = Path(__file__).resolve().parents[1]


def phone(monkeypatch, home):
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('TERMUX_VERSION', 'test')
    monkeypatch.setenv('MEDIAHUB_STATE_DIR', str(home / 'state'))


def test_phone_default_and_explicit_parallelism(tmp_path, monkeypatch):
    phone(monkeypatch, tmp_path)
    store = Store(tmp_path)
    assert store.summary()['parallel_downloads'] == 1
    a, b, c = [store.add(f'https://example.org/{i}', 'video', '720', mode)
               for i, mode in enumerate(['browser','browser','auto'])]
    assert store.claim()['id'] == a['id']
    assert store.claim(running=1) is None
    store.set_parallel(3)
    assert Store(tmp_path).summary()['parallel_downloads'] == 3
    assert store.claim(running=1)['id'] == c['id']
    assert store.claim(running=2) is None
    assert store.get(b['id'])['status'] == 'queued'
    store.update(a['id'], status='failed')
    assert store.claim(running=1)['id'] == b['id']


def test_browser_gate_survives_killed_owner_and_is_limited_to_one_installation(tmp_path, monkeypatch):
    phone(monkeypatch, tmp_path)
    script = """from mediahub.phone import browser_slot
import time
with browser_slot():
    print('acquired', flush=True)
    time.sleep(15)
"""
    child = subprocess.Popen([sys.executable, '-c', script], stdout=subprocess.PIPE, text=True, cwd=ROOT)
    try:
        assert child.stdout.readline().strip() == 'acquired'
        with pytest.raises(ValueError, match='using Chromium'), browser_slot(wait=0):
            pytest.fail('second browser must be held back')
        with monkeypatch.context() as other:
            phone(other, tmp_path / 'independent')
            with browser_slot(wait=0):
                pass
    finally:
        child.kill()
        child.wait(timeout=5)
    with browser_slot(wait=0):
        pass


def test_session_holds_lock_until_driver_cleanup(tmp_path, monkeypatch):
    from contextlib import contextmanager
    phone(monkeypatch, tmp_path)
    steps = []

    @contextmanager
    def fake(*args):
        try:
            yield 'driver'
        finally:
            with pytest.raises(ValueError, match='using Chromium'), browser_slot(wait=0):
                pytest.fail('cleanup must be protected too')
            steps.append('closed')

    monkeypatch.setattr(browser_probe, '_session', fake)
    with browser_probe.browser_session(None, None, None, tmp_path) as session:
        assert session == 'driver'
    assert steps == ['closed']
    with browser_slot(wait=0):
        pass


def test_active_build_must_match_live_health(tmp_path, endpoint):
    port, payload = endpoint
    env = tmp_path / 'env'
    env.write_text(f'export MEDIAHUB_PORT={port}\n')
    repo = tmp_path / '.git'
    repo.mkdir()
    (repo / 'HEAD').write_text('ref: refs/heads/master\n')
    (repo / 'packed-refs').write_text('b'*40 + ' refs/heads/master\n')
    assert not recover.running_current(env, tmp_path)
    payload.update(revision='a'*40)
    assert not recover.running_current(env, tmp_path)
    payload.update(revision='b'*40)
    assert recover.running_current(env, tmp_path)
    payload.update(service='another')
    assert not recover.running_current(env, tmp_path)
    payload.update(service='mediahub', ok=False)
    assert not recover.running_current(env, tmp_path)
    (repo / 'HEAD').write_text('ref: refs/heads/something-else\n')
    assert runtime.revision(tmp_path) == ''


def test_watcher_noop_does_not_fork_or_send_secrets(tmp_path, monkeypatch):
    phone(monkeypatch, tmp_path)
    repo = tmp_path / '.git'
    repo.mkdir()
    build = 'a' * 40
    (repo / 'packed-refs').write_text(build + ' refs/heads/master\n')
    (repo / 'HEAD').write_text('ref: refs/heads/master\n')
    (repo / 'config').write_text(f'[remote "origin"]\nurl = https://github.com/{deploy.PROJECT}.git\n')
    (tmp_path / 'last-successful-sha').write_text(build)
    monkeypatch.setattr(deploy, 'ROOT', tmp_path)
    monkeypatch.setattr(deploy, 'STATE', tmp_path)
    monkeypatch.setattr(deploy, 'git', lambda *a: pytest.fail('unexpected subprocess'))
    calls = []
    reply = {'ref':'refs/heads/master', 'object':{'type':'commit','sha': build}}

    class Remote:
        def __init__(self, host, timeout):
            assert host == 'api.github.com' and timeout <= 10

        def request(self, method, path, headers):
            calls.append((method, path))
            assert set(headers) == {'User-Agent', 'Accept'}

        def getresponse(self):
            obj = BytesIO(json.dumps(reply).encode())
            obj.status = 200
            return obj

        def close(self):
            pass

    monkeypatch.setattr(http.client, 'HTTPSConnection', Remote)
    assert deploy.deploy() == 'No new release: ' + build[:12]
    assert calls == [('GET', f'/repos/{deploy.PROJECT}/git/ref/heads/master')]
    reply['object']['sha'] = 'f'*40
    assert deploy.unchanged_release() is None
    (repo / 'config').write_text('[remote "origin"]\nurl = git@internal.example:private.git\n')
    assert deploy.unchanged_release() is None
    assert len(calls) == 2


def test_service_history_is_bounded_and_handles_bad_state(tmp_path):
    path = tmp_path / 'service-history.json'
    path.write_bytes(b'not json')
    for _ in range(7):
        with runtime.ServiceHistory(tmp_path).track():
            pass
    with pytest.raises(RuntimeError), runtime.ServiceHistory(tmp_path).track():
        raise RuntimeError('private context')
    recent = runtime.history(tmp_path)
    assert len(recent) == 6 and recent[-1]['state'] == 'error'
    assert recent[-2]['state'] == 'stopped'
    assert b'private context' not in path.read_bytes()
    assert path.stat().st_mode & 0o077 == 0


def test_no_restart_after_manual_update_or_stale_watcher_and_detect_kill(tmp_path):
    """Actual Git, Waitress and update script. Any service or package command fails."""
    app, remote = tmp_path / 'app', tmp_path / 'origin'
    home, prefix = tmp_path / 'home', tmp_path / 'termux'
    data, config = home / 'private library', home / '.config/mediahub'
    service, tools = prefix / 'var/service/mediahub', prefix / 'bin'
    for folder in (remote, data, config, service, tools):
        folder.mkdir(parents=True)
    for directory in ('mediahub', 'termux'):
        shutil.copytree(ROOT / directory, remote / directory, ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copyfile(ROOT / 'run.py', remote / 'run.py')
    (remote / '.gitignore').write_text('.venv/\n__pycache__/\n')

    def git(*args):
        return subprocess.check_output(['git','-c','user.name=Local','-c','user.email=t@example.org',*args],
                                       cwd=remote, text=True, timeout=15).strip()

    git('init', '-q', '-b', 'master')
    git('add', '.')
    git('commit', '-qm', 'base')
    git('clone', '-q', str(remote), str(app))
    (app / '.venv/bin').mkdir(parents=True)
    (app / '.venv/bin/python').symlink_to(sys.executable)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port = sock.getsockname()[1]
    (config / 'env').write_text(f'export MEDIAHUB_PORT={port}\nexport MEDIAHUB_DATA_DIR="{data}"\n')
    (service / 'run').write_text('# existing mediahub launcher')
    (service / 'run').chmod(0o700)
    for name in ('sv', 'pkg', 'runsv', 'svlogd', 'service-daemon'):
        tool = tools / name
        tool.write_text('#!/bin/sh\ntouch "$HOME/attempted"\nexit 92\n')
        tool.chmod(0o700)
    env = {**os.environ, 'TERMUX_VERSION':'test', 'PREFIX':str(prefix), 'HOME':str(home),
           'PATH':str(tools) + ':' + os.environ['PATH'], 'MEDIAHUB_PORT':str(port),
           'MEDIAHUB_DATA_DIR':str(data), 'MEDIAHUB_CONFIG_DIR':str(config),
           'MEDIAHUB_STATE_DIR':str(home / 'state')}

    def call(*args, **options):
        return subprocess.run(args, env={**env, **options}, cwd=app, text=True, capture_output=True, timeout=15)

    def start():
        child = subprocess.Popen([sys.executable, 'run.py'], env=env, cwd=app)
        try:
            for _ in range(120):
                assert child.poll() is None
                if recover.probe(port)[0] == 'ready':
                    return child
                time.sleep(.05)
            pytest.fail('Timed out while starting server')
        except BaseException:
            child.terminate()
            child.wait(timeout=6)
            raise

    child = start()
    try:
        status = call('bash', 'termux/update.sh')
        assert status.returncode == 0 and 'No restart needed' in status.stdout, status
        status = call('bash', 'termux/install-service.sh', MEDIAHUB_FROM_DEPLOY='1')
        assert status.returncode == 0 and 'already running' in status.stdout, status
        assert child.poll() is None and not (home / 'attempted').exists()
        assert not (home / '.config/aycf').exists()
        assert recover.probe(port)[0] == 'ready'
    finally:
        child.kill()
        child.wait(timeout=5)
    offline = call(sys.executable, '-S', 'termux/recover.py', '--diagnose')
    assert offline.returncode == 1 and 'no recorded stop' in offline.stdout, offline
    assert 'private library' not in offline.stdout
    child = start()
    try:
        info = call(sys.executable, '-S', 'termux/recover.py', '--diagnose')
        assert info.returncode == 0 and 'interrupted' in info.stdout, info
        assert 'Running: ' + git('rev-parse','HEAD')[:12] in info.stdout
    finally:
        child.terminate()
        assert child.wait(timeout=8) == 0
    assert runtime.history(data)[-1]['state'] == 'stopped'
    assert not (home / 'attempted').exists()


def test_automatic_update_yields_to_other_apps(tmp_path, monkeypatch):
    import fcntl
    phone(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(deploy, 'apply_release', lambda: calls.append('update') or 'done')
    lock = tmp_path / '.local/state/termux-apps/change.lock'
    lock.parent.mkdir(parents=True)
    with lock.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert deploy.deploy().startswith('Deferred')
        assert not calls
    assert deploy.deploy() == 'done'
    assert calls == ['update']

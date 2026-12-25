"""Real local HTTP and browser checks. Never access the device's service tree."""
import fcntl
import json
import shutil
import socket
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest
from werkzeug.serving import make_server

from mediahub import browser_network
from mediahub.app import create_app
from termux import recover
from test_anime import anime_ui
from test_anime_ui import wait
from test_installer_supervisor import installer


@pytest.fixture
def endpoint():
    result = {'ok': True, 'service': 'mediahub'}

    def respond(environ, start_response):
        assert environ['PATH_INFO'] == '/health'
        start_response('200 OK', [('Content-Type', 'application/json')])
        return [json.dumps(result).encode()]

    server = make_server('127.0.0.1', 0, respond)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, result
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()


def test_local_probe_uses_configured_port_without_running_env_or_contacting_sv(tmp_path, endpoint):
    port, data = endpoint
    (tmp_path / 'env').write_text(f'export MEDIAHUB_PORT={port}\nOTHER=$(touch private-marker)\n')
    for result in (dict(service='mediahub', ok=True), dict(service='other', ok=True), dict(service='mediahub', ok=False)):
        data.update(result)
        check = subprocess.run([sys.executable, '-S', recover.__file__, '--check'],
                               env={'MEDIAHUB_CONFIG_DIR': str(tmp_path)}, cwd=tmp_path,
                               text=True, capture_output=True, timeout=10)
        expected = result['service'] == 'mediahub' and result['ok']
        assert check.returncode == (0 if expected else 1), check
        assert str(port) in check.stdout and not (tmp_path / 'private-marker').exists()


def test_recovery_is_limited_to_missing_enabled_service(installer, monkeypatch):
    root, prefix, home, run = installer
    assert run().returncode == 0
    service = prefix / 'var/service/mediahub'
    config = home / '.config/mediahub/env'
    monkeypatch.setattr(recover, 'ROOT', root)
    assert recover.owns_launcher(service, config)
    assert not recover.owns_launcher(service, home / 'another-env')
    calls = []

    def command(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout='down: mediahub')

    monkeypatch.setattr(recover.subprocess, 'run', command)
    monkeypatch.setattr(recover.time, 'sleep', lambda _: None)
    monkeypatch.setattr(recover, 'probe', lambda _: ('missing', 'offline'))
    (service / 'down').touch()
    assert not recover.recover(8084, service, config)[0]
    assert (service / 'down').exists()
    (service / 'down').unlink()
    with (service / '.control.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert not recover.recover(8084, service, config)[0]
    assert not calls
    states = iter([('missing',''), ('missing',''), ('ready','OK')])
    monkeypatch.setattr(recover, 'probe', lambda _: next(states))
    assert recover.recover(8084, service, config) == (True, 'OK')
    assert len(calls) == 3
    assert all(call[-1] == str(service) for call in calls)
    assert calls[-1][-2] == 'up' and not (service / 'down').exists()


def test_occupied_or_unresponsive_port_is_left_alone(installer, monkeypatch):
    root, prefix, home, run = installer
    assert run().returncode == 0
    monkeypatch.setattr(recover, 'ROOT', root)
    monkeypatch.setattr(recover.subprocess, 'run', lambda *a, **kw: pytest.fail('must not change services'))
    for status in ('blocked', 'ready'):
        monkeypatch.setattr(recover, 'probe', lambda _: (status, 'occupied'))
        assert recover.recover(8084, prefix / 'var/service/mediahub', home / '.config/mediahub/env') == (status == 'ready', 'occupied')


def test_pid_without_http_is_not_success_or_a_reason_to_restart(installer, monkeypatch):
    root, prefix, home, run = installer
    assert run().returncode == 0
    service = prefix / 'var/service/mediahub'

    def status_only(args, **kwargs):
        assert args == ['sv', 'status', str(service)]
        return SimpleNamespace(returncode=0, stdout='run: mediahub: (pid 30581) 10s')

    monkeypatch.setattr(recover, 'ROOT', root)
    monkeypatch.setattr(recover, 'probe', lambda _: ('missing', 'offline'))
    monkeypatch.setattr(recover.subprocess, 'run', status_only)
    monkeypatch.setattr(recover.time, 'sleep', lambda _: None)
    ok, message = recover.recover(8084, service, home / '.config/mediahub/env')
    assert not ok
    assert 'No response' in message


def test_offline_navigation_verifies_the_listener_then_returns(anime_ui, tmp_path, monkeypatch):
    driver, url, store = anime_ui
    driver.cdp('Emulation.setDeviceMetricsOverride', width=360, height=800, deviceScaleFactor=1, mobile=True)
    driver.call('/url', {'url': url})
    wait(driver, 'navigator.serviceWorker && navigator.serviceWorker.controller')

    def offline(host, target):
        raise OSError('Server unavailable')

    monkeypatch.setattr(browser_network, 'dial_public', offline)
    driver.call('/url', {'url': url + '/?url=https://example.org/sample#download'})
    wait(driver, 'document.querySelector("#retry") && !document.querySelector("#retry").disabled')
    assert driver.script('return document.querySelector("#address").textContent') == url.split('//')[1]
    assert driver.script('return document.documentElement.scrollWidth <= innerWidth')
    assert driver.script('return !document.body.textContent.includes("example.org")')

    # Model another listener, a cold start and a recovered app on the same
    # phone port. Chromium may request the worker script between health probes.
    app = create_app(tmp_path / 'restored')
    result = {'ok': True, 'service': 'other'}
    app.view_functions['health'] = lambda: (result, 200 if result['ok'] else 503)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def restored(host, target):
        if host != '127.0.0.1' or url != f'http://{host}:{target}':
            raise OSError('External connections disabled')
        return socket.create_connection((host, server.server_port))

    try:
        monkeypatch.setattr(browser_network, 'dial_public', restored)
        driver.script('document.querySelector("#retry").click()')
        wait(driver, 'document.querySelector("#status")?.textContent.includes("Could not verify")')
        result.update(service='mediahub', ok=False)
        driver.script('document.querySelector("#retry").click()')
        wait(driver, 'document.querySelector("#status")?.textContent.includes("not ready")')
        result['ok'] = True  # No further click. The retry loop must recover by itself.
        wait(driver, 'document.querySelector("#url")?.value === "https://example.org/sample"')
        assert driver.script('return location.hash') == '#download'
        assert not store.list() and not app.extensions['store'].list()
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()


def test_automatic_offline_page_update_skips_restart_but_backend_update_does_not(installer):
    root, prefix, home, run = installer
    assert run().returncode == 0
    (prefix / 'bin/git').symlink_to(shutil.which('git'))

    def git(*args):
        return subprocess.check_output(['git', '-c', 'user.name=Test', '-c', 'user.email=a@example.org',
                                        *args], cwd=root, text=True).strip()

    git('init', '-q')
    page = root / 'mediahub/static/service-worker.js'
    page.parent.mkdir(parents=True)
    page.write_text('before')
    git('add', 'mediahub', 'termux')
    git('commit', '-qm', 'initial')
    (home / '.local/state/mediahub/last-successful-sha').write_text(git('rev-parse', 'HEAD') + '\n')
    (home / 'runtime-calls').unlink()
    (home / 'python-calls').unlink()
    page.write_text('after')
    (root / 'termux/recover.py').write_text('# recovery')
    git('add', 'mediahub', 'termux')
    git('commit', '-qm', 'browser update')
    result = run(MEDIAHUB_FROM_DEPLOY='1')
    assert result.returncode == 0, result.stderr
    assert not (home / 'runtime-calls').exists()
    assert (home / 'python-calls').read_text().strip() == 'termux/recover.py'
    (root / 'run.py').write_text('# web change')
    git('add', 'run.py')
    git('commit', '-qm', 'backend update')
    assert run(MEDIAHUB_FROM_DEPLOY='1').returncode == 0
    assert 'restart ' in (home / 'runtime-calls').read_text()

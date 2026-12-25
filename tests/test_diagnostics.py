import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from mediahub import browser_probe, diagnostics
from mediahub.app import create_app
from mediahub.store import Store
from mediahub.worker import Worker, friendly_error


def client_for(root):
    app = create_app(root)
    client = app.test_client()
    client.get('/')
    with client.session_transaction() as session:
        headers = {'X-CSRF-Token': session['csrf']}
    return app, client, headers


def test_job_report_redacts_and_downloads_bounded_log(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics, 'runtime_info', lambda: 'Chromium: test-version')
    app, client, _ = client_for(tmp_path)
    store = app.extensions['store']
    job = store.add('https://media.example.org/private-path?signature=secret-link#frag', 'video', '720', 'browser')
    store.update(job['id'], status='failed', stage='browser_start', error='Browser playback could not finish.')
    folder = tmp_path / 'downloads' / job['id']
    folder.mkdir(parents=True)
    log = folder / 'download.log'
    log.write_text('TITLE:"Private media title"\nRESULT:{"filepath":"Private path"}\n'
                   'Authorization: Bearer secret-auth\nCookie: sid=secret-cookie\n'
                   'https://user:secret-password@media.example.org/path-token?token=secret-query\n'
                   'ordinary message\n' * 12000 + 'ChromeDriver only supports Chrome version 123\n')
    url = f'/api/jobs/{job["id"]}/diagnostics'
    result = client.get(url)
    assert result.status_code == 200
    report = result.json['report']
    assert len(report) < 110000
    for hidden in ('secret-link', 'private-path', 'Private media title', 'Private path', 'secret-auth',
                   'secret-cookie', 'secret-password', 'path-token', 'secret-query'):
        assert hidden not in report
    assert 'media.example.org' in report and 'Starting Chromium' in report
    assert 'ChromeDriver only supports Chrome version 123' in report
    assert 'Middle of long log omitted' in report
    saved = client.get(url + '?download=1')
    assert saved.mimetype == 'text/plain' and 'attachment;' in saved.headers['Content-Disposition']
    assert saved.headers['Cache-Control'] == 'no-store'
    assert client.get(url, headers={'Host': 'other.example'}).status_code == 403
    assert client.get('/api/jobs/' + '0' * 32 + '/diagnostics').status_code == 404
    assert client.get('/api/jobs/../../secret/diagnostics').status_code == 404
    assert diagnostics.redact(report) == report.rstrip('\n')


def test_older_job_without_log_and_setup_check_api(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics, 'runtime_info', lambda: 'Chromium: missing')
    app, client, headers = client_for(tmp_path)
    job = app.extensions['store'].add('https://media.example.org/video', 'video', '720')
    text = client.get(f'/api/jobs/{job["id"]}/diagnostics').json['report']
    assert 'No log has been written yet' in text
    assert 'older job or waiting' in text
    assert client.post('/api/diagnostics/browser-check').status_code == 403
    monkeypatch.setattr('mediahub.app.check_browser', lambda root: {'ok': False, 'message': 'Chromium is missing.'})
    result = client.post('/api/diagnostics/browser-check', headers=headers)
    assert result.status_code == 200 and result.json['ok'] is False
    assert 'Chromium' in result.json['message']
    assert client.get('/api/diagnostics').status_code == 200


def test_worker_records_setup_failure_and_final_stage(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = store.add('https://media.example.org/video', 'video', '720')
    monkeypatch.setattr('mediahub.worker.shutil.which', lambda _: None)
    with pytest.raises(RuntimeError, match='FFmpeg is missing'):
        Worker(store).download(job)
    assert store.get(job['id'])['stage'] == 'setup'
    assert 'FFmpeg is missing' in diagnostics.read_log(tmp_path / 'downloads' / job['id'] / 'download.log')
    monkeypatch.setattr('mediahub.worker.shutil.which', lambda _: '/test/ffmpeg')
    script = "import json;print('DIAG:'+json.dumps({'stage':'page','message':'loading'}),flush=True);print('ERROR: Site stopped the request',flush=True);raise SystemExit(7)"
    monkeypatch.setattr('mediahub.worker.command', lambda *args: [sys.executable, '-c', script])
    with pytest.raises(RuntimeError):
        Worker(store).download(job)
    assert store.get(job['id'])['stage'] == 'page'
    assert 'code 7' in diagnostics.read_log(tmp_path / 'downloads' / job['id'] / 'download.log')


def test_silent_worker_is_stopped_and_explains_timeout(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = store.add('https://media.example.org/video', 'video', '720')
    monkeypatch.setattr('mediahub.worker.shutil.which', lambda _: '/test/ffmpeg')
    pidfile = tmp_path / 'pid'
    script = f'import os,time;from pathlib import Path;Path({str(pidfile)!r}).write_text(str(os.getpid()));time.sleep(30)'
    monkeypatch.setattr('mediahub.worker.command', lambda *args: [sys.executable, '-c', script])
    with pytest.raises(RuntimeError, match='No downloader output') as error:
        Worker(store, idle_timeout=.2).download(job)
    assert 'Reading the video page' in str(error.value)
    assert 'Diagnostics' in friendly_error(str(error.value))
    with pytest.raises(ProcessLookupError):
        os.kill(int(pidfile.read_text()), 0)
    assert 'attempt was stopped' in diagnostics.read_log(tmp_path / 'downloads' / job['id'] / 'download.log')


def test_worker_uses_final_error_instead_of_repeating_browser_noise(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = store.add('https://media.example.org/video', 'video', '720')
    monkeypatch.setattr('mediahub.worker.shutil.which', lambda _: '/test/ffmpeg')
    script = "print('ERROR: earlier extractor error');print('Browser driver warning: dbus unavailable');print('ERROR: Browser-only source failed');print('DIAG:{\"stage\":\"network\",\"message\":\"Finished\"}');raise SystemExit(1)"
    monkeypatch.setattr('mediahub.worker.command', lambda *args: [sys.executable, '-c', script])
    with pytest.raises(RuntimeError) as error:
        Worker(store).download(job)
    assert str(error.value) == 'ERROR: Browser-only source failed'
    report = diagnostics.read_log(tmp_path / 'downloads' / job['id'] / 'download.log')
    assert report.count('Browser driver warning: dbus unavailable') == 1
    assert 'Source 1 failed: ERROR: Browser-only source failed' in report


def test_worker_does_not_keep_extractor_error_after_browser_traceback(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = store.add('https://media.example.org/video', 'video', '720')
    monkeypatch.setattr('mediahub.worker.shutil.which', lambda _: '/test/ffmpeg')
    script = "print('ERROR: Unsupported URL',flush=True);print('BROWSING:',flush=True);raise ValueError('Browser found no reusable video. No recognised player controls during discovery.')"
    monkeypatch.setattr('mediahub.worker.command', lambda *args: [sys.executable, '-c', script])
    with pytest.raises(RuntimeError) as error:
        Worker(store).download(job)
    assert str(error.value).startswith('ValueError: Browser found no reusable video.')
    assert 'No video or recognised Play control' in friendly_error(str(error.value))


def test_transfer_heartbeats_keep_slow_download_alive(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = store.add('https://media.example.org/video', 'video', '720')
    monkeypatch.setattr('mediahub.worker.shutil.which', lambda _: '/test/ffmpeg')
    def command(job, directory):
        output = directory / 'video.mp4'
        script = f'''import json,time
from pathlib import Path
for _ in range(12):
 print('DIAG:'+json.dumps({{'stage':'download','message':'transfer active'}}),flush=True)
 time.sleep(.08)
Path({str(output)!r}).write_bytes(b'media')
print('RESULT:'+json.dumps({{'title':'test','filepath':{str(output)!r}}}),flush=True)
'''
        return [sys.executable, '-c', script]
    monkeypatch.setattr('mediahub.worker.command', command)
    Worker(store, idle_timeout=.2).download(job)
    assert store.get(job['id'])['stage'] == 'complete'


def test_removing_completed_job_during_log_cleanup_does_not_fail(tmp_path, monkeypatch):
    app, client, headers = client_for(tmp_path)
    store = app.extensions['store']
    job = store.add('https://media.example.org/video', 'video', '720')
    worker = Worker(store)
    def complete_and_remove(job, directory):
        store.update(job['id'], status='complete')
        assert client.delete(f'/api/jobs/{job["id"]}', headers=headers).status_code == 204
    monkeypatch.setattr(worker, '_download', complete_and_remove)
    worker.download(job)
    assert store.get(job['id']) is None


def test_browser_command_timeout_has_stage(monkeypatch):
    import requests
    driver = browser_probe.Driver(12345)
    def fail(*args, **kwargs):
        raise requests.Timeout()
    monkeypatch.setattr(driver.http, 'request', fail)
    with pytest.raises(ValueError, match='30s during Starting Chromium'):
        driver.call('', {})
    driver.http.close()


def test_export_formats_event_times_and_handles_partial_lines(tmp_path):
    log = tmp_path / 'download.log'
    log.write_text('DIAG:' + json.dumps({'at': 0, 'stage': 'browser_start', 'message': 'Starting'}) + '\nDIAG:{"at":')
    text = diagnostics.read_log(log)
    assert '[1970-01-01T00:00:00+00:00] Starting Chromium: Starting' in text
    assert 'DIAG:{"at":' in text


def test_driver_startup_failure_retains_diagnostic(tmp_path, capsys):
    executable = tmp_path / 'broken-driver'
    executable.write_text('#!/bin/sh\necho "driver-loader: missing shared library libexample.so" >&2\nexit 1\n')
    executable.chmod(0o700)
    with pytest.raises(ValueError, match='ChromeDriver'):
        with browser_probe.browser_session('/fake/chrome', str(executable), 12345, tmp_path):
            pytest.fail('A broken driver must not start')
    assert 'missing shared library libexample.so' in capsys.readouterr().err


def test_browser_setup_timeout_keeps_report_and_cleans_up(tmp_path, monkeypatch):
    original = subprocess.Popen
    def hanging(*args, **kwargs):
        return original([sys.executable, '-c', 'import time;time.sleep(30)'], **kwargs)
    monkeypatch.setattr(diagnostics.subprocess, 'Popen', hanging)
    monkeypatch.setattr(diagnostics, 'BROWSER_CHECK_TIMEOUT', .2)
    result = diagnostics.check_browser(tmp_path)
    assert result['ok'] is False
    assert 'timed out' in (tmp_path / 'browser-check.log').read_text()
    assert [path.name for path in tmp_path.iterdir()] == ['browser-check.log']


def test_real_browser_setup_check(tmp_path):
    if not all(browser_probe.browser_tools()):
        pytest.skip('Matching browser and driver required')
    result = diagnostics.check_browser(tmp_path)
    assert result['ok'], (tmp_path / 'browser-check.log').read_text()
    assert 'page scripting passed' in result['message']
    assert [path.name for path in tmp_path.iterdir()] == ['browser-check.log']


def test_driver_restarts_once_before_creating_a_session(tmp_path, monkeypatch, capsys):
    executable = tmp_path / 'driver'
    executable.write_text('''#!/bin/sh
echo started >> "$0.launches"
if [ "$(wc -l < "$0.launches")" -eq 1 ]; then
  echo "temporary port failure"
  exit 1
fi
echo "ChromeDriver was started successfully on port 12345."
exec sleep 10
''')
    executable.chmod(0o700)
    sessions = []
    def call(self, path, *args, **kwargs):
        if path == '' and kwargs.get('method') != 'DELETE':
            sessions.append(self.url)
            return {'sessionId':'fixture'}
    monkeypatch.setattr(browser_probe.Driver, 'call', call)
    with browser_probe.browser_session('/fake/chrome', str(executable), 23456, tmp_path) as driver:
        assert driver.url.endswith('/session/fixture')
    assert sessions == ['http://127.0.0.1:12345/session']
    assert (tmp_path / 'driver.launches').read_text().splitlines() == ['started', 'started']
    assert 'temporary port failure' in capsys.readouterr().err

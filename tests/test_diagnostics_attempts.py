import json

from mediahub import diagnostics
from mediahub.store import Store


def start(at):
    return 'DIAG:' + json.dumps({'at': at, 'stage': 'setup', 'message': 'Download started. Mode=browser;'}) + '\n'


def test_latest_attempt_keeps_current_failure_and_exact_omitted_count(tmp_path):
    log = tmp_path / 'download.log'
    log.write_text(start(1) + 'ERROR: Old failure\n' + start(2) + 'ERROR: Another old failure\n' +
                   start(3) + 'Player loaded\nERROR: Current invalid manifest\n')
    text = diagnostics.read_log(log, latest_attempt=True)
    assert 'Earlier attempts omitted: 2' in text
    assert 'Old failure' not in text and 'Another old failure' not in text
    assert 'Player loaded' in text and 'Current invalid manifest' in text
    assert text.count('Download started.') == 1
    assert '[1970-01-01T00:00:03+00:00]' in text
    # Direct diagnostic consumers can still request the original bounded log.
    assert 'Old failure' in diagnostics.read_log(log)


def test_running_attempt_hides_previous_failure_and_redacts_current_content(tmp_path):
    log = tmp_path / 'download.log'
    log.write_text(start(1) + 'ERROR: Previous failure\n' + start(2) +
                   'TITLE:"Private title"\nRESULT:{"filepath":"Private path"}\n'
                   'Cookie: private-cookie\nhttps://user:private-password@media.example.org/private-path?token=private-token\n'
                   'Looking for the player\nDIAG:{"at":')
    text = diagnostics.read_log(log, latest_attempt=True)
    assert 'Previous failure' not in text and 'Looking for the player' in text
    assert 'DIAG:{"at":' in text  # A concurrently written last event is retained.
    for hidden in ('Private title', 'Private path', 'private-cookie', 'private-password', 'private-path', 'private-token'):
        assert hidden not in text
    assert 'media.example.org' in text


def test_bounded_tail_does_not_claim_an_exact_total_count(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics, 'LOG_LIMIT', 600)
    log = tmp_path / 'download.log'
    log.write_text(start(1) + 'Old details\n' * 200 + start(2) + 'Latest details\nERROR: Latest failure\n')
    text = diagnostics.read_log(log, latest_attempt=True)
    assert 'total attempt count unavailable' in text
    assert 'Old details' not in text
    assert 'Latest details' in text and 'Latest failure' in text
    assert 'Earlier attempts omitted:' not in text


def test_long_current_attempt_never_splices_old_attempt_header(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics, 'LOG_LIMIT', 400)
    log = tmp_path / 'download.log'
    log.write_text(start(1) + 'ERROR: Old failure\n' + start(2) + 'New details\n' * 100 + 'ERROR: New failure\n')
    text = diagnostics.read_log(log, latest_attempt=True)
    assert 'Latest download attempt start not retained' in text
    assert 'New failure' in text and 'Old failure' not in text
    assert 'Download started.' not in text
    assert len(text.encode()) < 600


def test_attempt_start_exactly_at_tail_boundary_is_retained(tmp_path, monkeypatch):
    current = start(2) + 'ERROR: Current failure\n'
    monkeypatch.setattr(diagnostics, 'LOG_LIMIT', len(current.encode()))
    log = tmp_path / 'download.log'
    log.write_text(start(1) + 'Old attempt\n' + current)
    text = diagnostics.read_log(log, latest_attempt=True)
    assert 'Showing latest download attempt.' in text
    assert 'Download started.' in text and 'Current failure' in text
    assert 'Old attempt' not in text


def test_legacy_formatted_starts_and_non_markers(tmp_path):
    log = tmp_path / 'download.log'
    log.write_text('[2026-01-01T00:00:00+00:00] Checking download setup: Download started.\nOld attempt\n'
                   '[2026-01-02T00:00:00+00:00] Checking download setup: Download started.\n'
                   'ERROR: Download started. is text in an error, not a boundary\n'
                   'DIAG:{"stage":"player","message":"Download started."}\nCurrent attempt\n')
    text = diagnostics.read_log(log, latest_attempt=True)
    assert 'Earlier attempts omitted: 1' in text
    assert 'Old attempt' not in text and 'Current attempt' in text
    assert 'is text in an error' in text


def test_report_selects_latest_download_but_keeps_setup_context(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics, 'runtime_info', lambda: 'Test runtime')
    store = Store(tmp_path)
    job = store.add('https://media.example.org/episode', 'video', '720')
    folder = tmp_path / 'downloads' / job['id']
    folder.mkdir(parents=True)
    (folder / 'download.log').write_text(start(1) + 'ERROR: Previous attempt\n' + start(2) + 'ERROR: Current attempt\n')
    (tmp_path / 'browser-check.log').write_text('Browser scripting passed\n')
    text = diagnostics.report(store, job)
    assert 'DOWNLOAD LOG' in text and 'Current attempt' in text and 'Previous attempt' not in text
    assert 'LAST BROWSER SETUP CHECK' in text and 'Browser scripting passed' in text

"""A leftover FIFO must never stand in for a responsive service supervisor."""
import os
from pathlib import Path
import shutil
import subprocess
import time
import pytest

ROOT = Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('paused', [False, True])
def test_recovery_ignores_stale_fifo_and_preserves_policy(tmp_path, paused):
    service = tmp_path / 'service'
    (service / 'supervise').mkdir(parents=True)
    os.mkfifo(service / 'supervise/ok')
    if paused:
        (service / 'down').touch()
    binary = tmp_path / 'bin'
    binary.mkdir()
    sv = binary / 'sv'
    sv.write_text('#!/bin/sh\n[ -f "$2/ready" ] || exit 1\nprintf "down: service\\n"\n')
    runsv = binary / 'runsv'
    runsv.write_text('#!/bin/sh\n[ -e "$1/down" ] || exit 2\n[ ! -e /proc/$$/fd/8 ] || exit 3\ntouch "$1/ready"\n')
    for file in (sv, runsv):
        file.chmod(0o700)
    result = subprocess.run(['bash', '-c', 'source "$1"; exec 8>"$2/.control.lock"; flock 8; ensure_supervisor "$2"',
                             'test', str(ROOT / 'termux/service-control.sh'), str(service)],
        env={**os.environ, 'PATH': str(binary) + ':' + os.environ['PATH']},
        text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (service / 'ready').exists()
    assert (service / 'down').exists() == paused

@pytest.mark.skipif(not shutil.which('runsv') or not shutil.which('sv'), reason='runit required')
def test_real_recovery_does_not_start_app_until_explicit_up(tmp_path):
    service = tmp_path / 'service'
    service.mkdir()
    run = service / 'run'
    run.write_text('#!/bin/sh\nexec sleep 60\n')
    run.chmod(0o700)
    try:
        result = subprocess.run(['bash', '-c', 'source "$1"; ensure_supervisor "$2"',
            'test', str(ROOT / 'termux/service-control.sh'), str(service)], capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stderr
        assert subprocess.check_output(['sv', 'status', str(service)], text=True).startswith('down:')
        assert not (service / 'down').exists()
        subprocess.run(['sv', '-w', '5', 'up', str(service)], check=True, capture_output=True, timeout=8)
        assert subprocess.check_output(['sv', 'status', str(service)], text=True).startswith('run:')
    finally:
        subprocess.run(['sv', '-w', '5', 'down', str(service)], capture_output=True, timeout=8)
        subprocess.run(['sv', 'exit', str(service)], capture_output=True, timeout=5)

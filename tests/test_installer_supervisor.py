"""Exercise the real shell installer with delayed fake Termux supervision."""
import os
import pytest
from pathlib import Path
import shutil
import subprocess


@pytest.mark.parametrize("paused", [False, True])
@pytest.mark.parametrize("stale_fifo", [False, True])
def test_installer_preserves_service_policy(tmp_path, paused, stale_fifo):
    root = tmp_path / 'app'; (root/'termux').mkdir(parents=True)
    script = Path(__file__).parents[1]/'termux/install-service.sh'
    shutil.copy(script, root/'termux/install-service.sh')
    shutil.copy(script.parent/'service-control.sh', root/'termux/service-control.sh')
    (root/'.venv/bin').mkdir(parents=True)
    prefix = tmp_path/'usr'; binary = prefix/'bin'; binary.mkdir(parents=True)
    profile = prefix/'etc/profile.d'; profile.mkdir(parents=True)
    home = tmp_path/'home'; home.mkdir()
    def executable(path, content):
        path.write_text('#!/bin/bash\n'+content+'\n'); path.chmod(0o755)
    executable(root/'.venv/bin/python', 'exit 0')
    executable(binary/'pkg', 'exit 0')
    executable(binary/'ffmpeg', 'exit 0')
    executable(binary/'sv-enable', 'echo unexpected-enable >&2; exit 1')
    executable(binary/'sv', '\n'.join([
        'directory="${@: -1}"; action="${@: -2:1}"',
        'if [ "$action" = status ]; then',
        '  [ -f "$directory/ready" ] || exit 1',
        '  echo "down: $directory"',
        'else',
        '  echo "$action $directory" >> "$HOME/runtime-calls"',
        'fi',
    ]))
    executable(binary/'runsv', '[ -e "$1/down" ] || exit 1; touch "$1/ready"')
    if stale_fifo:
        stale = prefix / 'var/service/mediahub/supervise'
        stale.mkdir(parents=True)
        os.mkfifo(stale / 'ok')
        (stale / 'status').write_bytes(bytes(17) + b'd')
    if paused:
        paused_dir = prefix / 'var/service/mediahub'
        paused_dir.mkdir(parents=True, exist_ok=True)
        (paused_dir / 'down').touch()
        executable(binary/'sv-enable', 'echo unexpected-enable >&2; exit 1')
    result = subprocess.run(['bash',str(root/'termux/install-service.sh')], env={**os.environ, 'PREFIX':str(prefix), 'HOME':str(home), 'PATH':str(binary)+':'+os.environ['PATH']}, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    if paused:
        assert (paused_dir / 'down').exists()
        assert 'set to Off' in result.stdout
        assert 'restart' not in (home/'runtime-calls').read_text()
        return
    for service in ('mediahub','mediahub-deploy'):
        assert prefix.joinpath('var/service',service,'run').exists()

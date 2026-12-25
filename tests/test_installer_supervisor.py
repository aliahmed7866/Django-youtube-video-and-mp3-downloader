"""Exercise the real shell installer with isolated Termux tools and supervision."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest


def executable(path, content):
    path.write_text('#!/bin/bash\n' + content + '\n')
    path.chmod(0o755)


@pytest.fixture
def installer(tmp_path):
    root = tmp_path / 'app'
    (root / 'termux').mkdir(parents=True)
    scripts = Path(__file__).parents[1] / 'termux'
    for name in ('install-service.sh', 'service-control.sh', 'update.sh'):
        shutil.copy(scripts / name, root / 'termux' / name)
    (root / '.venv/bin').mkdir(parents=True)
    prefix = tmp_path / 'usr'
    binary = prefix / 'bin'
    binary.mkdir(parents=True)
    home = tmp_path / 'home'
    home.mkdir()

    # Don't let installed host packages mask missing Termux tools.
    for tool in ('bash', 'dirname', 'mkdir', 'chmod', 'mv', 'dd', 'touch', 'rm', 'nohup', 'sleep', 'flock'):
        (binary / tool).symlink_to(shutil.which(tool))
    for tool in ('ffmpeg', 'ffprobe', 'node', 'python', 'svlogd'):
        executable(binary / tool, 'exit 0')
    executable(root / '.venv/bin/python', '''
echo "$*" >> "$HOME/python-calls"
if [[ "$*" == *"pip install"* ]]; then
  if [[ "$*" == *"--no-index"* ]]; then exit "$LOCAL_PIP"; fi
  exit "$ONLINE_PIP"
fi
exit 0''')
    executable(binary / 'pkg', '''
echo "$*" >> "$HOME/pkg-calls"
if [ "$MIRROR" = broken ]; then
  echo "File has unexpected size. Mirror sync in progress?" >&2
  exit 100
fi
exit 0''')
    executable(binary / 'sv-enable', 'echo unexpected-enable >&2; exit 1')
    executable(binary / 'sv', '''
directory="${@: -1}"; action="${@: -2:1}"
if [ "$action" = status ]; then
  [ -f "$directory/ready" ] || exit 1
  echo "down: $directory"
else
  echo "$action $directory" >> "$HOME/runtime-calls"
fi''')
    executable(binary / 'runsv', '[ -e "$1/down" ] || exit 1; touch "$1/ready"')

    def run(script='install-service.sh', **options):
        env = dict(PREFIX=str(prefix), HOME=str(home), PATH=str(binary),
                   LOCAL_PIP='0', ONLINE_PIP='1', MIRROR='broken')
        return subprocess.run(['bash', str(root / 'termux' / script)], env={**env, **options},
                              capture_output=True, text=True, timeout=15)
    return root, prefix, home, run


@pytest.mark.parametrize("paused", [False, True])
@pytest.mark.parametrize("stale_fifo", [False, True])
def test_installer_preserves_service_policy(installer, paused, stale_fifo):
    _, prefix, home, run = installer
    service_dir = prefix / 'var/service/mediahub'
    if stale_fifo:
        stale = service_dir / 'supervise'
        stale.mkdir(parents=True)
        os.mkfifo(stale / 'ok')
        (stale / 'status').write_bytes(bytes(17) + b'd')
    if paused:
        service_dir.mkdir(parents=True, exist_ok=True)
        (service_dir / 'down').touch()
    result = run()
    assert result.returncode == 0, result.stderr
    assert not (home / 'pkg-calls').exists()
    if paused:
        assert (service_dir / 'down').exists()
        assert 'set to Off' in result.stdout
        assert 'restart' not in (home / 'runtime-calls').read_text()
        return
    for service in ('mediahub', 'mediahub-deploy'):
        assert prefix.joinpath('var/service', service, 'run').exists()


def test_manual_update_succeeds_with_unreachable_package_indexes(installer):
    _, prefix, home, run = installer
    executable(prefix / 'bin/git', '''
if [[ "$*" == "branch --show-current" ]]; then echo master; fi
echo "$*" >> "$HOME/git-calls"''')
    result = run('update.sh')
    assert result.returncode == 0, result.stderr
    assert 'pull --ff-only origin master' in (home / 'git-calls').read_text()
    assert 'Media Hub ready' in result.stdout
    assert not (home / 'pkg-calls').exists()
    pip = [line for line in (home / 'python-calls').read_text().splitlines() if 'pip install' in line]
    assert len(pip) == 1 and '--no-index' in pip[0]
    assert 'restart ' in (home / 'runtime-calls').read_text()


def test_missing_runtime_and_broken_mirror_stop_before_restart(installer):
    _, prefix, home, run = installer
    (prefix / 'bin/ffprobe').unlink()
    (prefix / 'bin/node').unlink()
    result = run()
    assert result.returncode != 0
    assert 'unexpected size' in result.stderr and 'termux-change-repo' in result.stderr
    assert (home / 'pkg-calls').read_text().strip() == 'install -y ffmpeg nodejs'
    assert not (home / 'runtime-calls').exists()


def test_fresh_install_gets_only_missing_runtime_and_build_tools(installer):
    root, prefix, home, run = installer
    binary = prefix / 'bin'
    shutil.move(root / '.venv', root / 'new-env')
    (binary / 'node').unlink()
    executable(binary / 'make', 'exit 0')
    executable(binary / 'python', '[[ "$*" = "-m venv .venv" ]] && mv new-env .venv')
    executable(binary / 'pkg', '''
echo "$*" >> "$HOME/pkg-calls"
case "$*" in
  "install -y nodejs") touch "$PREFIX/bin/node"; chmod +x "$PREFIX/bin/node";;
  "install -y clang") touch "$PREFIX/bin/clang"; chmod +x "$PREFIX/bin/clang";;
  *) exit 100;;
esac''')
    result = run(LOCAL_PIP='1', ONLINE_PIP='0')
    assert result.returncode == 0, result.stderr
    assert (home / 'pkg-calls').read_text().splitlines() == ['install -y nodejs', 'install -y clang']
    assert 'Media Hub ready' in result.stdout


@pytest.mark.parametrize('pip_status', ['0', '1'])
def test_unsatisfied_requirements_still_get_installed(installer, pip_status):
    _, _, home, run = installer
    result = run(LOCAL_PIP='1', ONLINE_PIP=pip_status, MIRROR='working')
    assert (home / 'pkg-calls').read_text().strip() == 'install -y clang make'
    assert '-m pip install -r requirements.txt' in (home / 'python-calls').read_text()
    assert (result.returncode == 0) == (pip_status == '0')
    assert (home / 'runtime-calls').exists() == (pip_status == '0')


def test_watcher_does_not_contact_mirrors_or_restart_itself(installer):
    _, _, home, run = installer
    result = run(MEDIAHUB_FROM_DEPLOY='1')
    assert result.returncode == 0, result.stderr
    assert not (home / 'pkg-calls').exists()
    assert 'mediahub-deploy' not in (home / 'runtime-calls').read_text()


def test_watcher_reports_missing_tools_without_changing_packages(installer):
    _, prefix, home, run = installer
    (prefix / 'bin/flock').unlink()
    result = run(MEDIAHUB_FROM_DEPLOY='1')
    assert result.returncode != 0
    assert 'util-linux' in result.stderr and 'install-service.sh' in result.stderr
    assert not (home / 'pkg-calls').exists()
    assert not (home / 'runtime-calls').exists()


def test_manual_update_defers_before_git_during_another_app_change(installer):
    import fcntl
    _, prefix, home, run = installer
    executable(prefix / 'bin/git', 'touch "$HOME/git-calls"; exit 42')
    gate = home / '.local/state/termux-apps/change.lock'
    gate.parent.mkdir(parents=True)
    with gate.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert run('update.sh').returncode == 75
        assert not (home / 'git-calls').exists()
        assert not (home / 'runtime-calls').exists()

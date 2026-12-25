"""Runit watcher: fast-forward master updates, report status, retry failures."""
import configparser
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
if not __package__:
    sys.path.insert(0, str(ROOT))
from mediahub.runtime import on_phone, revision

PROJECT = 'aliahmed7866/Django-youtube-video-and-mp3-downloader'
STATE = Path(os.environ.get('MEDIAHUB_STATE_DIR', '~/.local/state/mediahub')).expanduser()


def git(*args):
    return subprocess.check_output(['git', '-c', 'core.fileMode=false', *args], cwd=ROOT, text=True, timeout=90).strip()


def remote_matches(build):
    """A hint only. Only the regular fast-forward path can install new code."""
    from http.client import HTTPSConnection, HTTPException
    connection = HTTPSConnection('api.github.com', timeout=8)
    try:
        connection.request('GET', f'/repos/{PROJECT}/git/ref/heads/master',
                           headers={'User-Agent': 'MediaHub-Termux', 'Accept': 'application/vnd.github+json'})
        with connection.getresponse() as response:
            if response.status != 200:
                return False
            info = json.loads(response.read(8192))
            return (isinstance(info, dict) and info.get('ref') == 'refs/heads/master'
                    and isinstance(info.get('object'), dict) and info['object'].get('type') == 'commit'
                    and info['object'].get('sha') == build)
    except (OSError, ValueError, HTTPException, RecursionError):
        return False
    finally:
        connection.close()


def unchanged_release():
    """Avoid launching Git and its helpers on every idle Termux poll."""
    if not on_phone():
        return None
    try:
        repo = ROOT / '.git'
        if (repo / 'HEAD').read_text().strip() != 'ref: refs/heads/master':
            return None
        config = configparser.RawConfigParser()
        config.read(repo / 'config')
        origin = config.get('remote "origin"', 'url', fallback='')
        if origin.removesuffix('.git') != f'https://github.com/{PROJECT}':
            return None
        build = revision(ROOT)
        if build and (STATE / 'last-successful-sha').read_text().strip() == build and remote_matches(build):
            return build
    except (OSError, ValueError, configparser.Error):
        pass
    return None


def deploy():
    if not on_phone():
        return apply_release()
    import fcntl
    folder = Path.home() / '.local/state/termux-apps'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / 'change.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 'Deferred: another Termux app is updating or switching.'
        return apply_release()


def apply_release():
    known = unchanged_release()
    if known:
        return f'No new release: {known[:12]}'
    if git('branch', '--show-current') != 'master':
        return 'Skipped: checkout is not on master.'
    if git('status', '--porcelain', '--untracked-files=no'):
        return 'Skipped: local tracked files have changes.'
    git('fetch', 'origin', 'master')
    target = git('rev-parse', 'origin/master')
    stamp = STATE / 'last-successful-sha'
    if stamp.exists() and stamp.read_text().strip() == target and git('rev-parse', 'HEAD') == target:
        return f'Up to date: {target[:12]}'
    git('merge', '--ff-only', 'origin/master')
    # The installer exits nonzero unless the application responds healthy.
    subprocess.run(['bash', 'termux/install-service.sh'], cwd=ROOT, check=True, timeout=900,
                   env={**os.environ, 'MEDIAHUB_FROM_DEPLOY':'1'})
    stamp.write_text(target + '\n')
    return f'Deployed successfully: {target[:12]}'


def watch():
    STATE.mkdir(parents=True, exist_ok=True)
    # runsv starts the app and the watcher together. Avoid spawning Git,
    # its transport and an installer during the phone's cold start.
    time.sleep(60)
    while True:
        try:
            status = deploy()
        except Exception as exc:
            status = f'Deployment failed; will retry: {exc}'
        (STATE / 'deploy-status.txt').write_text(time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())+'\n'+status+'\n')
        print(status, flush=True)
        time.sleep(300)


if __name__ == '__main__':
    watch()

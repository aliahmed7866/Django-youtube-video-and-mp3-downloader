"""Single local Media Hub server. Reserve the port before touching queued work."""
import fcntl
import logging
import os
from pathlib import Path
import signal
import socket
import time


def main():
    started = time.monotonic()
    port = int(os.environ.get('MEDIAHUB_PORT', '8083'))
    root = Path(os.environ.get('MEDIAHUB_DATA_DIR', '~/.local/share/mediahub')).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'service.lock').open('a') as lock, socket.socket() as listener:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('Media Hub already owns this library. Leaving the running instance alone.')
        # Reserve the loopback port before Flask imports, database recovery or
        # spawning downloaders. Waitress will own this same socket until exit.
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', port))
        listener.listen()
        print(f'Media Hub starting on port {port}', flush=True)

        from mediahub.runtime import ServiceHistory, revision
        lifetime = ServiceHistory(root)
        with lifetime.track():
            serve(root, listener, port, started, lifetime, revision(Path(__file__).resolve().parent))


def serve(root, listener, port, started, lifetime, build):
    from waitress import create_server
    from mediahub.app import create_app
    from mediahub.worker import Worker
    from mediahub.cast import clean_abandoned

    app = create_app(root)
    app.config['RUNNING_REVISION'] = build
    clean_abandoned(root)
    worker = app.extensions['worker'] = Worker(app.extensions['store'])
    editor = app.extensions['editor']
    logging.basicConfig()
    server = create_server(app, sockets=[listener], threads=4, max_request_body_size=2 * 1024**3)

    def shutdown(signum, frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        # A cold launch may coincide with other Termux services. The workers
        # remain responsive to shutdown while queued jobs wait in SQLite.
        worker.start(backlog_delay=10)
        editor.start(backlog_delay=15)
        lifetime.record('ready', revision=build[:12])
        print(f'Media Hub serving on port {port} after {time.monotonic()-started:.2f}s', flush=True)
        server.run()
    finally:
        worker.stop.set()
        editor.stop.set()
        app.extensions['cast'].close()
        for thread in (worker.thread, editor.thread):
            if thread.is_alive():
                thread.join(timeout=8)
        server.close()


if __name__ == '__main__':
    main()

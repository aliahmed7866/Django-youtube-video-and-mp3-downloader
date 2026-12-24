import fcntl
import os
import signal
from waitress import serve
from mediahub.app import create_app
from mediahub.worker import Worker
from mediahub.cast import clean_abandoned

if __name__ == '__main__':
    app = create_app()
    lock = (app.extensions['store'].root / 'service.lock').open('w')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    clean_abandoned(app.extensions["store"].root)
    worker = Worker(app.extensions['store'])
    app.extensions['worker'] = worker
    worker.start()
    editor = app.extensions['editor']
    editor.start()
    def shutdown(signum, frame):
        app.extensions['cast'].close()
        worker.stop.set()
        editor.stop.set()
        worker.thread.join(timeout=8)
        editor.thread.join(timeout=8)
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    serve(app, host='127.0.0.1', port=int(os.environ.get('MEDIAHUB_PORT', '8083')), threads=4,
          max_request_body_size=2 * 1024**3)

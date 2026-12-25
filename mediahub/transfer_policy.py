"""Concurrency, progress and bounded retries for Media Hub transfers."""
import re

SEARCH_DELAYS = (2, 4, 8)
DOWNLOAD_DELAYS = (5, 15, 45)
MAX_PARALLEL = 3
FRAGMENT_WORKERS = 4
SPEED_LIFETIME = 10


def temporary_failure(error):
    # Only classify the terminal error. A URL (including a signed query)
    # must not be able to make a permanent failure look retryable.
    message = re.sub(r'https?://\S+', '', str(error), flags=re.I).lower()
    if any(token in message for token in (
            'cancel', 'interrupted', 'drm', 'captcha', 'verification', 'sign in', 'log in',
            'login', 'account access', 'subscription', 'paywall', 'forbidden', 'access denied', 'private', 'permission', 'password',
            'rate limit', 'rate-limit', 'too many requests', 'unsupported', 'certificate',
            'ffmpeg is missing', 'free storage', 'no space', '2 gb', 'exceeded two hours',
            'budget', 'request limit', 'version mismatch', 'only supports chrome version')):
        return False
    codes = re.findall(r'\bhttp(?: ?error| status)?[ :]+([45]\d\d)\b', message)
    if codes:
        return all(code in ('408', '500', '502', '503', '504', '520', '522', '524') for code in codes)
    return isinstance(error, (TimeoutError, ConnectionError)) or any(token in message for token in (
        'timed out', 'timeout', 'temporarily unavailable', 'temporary failure', 'connection reset',
        'connection aborted', 'connection refused', 'connection broken', 'connection failed',
        'could not connect', 'unable to connect', 'connection lost', 'connection closed',
        'remote end closed', 'remote disconnected', 'broken pipe', 'incompleteread', 'incomplete read',
        'failed to establish a new connection', 'failed to resolve', 'network is unreachable',
        'network error', 'no downloader output for', 'javascript error', 'stale element reference',
        'media hub is using chromium', 'could not read the search page', 'page could not load', 'no readable results appeared',
        'source reports that its search is unavailable', 'could not start chromedriver',
        'session not created', 'browser media session could not finish', 'player session changed',
        'player controls were found, but no video appeared', 'browser found no reusable video'))

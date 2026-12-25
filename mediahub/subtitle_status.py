"""Small, URL-free subtitle summaries shared by storage and the UI."""
import json
import re
import time

from .transfer_policy import SPEED_LIFETIME


def subtitle_metadata(value):
    status = value.get('subtitle_status', 'unknown')
    if not isinstance(status, str) or status not in {'unknown', 'included', 'none', 'partial', 'unavailable'}:
        status = 'unknown'
    languages = value.get('subtitle_languages', [])
    if isinstance(languages, str):
        try:
            languages = json.loads(languages)
        except ValueError:
            languages = []
    if not isinstance(languages, list):
        languages = []
    languages = list(dict.fromkeys(lang.lower() for lang in languages[:32]
                                  if isinstance(lang, str) and re.fullmatch(r'[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}', lang)))[:8]
    count = value.get('subtitle_count', 0)
    if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= 8:
        count = 0
    if status in {'unknown', 'none', 'unavailable'}:
        count, languages = 0, []
    elif not count:
        status, languages = 'unavailable', []
    return {'subtitle_status': status, 'subtitle_languages': languages, 'subtitle_count': count}


def job_record(row):
    job = dict(row)
    if 'speed_bps' in job and job.pop('speed_at', 0) < time.time() - SPEED_LIFETIME:
        job['speed_bps'] = 0
    job.pop("auto_key", None)
    job.pop("auto_number", None)
    return {**job, **subtitle_metadata(job)}

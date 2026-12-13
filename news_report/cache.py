"""Short-lived, local cache for publisher data and model results."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from threading import Lock
from time import time


class NewsCache:
    def __init__(self, directory: Path, log):
        self.path = directory / 'candidates.sqlite3'
        self.log = log
        self.lock = Lock()
        self.ready = False
        self.disabled = False

    def _query(self, sql, params):
        with self.lock:
            if self.disabled:
                return None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
                    if not self.ready:
                        db.execute('CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, expiry INTEGER, data TEXT)')
                        db.execute('DELETE FROM cache WHERE expiry <= ?', (int(time()),))
                    row = db.execute(sql, params).fetchone()
                self.ready = True
                return row
            except (OSError, sqlite3.Error):
                self.disabled = True
                self.log('임시 저장소를 열 수 없어 이번 검색은 저장 없이 계속합니다.')

    @staticmethod
    def key(*parts):
        return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()

    def get(self, key):
        row = self._query('SELECT data FROM cache WHERE key=? AND expiry>?', (key, int(time())))
        if row:
            try:
                return json.loads(row[0])
            except (ValueError, TypeError):
                return None

    def put(self, key, value, seconds):
        self._query('INSERT OR REPLACE INTO cache VALUES (?, ?, ?)',
                    (key, int(time()) + seconds, json.dumps(value, ensure_ascii=False)))

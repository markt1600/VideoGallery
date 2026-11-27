"""Local, transactional library storage."""
import os
import sqlite3
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = Path(os.environ.get('LOCAL_REEL_DATA', BASE / 'data')).resolve()
DATA.mkdir(parents=True, exist_ok=True)
(DATA / 'faces').mkdir(exist_ok=True)
(DATA / 'thumbs').mkdir(exist_ok=True)


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def connect():
    db = sqlite3.connect(DATA / 'library.sqlite3', timeout=60, factory=ClosingConnection)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA busy_timeout=60000')
    return db


def init():
    with connect() as db:
        db.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS folders(id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL);
        CREATE TABLE IF NOT EXISTS videos(
          id INTEGER PRIMARY KEY, folder_id INTEGER REFERENCES folders(id), path TEXT UNIQUE,
          title TEXT, size INTEGER, mtime REAL, added TEXT DEFAULT CURRENT_TIMESTAMP,
          duration REAL DEFAULT 0, rating INTEGER DEFAULT 0 CHECK(rating IN (-1,0,1)),
          categories TEXT DEFAULT '', status TEXT DEFAULT 'queued', checkpoint REAL DEFAULT 0,
          error TEXT DEFAULT '', gpu INTEGER, interval REAL DEFAULT 3);
        CREATE TABLE IF NOT EXISTS people(id INTEGER PRIMARY KEY, name TEXT DEFAULT '',
          embedding BLOB NOT NULL, quality REAL, portrait INTEGER);
        CREATE TABLE IF NOT EXISTS faces(id INTEGER PRIMARY KEY, video_id INTEGER REFERENCES videos(id) ON DELETE CASCADE,
          person_id INTEGER REFERENCES people(id), timestamp REAL, ordinal INTEGER, quality REAL,
          embedding BLOB NOT NULL, image TEXT, UNIQUE(video_id,timestamp,ordinal));
        CREATE INDEX IF NOT EXISTS face_person ON faces(person_id,video_id);
        CREATE INDEX IF NOT EXISTS face_video ON faces(video_id,timestamp);
        CREATE TABLE IF NOT EXISTS playlists(id INTEGER PRIMARY KEY, name TEXT NOT NULL,
          created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS playlist_items(
          playlist_id INTEGER REFERENCES playlists(id) ON DELETE CASCADE,
          video_id INTEGER REFERENCES videos(id) ON DELETE CASCADE,
          position INTEGER NOT NULL, PRIMARY KEY(playlist_id,video_id));
        CREATE INDEX IF NOT EXISTS playlist_order ON playlist_items(playlist_id,position);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT);
        INSERT OR IGNORE INTO settings VALUES('paused','0');
        INSERT OR IGNORE INTO settings VALUES('interval','3');
        INSERT OR IGNORE INTO settings VALUES('upscale_paused','0');
        CREATE TABLE IF NOT EXISTS upscale_jobs(
          id INTEGER PRIMARY KEY, video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
          status TEXT NOT NULL DEFAULT 'queued', output_path TEXT NOT NULL,
          source_size INTEGER NOT NULL, source_mtime_ns INTEGER NOT NULL,
          progress REAL DEFAULT 0, message TEXT DEFAULT '', error TEXT DEFAULT '',
          gpu INTEGER, output_video_id INTEGER REFERENCES videos(id) ON DELETE SET NULL,
          created TEXT DEFAULT CURRENT_TIMESTAMP, updated TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE UNIQUE INDEX IF NOT EXISTS upscale_active ON upscale_jobs(video_id)
          WHERE status IN ('queued','running','paused');
        ''')
        columns = {row[1] for row in db.execute('PRAGMA table_info(videos)')}
        if 'is_upscaled' not in columns:
            db.execute('ALTER TABLE videos ADD COLUMN is_upscaled INTEGER NOT NULL DEFAULT 0')
        if 'source_video_id' not in columns:
            db.execute('ALTER TABLE videos ADD COLUMN source_video_id INTEGER REFERENCES videos(id) ON DELETE SET NULL')


def setting(key, default=None):
    with connect() as db:
        row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    return row[0] if row else default


def set_setting(key, value):
    with connect() as db:
        db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, str(value)))

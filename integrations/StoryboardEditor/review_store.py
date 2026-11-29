"""Isolated, transactional storage for StoryboardEditor review copies."""

from contextlib import closing, contextmanager
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISDIR, S_ISREG
from uuid import uuid4

from PIL import Image, ImageOps

MAX_CELLS = 36
MAX_PHOTO_BYTES = 8 * 1024 * 1024
MAX_PHOTO_PIXELS = 16_000_000
MAX_PREVIEW_EDGE = 2048
REVIEW_ID = re.compile(r'[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}')


class ReviewChanged(Exception):
    pass


def require_id(value):
    if not isinstance(value, str) or not REVIEW_ID.fullmatch(value):
        raise ValueError('分鏡 ID 格式不符。')
    return value


def encode_preview(image):
    if image.width * image.height > MAX_PHOTO_PIXELS:
        raise ValueError('圖片尺寸超出限制。')
    image = ImageOps.exif_transpose(image).convert('RGB')
    image.thumbnail((MAX_PREVIEW_EDGE, MAX_PREVIEW_EDGE), Image.Resampling.LANCZOS)
    output = BytesIO()
    image.save(output, 'PNG')
    return output.getvalue()


def read_preview(body, formats=('PNG', 'JPEG', 'WEBP', 'GIF', 'BMP')):
    if not body or len(body) > MAX_PHOTO_BYTES:
        raise ValueError('圖片大小超出限制。')
    with Image.open(BytesIO(body), formats=formats) as image:
        if getattr(image, 'is_animated', False):
            raise ValueError('請使用靜態圖片。')
        return encode_preview(image)


def check_local_path(path, *, directory):
    entry = path.lstat()
    expected = S_ISDIR if directory else S_ISREG
    if (not expected(entry.st_mode)
            or getattr(entry, 'st_file_attributes', 0) & FILE_ATTRIBUTE_REPARSE_POINT
            or not directory and entry.st_nlink != 1):
        raise OSError('不安全的分鏡資料庫位置。')


def prepare_store_path(root):
    # ComfyUI's system user directory is unavailable through its public user-file API.
    root = Path(root).absolute()
    for parent in reversed(root.parents):
        check_local_path(parent, directory=True)
    root.mkdir(exist_ok=True)
    check_local_path(root, directory=True)
    return root / 'reviews.sqlite3'


class ReviewStore:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def connect(self, *, write=False):
        # Refuse file indirections at the database and SQLite journal locations.
        for path in (self.path, self.path.with_name(self.path.name + '-journal'),
                     self.path.with_name(self.path.name + '-wal'), self.path.with_name(self.path.name + '-shm')):
            try:
                check_local_path(path, directory=False)
            except FileNotFoundError:
                pass
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('''CREATE TABLE IF NOT EXISTS reviews (
                          id TEXT PRIMARY KEY, revision INTEGER NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS cells (
                          id TEXT PRIMARY KEY, review_id TEXT NOT NULL REFERENCES reviews(id),
                          position INTEGER NOT NULL, png BLOB NOT NULL, source TEXT NOT NULL)''')
            db.execute('CREATE INDEX IF NOT EXISTS cell_order ON cells (review_id, position)')
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db

    def create(self, photos, sources=None):
        review = uuid4().hex
        with self.connect(write=True) as db:
            db.execute('INSERT INTO reviews (id, revision) VALUES (?, 0)', (review,))
            for index, png in enumerate(photos):
                if index >= MAX_CELLS:
                    raise ValueError('每份審片最多 36 張。')
                self.insert(db, review, index, png, sources[index] if sources is not None else None)
            return self.read_snapshot(db, review)

    @staticmethod
    def insert(db, review, position, png, source=None):
        db.execute('INSERT INTO cells (id, review_id, position, png, source) VALUES (?, ?, ?, ?, ?)',
                   (uuid4().hex, review, position, png, json.dumps(source or {})))

    @staticmethod
    def revision(db, review):
        row = db.execute('SELECT revision FROM reviews WHERE id=?', (review,)).fetchone()
        if row is None:
            raise KeyError('找不到這份分鏡。')
        return row[0]

    def read_snapshot(self, db, review):
        revision = self.revision(db, review)
        cells = db.execute('SELECT id, source FROM cells WHERE review_id=? ORDER BY position', (review,))
        return {'review_id': review, 'revision': revision,
                'grid_images': [{'cell_id': cell, **json.loads(source)} for cell, source in cells]}

    def snapshot(self, review):
        with self.connect() as db:
            return self.read_snapshot(db, require_id(review))

    def cell(self, review, cell):
        with self.connect() as db:
            row = db.execute('SELECT png FROM cells WHERE review_id=? AND id=?',
                             (require_id(review), require_id(cell))).fetchone()
            if row is None:
                raise KeyError('找不到這張分鏡。')
            return row[0]

    def photos(self, review, limit):
        with self.connect() as db:
            self.revision(db, require_id(review))
            rows = db.execute('SELECT png, source FROM cells WHERE review_id=? ORDER BY position LIMIT ?',
                              (review, limit))
            return [(png, json.loads(source).get('shot')) for png, source in rows]

    def updated(self, db, review):
        db.execute('UPDATE reviews SET revision=revision+1 WHERE id=?', (review,))
        return self.read_snapshot(db, review)

    def delete(self, review, cell):
        require_id(review)
        require_id(cell)
        with self.connect(write=True) as db:
            removed = db.execute('DELETE FROM cells WHERE review_id=? AND id=?', (review, cell))
            if removed.rowcount != 1:
                raise KeyError('找不到這張分鏡。')
            return self.updated(db, review)

    def clear(self, review, expected_revision):
        require_id(review)
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError('分鏡版本格式不符。')
        with self.connect(write=True) as db:
            if self.revision(db, review) != expected_revision:
                raise ReviewChanged('這份審片已更新，請重新開啟再清空。')
            db.execute('DELETE FROM cells WHERE review_id=?', (review,))
            return self.updated(db, review)

    def upload(self, review, mode, target, png):
        if mode not in ('replace', 'insert_before', 'insert_after'):
            raise ValueError('分鏡編輯方式不符。')
        require_id(review)
        require_id(target)
        with self.connect(write=True) as db:
            row = db.execute('SELECT position, source FROM cells WHERE review_id=? AND id=?',
                             (review, target)).fetchone()
            if row is None:
                raise KeyError('找不到這張分鏡。')
            position, source = row
            new_source = None
            if mode == 'replace':
                shot = json.loads(source).get('shot')
                if shot is not None:
                    new_source = {'shot': shot}
                db.execute('DELETE FROM cells WHERE review_id=? AND id=?', (review, target))
            else:
                if db.execute('SELECT count(*) FROM cells WHERE review_id=?', (review,)).fetchone()[0] >= MAX_CELLS:
                    raise ValueError('每份審片最多 36 張。')
                position += mode == 'insert_after'
                db.execute('UPDATE cells SET position=position+1 WHERE review_id=? AND position>=?', (review, position))
            self.insert(db, review, position, png, new_source)
            return self.updated(db, review)

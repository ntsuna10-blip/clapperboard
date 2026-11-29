"""Read a bounded LS4 storyboard archive without extracting files."""

from hashlib import sha256
from io import BytesIO
import json
import re
from uuid import UUID
from zipfile import ZIP_STORED, ZipFile

from .review_store import MAX_CELLS, MAX_PHOTO_BYTES, read_preview

MANIFEST = 'storyboard.json'
MAX_BUNDLE_BYTES = 96 * 1024 * 1024
DIGEST = re.compile(r'[a-f0-9]{64}')


def digest(value):
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ValueError('分鏡包雜湊格式不符。')
    return value


def operation_id(value):
    if not isinstance(value, str):
        raise ValueError('分鏡包原操作 ID 格式不符。')
    parsed = UUID(value)
    if parsed.version != 4 or str(parsed) != value:
        raise ValueError('分鏡包原操作 ID 格式不符。')
    return value


def import_bundle(store, body):
    if len(body) > MAX_BUNDLE_BYTES:
        raise ValueError('分鏡包超過 96 MiB。')
    with ZipFile(BytesIO(body)) as archive:
        entries = archive.infolist()
        names = {item.filename for item in entries}
        if (not 2 <= len(entries) <= MAX_CELLS + 1 or len(names) != len(entries) or MANIFEST not in names
                or any(item.compress_type != ZIP_STORED or item.flag_bits & 1 for item in entries)
                or archive.getinfo(MANIFEST).file_size > 24_000):
            raise ValueError('LS4 分鏡包格式不符。')
        manifest = json.loads(archive.read(MANIFEST).decode('utf-8'))
        if not isinstance(manifest, dict) or manifest.get('format') != 'ls4-storyboard-v1':
            raise ValueError('請選擇 LS4 分鏡審片包。')
        source = digest(manifest.get('source_sha256'))
        frames = manifest.get('frames')
        if not isinstance(frames, list) or len(frames) != len(entries) - 1:
            raise ValueError('分鏡清單與圖片數量不符。')

        previous = 0
        sources, ordered_files, operations = [], [], set()
        for frame in frames:
            shot = frame.get('shot') if isinstance(frame, dict) else None
            if type(shot) is not int or not previous < shot <= 99:
                raise ValueError('分鏡鏡號須依序且唯一。')
            previous = shot
            name = f'shot-{shot:02}.png'
            if name not in names or not 0 < archive.getinfo(name).file_size <= MAX_PHOTO_BYTES:
                raise ValueError('分鏡圖片缺少或超出限制。')
            ordered_files.append(name)
            operation = operation_id(frame.get('image_operation_id'))
            if operation in operations:
                raise ValueError('分鏡包含有重複的原操作 ID。')
            operations.add(operation)
            metadata = {
                'shot': shot, 'image_operation_id': operation,
                'png_sha256': digest(frame.get('png_sha256')), 'source_sha256': source,
                'receipt_sha256': digest(frame.get('receipt_sha256')),
            }
            if 'operation_id' in frame:
                metadata['operation_id'] = operation_id(frame['operation_id'])
            if 'graph_sha256' in frame:
                metadata['graph_sha256'] = digest(frame['graph_sha256'])
            sources.append(metadata)

        def photos():
            for name, metadata in zip(ordered_files, sources, strict=True):
                png = archive.read(name)
                if sha256(png).hexdigest() != metadata['png_sha256']:
                    raise ValueError('分鏡圖片與原收據不符。')
                yield read_preview(png, ('PNG',))

        return store.create(photos(), sources)

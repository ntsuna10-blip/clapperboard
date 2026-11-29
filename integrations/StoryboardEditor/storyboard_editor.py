"""StoryboardEditor with isolated reviews and an LS4 review-bundle entry point."""

from datetime import datetime
from functools import wraps
from io import BytesIO
from itertools import chain, islice
import json
import logging
import sqlite3
from urllib.parse import quote, urlsplit
from zipfile import BadZipFile

from aiohttp import web
import folder_paths
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps
from server import PromptServer

from .review_bundle import MAX_BUNDLE_BYTES, import_bundle
from .review_store import (MAX_CELLS, MAX_PHOTO_BYTES, ReviewChanged, ReviewStore, encode_preview, prepare_store_path,
                           read_preview)

LOCAL_HEADERS = {'Cache-Control': 'no-store', 'Cross-Origin-Resource-Policy': 'same-origin',
                 'X-Content-Type-Options': 'nosniff'}


def store():
    return ReviewStore(prepare_store_path(folder_paths.get_system_user_directory('ls4_storyboard')))


class StoryboardEditor:
    @classmethod
    def INPUT_TYPES(cls):
        return {'optional': {
            'images': ('IMAGE',),
            'filename_prefix': ('STRING', {'default': 'StoryboardEditor/grid', 'multiline': False}),
            'grid_count': (['1', '4', '9', '16', '25', '36'], {'default': '9'}),
            'border_width': ('INT', {'default': 8, 'min': 0, 'max': 20}),
            'border_rgb': ('STRING', {'default': '211,211,211', 'multiline': False}),
            'cell_size': ('INT', {'default': 512, 'min': 64, 'max': 1024, 'step': 64}),
            'center_crop': ('BOOLEAN', {'default': True}),
            'show_label': ('BOOLEAN', {'default': True}),
            'auto_expand_grid': ('BOOLEAN', {'default': True}),
        }}

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float('NaN')

    RETURN_TYPES = ()
    RETURN_NAMES = ()
    INPUT_IS_LIST = True
    FUNCTION = 'preview_with_grid'
    OUTPUT_NODE = True
    CATEGORY = 'image/storyboard'

    def preview_with_grid(self, images=None, **settings):
        def photos():
            for tensor in islice(chain.from_iterable(images or ()), MAX_CELLS):
                array = (255.0 * tensor.cpu().numpy()).clip(0, 255).astype(np.uint8)
                yield encode_preview(Image.fromarray(array))

        result = store().create(photos())
        return {'ui': {'review_id': [result['review_id']], 'revision': [result['revision']],
                       'grid_images': result['grid_images']}, 'result': ()}


def json_response(payload, *, status=200):
    return web.json_response(payload, status=status, headers=LOCAL_HEADERS)


def local_endpoint(handler):
    @wraps(handler)
    async def run(request):
        origin = request.headers.get('Origin')
        try:
            host = urlsplit(f'//{request.host}').hostname
        except ValueError:
            host = None
        expected = f'{request.scheme}://{request.host}'
        if (host not in ('localhost', '127.0.0.1', '::1')
                or request.remote not in ('127.0.0.1', '::1', '::ffff:127.0.0.1')
                or request.method == 'POST' and origin != expected
                or origin is not None and origin != expected
                or request.headers.get('Sec-Fetch-Site') not in (None, 'same-origin', 'none')):
            return json_response({'error': '請從同一個本機 ComfyUI 頁面操作。'}, status=403)
        try:
            return await handler(request)
        except KeyError as error:
            return json_response({'error': error.args[0]}, status=404)
        except ReviewChanged as error:
            return json_response({'error': str(error)}, status=409)
        except (ValueError, TypeError, SyntaxError, RecursionError, BadZipFile, Image.DecompressionBombError,
                Image.UnidentifiedImageError) as error:
            logging.info('StoryboardEditor rejected request: %s', type(error).__name__)
            return json_response({'error': '請核對分鏡 ID、圖片或匯出設定。'}, status=422)
        except (OSError, sqlite3.Error):
            logging.exception('StoryboardEditor storage or image error')
            return json_response({'error': '無法讀寫審片副本。'}, status=500)
    return run


async def bounded_body(request, maximum):
    if request.content_length is not None and request.content_length > maximum:
        raise web.HTTPRequestEntityTooLarge(max_size=maximum, actual_size=request.content_length)
    body = bytearray()
    async for chunk in request.content.iter_chunked(65536):
        body.extend(chunk)
        if len(body) > maximum:
            raise web.HTTPRequestEntityTooLarge(max_size=maximum, actual_size=len(body))
    return body


async def request_object(request):
    if request.content_type != 'application/json':
        raise ValueError('JSON required')
    body = json.loads((await bounded_body(request, 4096)).decode('utf-8'))
    if not isinstance(body, dict):
        raise ValueError('Object required')
    return body


routes = PromptServer.instance.routes


@routes.get('/storyboard_editor/list_images')
@local_endpoint
async def list_images(request):
    return json_response(store().snapshot(request.query.get('review_id')))


@routes.get('/storyboard_editor/cell/{review_id}/{cell_id}')
@local_endpoint
async def get_cell(request):
    png = store().cell(request.match_info['review_id'], request.match_info['cell_id'])
    return web.Response(body=png, content_type='image/png', headers=LOCAL_HEADERS)


@routes.post('/storyboard_editor/delete_image')
@local_endpoint
async def delete_image(request):
    body = await request_object(request)
    return json_response(store().delete(body.get('review_id'), body.get('cell_id')))


@routes.post('/storyboard_editor/clear_all')
@local_endpoint
async def clear_all(request):
    body = await request_object(request)
    return json_response(store().clear(body.get('review_id'), body.get('revision')))


@routes.post('/storyboard_editor/upload_image')
@local_endpoint
async def upload_image(request):
    png = read_preview(await bounded_body(request, MAX_PHOTO_BYTES))
    return json_response(store().upload(request.query.get('review_id'), request.query.get('mode'),
                                        request.query.get('target'), png))


@routes.post('/storyboard_editor/import_bundle')
@local_endpoint
async def receive_bundle(request):
    return json_response(import_bundle(store(), await bounded_body(request, MAX_BUNDLE_BYTES)))


def bounded_int(params, key, default, lower, upper):
    value = params.get(key, default)
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError('分鏡匯出參數不符。')
    return value


def draw_label(canvas, at, label, size):
    font = ImageFont.load_default(size=max(11, size // 16))
    draw = ImageDraw.Draw(canvas)
    x, y = at
    width = int(draw.textlength(label, font=font)) + 10
    height = max(18, size // 16 + 8)
    draw.rounded_rectangle((x - width, y - height, x, y), radius=4, fill=(45, 45, 45))
    draw.text((x - 5, y - height // 2), label, font=font, fill='white', anchor='rm')


@routes.post('/storyboard_editor/save_grid')
@local_endpoint
async def save_grid(request):
    body = await request_object(request)
    params = body.get('params', {})
    if not isinstance(params, dict):
        raise ValueError('分鏡設定格式不符。')
    cols = bounded_int(params, 'columns', 3, 1, 6)
    size = bounded_int(params, 'cell_size', 512, 64, 1024)
    border = bounded_int(params, 'border_width', 8, 0, 20)
    color = params.get('border_color', [211, 211, 211])
    if not isinstance(color, list) or len(color) != 3 or any(type(c) is not int or not 0 <= c <= 255 for c in color):
        raise ValueError('分鏡邊框顏色不符。')
    photos = store().photos(body.get('review_id'), cols * cols)
    if not photos:
        return json_response({'error': '這份審片尚無分鏡。'}, status=422)

    width = cols * size + (cols + 1) * border
    canvas = Image.new('RGB', (width, width), tuple(color))
    for index, (png, shot) in enumerate(photos):
        row, column = divmod(index, cols)
        x = border + column * (size + border)
        y = border + row * (size + border)
        with Image.open(BytesIO(png)) as image:
            if params.get('center_crop', True):
                panel = ImageOps.fit(image, (size, size), Image.Resampling.LANCZOS)
            else:
                panel = image.resize((size, size), Image.Resampling.LANCZOS)
            canvas.paste(panel, (x, y))
        if params.get('show_label', True):
            draw_label(canvas, (x + size - 4, y + size - 4), str(shot or index + 1), size)
    buffer = BytesIO()
    canvas.save(buffer, 'PNG')
    prefix = str(body.get('filename_prefix') or 'grid').replace('\\', '/').rsplit('/', 1)[-1][:64]
    prefix = ''.join(c for c in prefix if c.isalnum() or c in '-_ ') or 'grid'
    filename = f'{prefix}_{cols}x{cols}_{datetime.now():%Y%m%d_%H%M%S}.png'
    return web.Response(body=buffer.getvalue(), content_type='image/png',
                        headers={**LOCAL_HEADERS, 'Content-Disposition': f"attachment; filename*=UTF-8''{quote(filename)}"})

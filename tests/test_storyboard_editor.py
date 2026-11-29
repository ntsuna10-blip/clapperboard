from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO
import json
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from PIL import Image
import pytest

PLUGIN = Path(__file__).resolve().parents[1] / 'integrations' / 'StoryboardEditor'
spec = spec_from_file_location('storyboard_review_store', PLUGIN / 'review_store.py')
store_module = module_from_spec(spec)
spec.loader.exec_module(store_module)
ReviewStore = store_module.ReviewStore


def png(color):
    buffer = BytesIO()
    Image.new('RGB', (64, 64), color).save(buffer, format='PNG')
    return buffer.getvalue()


def test_other_review_survives_new_run_delete_and_clear(tmp_path):
    store = ReviewStore(tmp_path / 'review.sqlite3')
    first = store.create([png('red'), png('green')])
    second = store.create([png('blue')])
    review, other = first['review_id'], second['review_id']
    first_id, remaining = (cell['cell_id'] for cell in first['grid_images'])
    other_id = second['grid_images'][0]['cell_id']
    sentinel = tmp_path / 'original.png'
    sentinel.write_bytes(png('white'))

    with pytest.raises(KeyError):
        store.delete(review, other_id)
    with pytest.raises(ValueError):
        store.delete(review, sentinel.name)
    deleted = store.delete(review, first_id)
    assert deleted['grid_images'] == [{'cell_id': remaining}]
    with pytest.raises(store_module.ReviewChanged):
        store.clear(review, first['revision'])
    assert store.snapshot(review) == deleted
    assert not store.clear(review, deleted['revision'])['grid_images']
    assert ReviewStore(store.path).snapshot(other) == second
    assert store.cell(other, other_id) == png('blue')
    assert sentinel.read_bytes() == png('white')


def test_replace_renews_cell_id_and_concurrent_inserts_keep_ordered_cells(tmp_path):
    store = ReviewStore(tmp_path / 'review.sqlite3')
    board = store.create([png('red'), png('green')])
    review = board['review_id']
    original, anchor = (cell['cell_id'] for cell in board['grid_images'])
    replaced = store.upload(review, 'replace', original, png('blue'))
    replacement = replaced['grid_images'][0]['cell_id']
    assert replacement != original
    with pytest.raises(KeyError):
        store.delete(review, original)

    with ThreadPoolExecutor(max_workers=2) as pool:
        updates = list(pool.map(lambda color: store.upload(review, 'insert_before', anchor, png(color)),
                                ('white', 'black')))
    final = store.snapshot(review)
    assert {item['revision'] for item in updates} == {2, 3}
    assert final['grid_images'][0]['cell_id'] == replacement
    assert final['grid_images'][-1]['cell_id'] == anchor
    assert len({cell['cell_id'] for cell in final['grid_images']}) == 4


def test_ls4_handoff_preserves_selected_source_bytes_and_rejects_stale_receipts(monkeypatch, tmp_path):
    from production_plan import read_first_episode
    from storyboard_handoff import StoryboardSelection, make_candidate_bundle

    source = read_first_episode()['source_sha256']
    ids = [str(uuid4()), str(uuid4())]
    contents = [png('red'), png('blue')]
    images = dict(zip(ids, contents, strict=True))
    selections = StoryboardSelection.validate_python([{'image_operation_id': item} for item in ids])
    digests = [sha256(item).hexdigest() for item in contents]
    evidence = {item: {'shot': index + 1, 'status': 'VERIFIED', 'source_sha256': source,
                       'image_operation_id': item, 'png_sha256': digests[index], 'receipt_sha256': '2' * 64}
                for index, item in enumerate(ids)}

    def read(_, args):
        operation = str(args.image_operation_id)
        return evidence[operation], images[operation]

    monkeypatch.setattr('storyboard_handoff.read_image_for_use', read)
    with ZipFile(BytesIO(make_candidate_bundle(tmp_path, list(reversed(selections))))) as archive:
        manifest = json.loads(archive.read('storyboard.json'))
        assert manifest['source_sha256'] == source
        assert [item['image_operation_id'] for item in manifest['frames']] == ids
        assert archive.read('shot-01.png') == contents[0]
        assert archive.read('shot-02.png') == contents[1]

    with pytest.raises(ValueError):
        make_candidate_bundle(tmp_path, [selections[0], selections[0]])
    evidence[ids[1]]['source_sha256'] = '9' * 64
    with pytest.raises(ValueError):
        make_candidate_bundle(tmp_path, selections)

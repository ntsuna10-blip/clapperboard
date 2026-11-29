"""Export verified LS4 shot images for local review in StoryboardEditor."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from typing import Annotated
from uuid import UUID
from zipfile import ZIP_STORED, ZipFile

from PIL import Image
from pydantic import Field, TypeAdapter

from comfy_reconcile import json_sha256
from image_node_evidence import ImageNodeEvidenceArgs, read_image_for_use
from production_plan import read_first_episode

STORYBOARD_PATH = '/api/production/first-episode/storyboard-bundle'
MAX_BUNDLE_BYTES = 96 * 1024 * 1024
MAX_MOSS_BYTES = 8 * 1024 * 1024
StoryboardSelection = TypeAdapter(Annotated[list[ImageNodeEvidenceArgs], Field(min_length=1, max_length=36)])


def pack_bundle(source_sha256, frames):
    selected, operations = {}, set()
    total = 0
    for metadata, body in frames:
        shot, operation = metadata['shot'], metadata['image_operation_id']
        if shot in selected or operation in operations or len(selected) == 36:
            raise ValueError('每個鏡號只能匯出一張已核對首圖。')
        total += len(body)
        if total > MAX_BUNDLE_BYTES - 32_768:
            raise ValueError('分鏡包超過 96 MiB，請減少選取張數。')
        operations.add(operation)
        selected[shot] = metadata, body

    if not selected:
        raise ValueError('請選擇至少一張已核對首圖。')
    manifest = {'format': 'ls4-storyboard-v1', 'source_sha256': source_sha256, 'frames': []}
    output = BytesIO()
    with ZipFile(output, 'w', ZIP_STORED) as archive:
        for shot, (metadata, body) in sorted(selected.items()):
            archive.writestr(f'shot-{shot:02}.png', body)
            manifest['frames'].append(metadata)
        archive.writestr('storyboard.json', json.dumps(manifest, ensure_ascii=False, indent=2))
    return output.getvalue()


def make_candidate_bundle(data_dir, candidates):
    episode = read_first_episode()
    source = episode['source_sha256']
    shots = {item['number'] for item in episode['plan']['shots']}

    def frames():
        for selection in candidates:
            evidence, body = read_image_for_use(data_dir, selection)
            if (evidence['status'] != 'VERIFIED' or evidence.get('source_sha256') != source
                    or evidence.get('shot') not in shots or body is None):
                raise ValueError('只可匯出同一版首集、已核對原收據的逐鏡首圖。')
            fields = ('shot', 'image_operation_id', 'png_sha256', 'receipt_sha256', 'graph_sha256', 'operation_id')
            yield {key: evidence[key] for key in fields if key in evidence}, body

    return pack_bundle(source, frames())


def make_moss_bundle(story, run_path):
    """Read the standalone MOSS still receipts without contacting the generator."""
    source = sha256(story.model_dump_json().encode()).hexdigest()

    def frames():
        for shot in story.shots:
            folder = run_path / 'stills' / f'shot-{shot.number:02}'
            plan = json.loads((folder / 'plan.json').read_bytes())
            receipt_bytes = (folder / 'verified.json').read_bytes()
            receipt = json.loads(receipt_bytes)
            operation = UUID(receipt['operation_id'])
            operation_id = str(operation)
            graph = plan['graph']
            graph_digest = json_sha256(graph)
            if (operation.version != 4 or receipt['operation_id'] != operation_id or receipt['status'] != 'DECODED'
                    or receipt['shot'] != shot.number or plan['shot'] != shot.number
                    or plan['operation_id'] != operation_id or plan['plan_sha256'] != source
                    or receipt['graph_sha256'] != graph_digest or plan['graph_sha256'] != graph_digest
                    or graph['9']['class_type'] != 'SaveImage'
                    or graph['9']['inputs']['filename_prefix'] != f'ls4-last-day-{operation_id}'):
                raise ValueError(f'第 {shot.number} 鏡首圖的原計畫或收據無法核對。')
            with (folder / 'image.png').open('rb') as image_file:
                body = image_file.read(MAX_MOSS_BYTES + 1)
            if not 0 < len(body) <= MAX_MOSS_BYTES or sha256(body).hexdigest() != receipt['sha256']:
                raise ValueError(f'第 {shot.number} 鏡首圖雜湊不符。')
            with Image.open(BytesIO(body), formats=('PNG',)) as image:
                if (image.size != (720, 1280) or list(image.size) != receipt['size']
                        or getattr(image, 'is_animated', False)
                        or json.loads(image.info['ls4_operation_id']) != operation_id):
                    raise ValueError(f'第 {shot.number} 鏡首圖與原操作不符。')
                image.load()
            yield {'shot': shot.number, 'image_operation_id': operation_id, 'png_sha256': receipt['sha256'],
                   'receipt_sha256': sha256(receipt_bytes).hexdigest(), 'graph_sha256': graph_digest}, body

    return pack_bundle(source, frames())


def main():
    parser = argparse.ArgumentParser(description='從《這次，換我轉》的鎖定首圖收據匯出本機分鏡包。')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    from production.comedy_run import RUN, frozen_story

    try:
        bundle = make_moss_bundle(frozen_story(), RUN)
        with args.output.open('xb') as output:
            output.write(bundle)
    except (OSError, ValueError, KeyError, TypeError, SyntaxError) as error:
        parser.error(str(error))
    print(args.output.resolve())


if __name__ == '__main__':
    main()

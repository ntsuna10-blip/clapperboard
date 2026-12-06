import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import visual
from clapperboard.produce import sha256


class OperationalKnowledgeTests(unittest.TestCase):
    def test_symbol_pins_ignore_unrelated_changes(self):
        from clapperboard import operational_knowledge as knowledge

        one = b'def tool():\n    return 1\n\ndef other():\n    return "old"\n'
        unrelated = one.replace(b'old', b'new')
        affected = one.replace(b'return 1', b'return 2')
        self.assertEqual(knowledge.fingerprint(one, ['tool']), knowledge.fingerprint(unrelated, ['tool']))
        self.assertNotEqual(knowledge.fingerprint(one, ['tool']), knowledge.fingerprint(affected, ['tool']))

    def test_symbol_fingerprint_has_a_stable_structure(self):
        from clapperboard import operational_knowledge as knowledge

        source = ("def tool(arg, /):\n"
                  "    from pathlib import Path\n"
                  "    return (f'{Path(arg)}', '甲𮯰', b'ab', 1j, ...)\n").encode('utf-8')
        pin = knowledge.fingerprint(source, ['tool'])
        self.assertEqual(pin, '0a4c37413661c38dd9561793f95fcb27b56d54af95650fc2d84e725164fd13e7')
        self.assertEqual(knowledge.fingerprint(source.replace(b'    from', b'    # comment\r\n    from'),
                                               ['tool']), pin)
        self.assertNotEqual(knowledge.fingerprint(source.replace(b'1j', b'2j'), ['tool']), pin)

    def test_implementation_drift_stays_stale_for_context(self):
        from clapperboard import operational_knowledge as knowledge

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            module = root / 'tool.py'
            historical = b'def tool():\n    return 1\n'
            module.write_bytes(historical)
            source = {'kind': 'implementation', 'path': module.name, 'symbols': ['tool'],
                      'fingerprint': knowledge.IMPLEMENTATION_FINGERPRINT,
                      'sha256': knowledge.fingerprint(historical, ['tool'])}
            row = knowledge.record('capability', 'tool', 'Use the audited tool.', sources=[source],
                                   tasks=['revise'], level='TOOL_VERIFIED')
            index = root / 'records.jsonl'
            index.write_text(visual.stable_json(row), encoding='utf-8')
            with patch.object(knowledge, 'INDEX', index), patch.object(knowledge, 'evidence_roots', return_value=(root,)):
                self.assertEqual(knowledge.verify(row)['status'], 'OK')
                self.assertEqual(len(list(knowledge.context_entries('revise', 'audited tool'))), 1)
                legacy_source = {key: value for key, value in source.items() if key != 'fingerprint'}
                self.assertEqual(knowledge.verify({**row, 'sources': [legacy_source]})['status'], 'STALE')
                module.write_bytes(historical.replace(b'return 1', b'return 2'))
                self.assertEqual(knowledge.verify(row)['status'], 'STALE')
                self.assertEqual(list(knowledge.context_entries('revise', 'audited tool')), [])

    def test_context_carries_verified_knowledge_without_executing_repairs(self):
        from clapperboard import context_refs, operational_knowledge as knowledge

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proof = root / 'proof.json'
            proof.write_text('{}')
            row = knowledge.record('repair', 'read-only-fixture', 'Keep the adopted camera.',
                                   tags=['revise'], tasks=['revise'], sources=[{
                                       'kind': 'file', 'path': proof.name, 'sha256': sha256(proof)
                                   }])
            index = root / 'records.jsonl'
            index.write_text(visual.stable_json(row), encoding='utf-8')
            with patch.object(knowledge, 'INDEX', index), patch.object(knowledge, 'evidence_roots', return_value=(root,)):
                self.assertTrue(list(knowledge.context_entries('revise', 'camera'))[0]['ref'].startswith(row['id'] + '@'))
                self.assertEqual(context_refs.resolve(row['id'])['status'], 'OK')
                proof.write_text('{"changed":1}')
                self.assertEqual(context_refs.resolve(row['id'])['status'], 'STALE')
                self.assertEqual(list(knowledge.context_entries('revise', 'camera')), [])

    def test_context_rejects_replacement_text_even_with_a_matching_hash(self):
        from clapperboard import operational_knowledge as knowledge

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proof = root / 'proof.json'
            proof.write_text('{}', encoding='utf-8')
            sources = [{'kind': 'file', 'path': proof.name, 'sha256': sha256(proof)}]
            index = root / 'records.jsonl'
            with patch.object(knowledge, 'INDEX', index), patch.object(knowledge, 'evidence_roots', return_value=(root,)):
                for fields in (
                    {'conclusion': '??? PNG ???'},
                    {'conditions': '720p ??? FFmpeg'},
                    {'tags': ['??']},
                    {'configuration': {'basis': '已驗證�'}},
                ):
                    with self.subTest(fields=fields):
                        conclusion = fields.get('conclusion', '保留已採納的攝影機？')
                        metadata = {key: value for key, value in fields.items() if key != 'conclusion'}
                        row = knowledge.record('capability', 'encoding-fixture', conclusion, sources=sources,
                                               level='TOOL_VERIFIED', tasks=['revise'], **metadata)
                        index.write_text(visual.stable_json(row), encoding='utf-8')
                        checked = knowledge.verify(row)
                        self.assertEqual(checked['status'], 'STALE')
                        self.assertEqual(checked['stale_sources'], [{'kind': 'record-encoding', 'id': row['id']}])
                        self.assertEqual(list(knowledge.context_entries('revise', 'PNG camera')), [])

                row = knowledge.record('capability', 'encoding-fixture', 'PNG 可讀嗎?',
                                       sources=sources, level='TOOL_VERIFIED', tasks=['revise'])
                index.write_text(visual.stable_json(row), encoding='utf-8')
                entries = list(knowledge.context_entries('revise', 'PNG'))
                self.assertEqual([entry['conclusion'] for entry in entries], [row['prompt']])

    def test_prompt_fingerprint_preserves_unicode_without_interpreter_normalization(self):
        from clapperboard import operational_knowledge as knowledge

        row = knowledge.record('repair', 'unicode-fixture', '雨中車站的光線 𮯰？',
                               sources=[{'kind': 'commit', 'commit': '0' * 40}])
        self.assertEqual(row['prompt_fingerprint'], knowledge.PROMPT_FINGERPRINT)
        self.assertEqual(row['sha256'], '54afe5b3c5bd000373e77abef73ba013de78d0a0e705bc20303fa21e3a4fd7e1')
        with patch.object(knowledge, '_verify_source', return_value=True):
            self.assertEqual(knowledge.verify(row)['status'], 'OK')
            self.assertEqual(knowledge.verify({**row, 'prompt': '雨中車站的光線？'})['status'], 'STALE')

    def test_checked_in_records_preserve_exact_recovered_text_and_prompt_hashes(self):
        from clapperboard import operational_knowledge as knowledge

        rows = {row["id"]: row for row in visual.read_records(knowledge.INDEX)}
        # Recovered verbatim from the original three writes, corroborated against their Git blobs.
        expected = {
            "capability:basalt-structured": {
                ("conditions",): "8192 context，kv-resident 20480，單插槽，prompt-cache 0，嚴格 JSON。",
                ("configuration", "weight_digest_basis"): "預期供應鏈 SHA；本輪未重算模型檔。",
                ("limitations",): "舊動態配置會間歇拒絕 KV backing；底層 CUDA 條件未暴露。這批測試涵蓋雙圖與有既有基線的計畫修訂。",
                ("prompt",): "本機 Basalt 預先配置單一完整 KV 插槽後，同一程序完成 10 次影像判讀與 5 次 scene-plan 修訂。",
            },
            "capability:mesh-finish": {
                ("limitations",): "Klein 圖沒有校準相機。估算正交視角的 TripoSG 投影僅覆蓋 42.4% 的 UV 表面，未覆蓋區以洋紅標示。",
            },
            "capability:motion-graphic": {
                ("conditions",): "紅燈籠 v2；640×360、24 fps、120 幀；CPU FFmpeg；單張使用者提供的 PNG，單一半開幀區間。未主張導演採納。",
                ("prompt",): "以 SHA-256 固定的透明 PNG 依動態圖形幀區間合成淡入淡出，保持畫面與音訊鎖定時長。",
                ("tags", 3): "動態圖形",
                ("tags", 4): "圖版",
            },
        }
        for ref, fields in expected.items():
            row = rows[ref]
            for path, original in fields.items():
                with self.subTest(ref=ref, path=path):
                    value = row
                    for part in path:
                        value = value[part]
                    self.assertEqual(value, original)
            with self.subTest(ref=ref, pin="prompt"):
                self.assertEqual(row["sha256"], knowledge._prompt_hash(row["prompt"], row["negative"]))

    def test_staleness_is_local_to_the_affected_evidence(self):
        from clapperboard import operational_knowledge as knowledge

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            left, right = root / 'left.json', root / 'right.json'
            left.write_text('{}')
            right.write_text('{}')
            rows = [knowledge.record('capability', name, 'Fixture', sources=[{
                'kind': 'file', 'path': path.name, 'sha256': sha256(path)
            }], level='TOOL_VERIFIED') for name, path in [('left', left), ('right', right)]]
            with patch.object(knowledge, 'evidence_roots', return_value=(root,)):
                self.assertEqual([knowledge.verify(row)['status'] for row in rows], ['OK', 'OK'])
                left.write_text('{"changed":true}')
                self.assertEqual([knowledge.verify(row)['status'] for row in rows], ['STALE', 'OK'])

    def test_repair_registration_reuses_bm25_format_and_exact_commit(self):
        from clapperboard import operational_knowledge as knowledge

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            evidence = root / 'proof.json'
            evidence.write_text('{}')
            index = root / 'records.jsonl'
            with patch.object(knowledge, 'INDEX', index), patch.object(knowledge, 'evidence_roots', return_value=(root,)):
                args = dict(commit='4488796', symptom='Windows PID check stops a live process', cause='UNKNOWN',
                            evidence=[evidence], conditions='Windows only')
                one = knowledge.add_repair(**args)
                self.assertEqual(one, knowledge.add_repair(**args))
                migrated = one | {'legacy_prompt_pin': {'sha256': '0' * 64, 'unidata_version': '16.0.0'}}
                index.write_text(visual.stable_json(migrated), encoding='utf-8')
                self.assertEqual(migrated, knowledge.add_repair(**args))
                self.assertEqual(len(visual.read_records(index)), 1)
                self.assertEqual(knowledge.find_repairs('Windows PID', commit='4488796')[0]['id'], one['id'])
                self.assertEqual(knowledge.find_repairs('Windows PID', commit='ae51626'), [])

    def test_capability_list_exposes_rollback_lifecycle(self):
        from contextlib import redirect_stdout
        import io
        import json

        from clapperboard import operational_knowledge as knowledge

        fields = dict(level="TOOL_VERIFIED", conditions="test", sources=[{"kind": "fixture"}])
        retired = knowledge.record("capability", "old", "rollback evidence", **fields,
                                  runtime_lifecycle={"status": "retired", "successor": "capability:new"})
        current = knowledge.record("capability", "new", "active evidence", **fields)
        output = io.StringIO()
        with (patch.object(knowledge, "rows", return_value=[retired, current]),
              patch.object(knowledge, "_verify_source", return_value=True),
              patch("clapperboard.dependencies.hardware", return_value={}),
              patch("clapperboard.dependencies.resolve_record", return_value={}),
              redirect_stdout(output)):
            self.assertEqual(knowledge.main("capability", ["list"]), 0)
        stale, active = json.loads(output.getvalue())
        self.assertEqual(stale["runtime_lifecycle"]["status"], "retired")
        self.assertNotIn("runtime_lifecycle", active)

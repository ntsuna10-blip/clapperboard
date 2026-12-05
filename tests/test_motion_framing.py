import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


class MotionFramingTests(unittest.TestCase):
    def test_reports_overshoot_and_edge_contact_without_declaring_missing_track_safe(self):
        from clapperboard.motion_measure import compare_framing

        planned = [[20, 10, 40, 34], [20, 8, 40, 32], [20, 9, 40, 33], [20, 10, 40, 34]]
        observed = [[22, 11, 42, 35], [22, 0, 42, 24], None, [22, 11, 42, 35]]
        report = compare_framing(planned, observed, 100, 60)
        self.assertEqual(report['edge_frames'], [1])
        self.assertEqual(report['untracked_frames'], [2])
        self.assertEqual(report['peak_position_error_px'], 9)
        self.assertEqual(report['frames'][1]['observed_delta_px'], [0, -11])
        self.assertTrue(report['warnings'])

    def test_segments_share_exactly_one_frame_and_preserve_runtime(self):
        from clapperboard.image_first import motion_segments

        self.assertEqual(motion_segments(48, True), [(0, 23), (23, 47)])
        self.assertEqual(motion_segments(40, False), [(0, 39)])
        self.assertEqual(motion_segments(240, False), [(0, 120), (120, 239)])
        self.assertEqual(motion_segments(240, True), [(0, 119), (119, 239)])
        with self.assertRaises(ValueError):
            motion_segments(2, True)

    def test_tracking_follows_subject_to_border_instead_of_reflection(self):
        from clapperboard.motion_measure import measure_framing

        def frame(top):
            return bytes(channel for y in range(32) for x in range(32) for channel in (
                (240, 40, 30) if 12 <= x < 20 and (top <= y < top + 9 or 24 <= y < 29) else (3, 8, 12)))

        projected = [[12/32, 5/32, 20/32, 14/32]] * 3
        with patch('clapperboard.motion_measure.rgb_preview', side_effect=[frame(5), frame(5), frame(2), frame(0)]):
            result = measure_framing([Path('frame')] * 3, Path('reference'), 32, 32, projected)
        self.assertEqual(result['edge_frames'], [2])
        self.assertEqual(result['frames'][-1]['observed_bounds_px'], [12, 0, 20, 9])

    def test_explicit_reflection_boundary_marks_unmeasured_bottom_without_false_edge(self):
        from clapperboard.motion_measure import measure_framing

        def frame(bottom):
            return bytes(c for y in range(32) for x in range(32) for c in
                         ((240, 40, 30) if 12 <= x < 20 and 5 <= y < bottom else (3, 8, 12)))

        projected = [[12/32, 5/32, 20/32, 14/32]] * 2
        with patch('clapperboard.motion_measure.rgb_preview', side_effect=[frame(14), frame(14), frame(32)]):
            result = measure_framing([Path('frame')] * 2, Path('ref'), 32, 32, projected, reflection_start=15/32)
        self.assertEqual(result['edge_frames'], [])
        self.assertEqual(result['reflection_mask']['unmeasured_bottom_frames'], [1])
        self.assertEqual(result['frames'][1]['observed_bounds_px'], [12, 5, 20, 15])

    def test_offline_visual_cli_does_not_require_a_director_endpoint(self):
        from clapperboard import visual

        with patch('clapperboard.image_first.generate_shot_image', return_value={}) as generate, patch('builtins.print'):
            visual.cli(['shot-image', 'film', '--shot', 'wide', '--control', 'control.png',
                        '--brief', 'brief.json', '--run', 'candidate'])
        generate.assert_called_once()

    def test_one_segment_revision_keeps_other_frames_and_checks_provenance(self):
        from clapperboard import visual, wan_segments
        from clapperboard.produce import sha256

        original = {'params': {'seed': 1, 'frames': 5, 'width': 32, 'height': 32}}
        spans = [(0, 2), (2, 4)]

        def render(destination, refs, count, seed):
            destination.mkdir()
            workflow = destination / 'workflow.json'
            workflow.write_bytes(str(seed).encode())
            rows = []
            for n in range(count):
                frame = destination / f'{n}.png'
                frame.write_bytes(f'{destination.name}/{seed}/{n}'.encode())
                rows.append({'path': frame.name, 'sha256': sha256(frame)})
            return {'outputs': rows, 'references': refs, 'workflow_sha256': sha256(workflow),
                    'metrics': {'elapsed_seconds': 1, 'peak_gpu_used_mib': 1, 'gpu_baseline_mib': 0}}

        with TemporaryDirectory() as tmp, patch('clapperboard.motion_measure.rgb_preview', return_value=bytes(32*32*3)):
            old, new = Path(tmp)/'old', Path(tmp)/'new'
            keyframes = {0: {'path': 'anchor.png'}}
            first = wan_segments.generate(old, spans, keyframes, original, render)
            visual.save(old/'receipt.json', first)
            self.assertEqual(visual.load(old/'segment-2/receipt.json')['references'][0]['path'],
                             str(old/'segment-1/2.png'))
            with patch.object(wan_segments, 'sha256', wraps=sha256):
                newer = wan_segments.generate(new, spans, keyframes, original, render, prior=old, redo=1, segment_seed=2)
            self.assertEqual([row['reused'] for row in newer['segments']], [False, True])
            self.assertEqual(newer['outputs'][3:], first['outputs'][3:])
            self.assertNotEqual(newer['outputs'][2], first['outputs'][2])
            self.assertEqual(newer['seam_evidence']['seams'][0]['after_frame'], 3)

            anchored = Path(tmp)/'start-only'
            mid = {'path': 'approved-mid.png'}
            result = wan_segments.generate(anchored, spans, keyframes | {2: mid}, original, render,
                                           start_only=True)
            self.assertEqual(visual.load(anchored/'segment-1/receipt.json')['references'], [keyframes[0]])
            self.assertEqual(visual.load(anchored/'segment-2/receipt.json')['references'], [mid])
            self.assertEqual(len(result['outputs']), 5)
            visual.save(anchored/'receipt.json', result)

            repaired = Path(tmp)/'reanchored'
            replacement = {'path': 'approved-replacement.png'}
            revised = wan_segments.generate(repaired, spans, keyframes | {2: mid}, original, render,
                                            prior=anchored, redo=2, start_only=True,
                                            segment_start=replacement, segment_seed=2)
            self.assertEqual(visual.load(repaired/'segment-2/receipt.json')['references'], [replacement])
            self.assertEqual(revised['outputs'][:3], result['outputs'][:3])
            self.assertEqual([row['reused'] for row in revised['segments']], [True, False])
            with self.assertRaisesRegex(ValueError, 'revision'):
                wan_segments.generate(Path(tmp)/'invalid', spans, keyframes, original, render,
                                      segment_start=replacement)

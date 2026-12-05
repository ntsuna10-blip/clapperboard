import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path


WORKER = Path(__file__).resolve().parents[1] / 'clapperboard' / 'mesh_worker.py'


class TestMeshWorker(unittest.TestCase):
    def test_help_runs_without_model_dependencies(self):
        run = subprocess.run([sys.executable, str(WORKER), '--help'], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn('triposr', run.stdout)
        self.assertIn('triposg', run.stdout)

    @unittest.skipUnless(all(importlib.util.find_spec(module) for module in ('torch', 'skimage', 'trimesh')), 'isolated mesh dependencies required')
    def test_triposr_adapter_preserves_grid_axes_and_outward_winding(self):
        import torch
        import trimesh
        from clapperboard.mesh_worker import _triposr_marching_cubes

        x, y, z = torch.meshgrid(torch.arange(14), torch.arange(20), torch.arange(24), indexing='ij')
        volume = 1 - ((x - 4) / 2) ** 2 - ((y - 9) / 3) ** 2 - ((z - 16) / 4) ** 2
        vertices, faces = _triposr_marching_cubes(volume, 0.0)
        mesh = trimesh.Trimesh(vertices[:, [2, 1, 0]].numpy(), faces.numpy(), process=False)
        self.assertEqual(mesh.bounds.tolist(), [[2.0, 6.0, 12.0], [6.0, 12.0, 20.0]])
        self.assertTrue(mesh.is_watertight)
        self.assertGreater(mesh.volume, 0)


if __name__ == '__main__':
    unittest.main()

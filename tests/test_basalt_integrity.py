import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from clapperboard import basalt_integrity as integrity


class BasaltIntegrityTest(TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        root = Path(temp)
        self.model = root / "fixture.basalt"
        self.data = b"12345678" * 32
        self.model.write_bytes(self.data)
        self.expected = hashlib.sha256(self.data).hexdigest()
        self.cache = root / "cache"
        for name, value in (("BLOCK", 32), ("BASALT_HEADER", 24), ("TAIL", 48)):
            self.enterContext(patch.object(integrity, name, value))

    def verify(self):
        return integrity.verify(self.model, self.expected, self.cache)

    def test_cached_read_only_checks_header_and_tail(self):
        self.assertEqual(self.verify()["mode"], "full")
        with patch.object(integrity, "_read", wraps=integrity._read) as read:
            result = self.verify()
        self.assertEqual(result["mode"], "sampled-cache")
        self.assertEqual(result["sha256"], self.expected)
        self.assertLess(sum(call.args[2] for call in read.call_args_list), len(self.data))

    def test_replacement_with_preserved_size_and_mtime_forces_full_hash(self):
        self.verify()
        info = self.model.stat()
        new = self.model.with_suffix(".new")
        new.write_bytes(self.data[:128] + b"x" + self.data[129:])
        os.utime(new, ns=(info.st_atime_ns, info.st_mtime_ns))
        new.replace(self.model)
        self.assertEqual(self.verify()["blocker"], "MODEL_SHA256_MISMATCH")

    def test_same_identity_sample_change_forces_full_hash(self):
        self.verify()
        info = self.model.stat()
        with self.model.open("r+b") as stream:
            stream.seek(-1, os.SEEK_END)
            stream.write(b"x")
        os.utime(self.model, ns=(info.st_atime_ns, info.st_mtime_ns))
        result = self.verify()
        self.assertEqual(result["blocker"], "MODEL_SHA256_MISMATCH")
        self.assertEqual(result["mode"], "full")

    def test_safetensors_samples_the_whole_declared_header(self):
        self.model = self.model.with_suffix(".safetensors")
        data = (89).to_bytes(8, "little") + b" " * 89 + self.data
        self.model.write_bytes(data)
        self.expected = hashlib.sha256(data).hexdigest()
        first = self.verify()
        self.assertEqual(first["samples"]["header"],
                         {"bytes": 97, "sha256": hashlib.sha256(data[:97]).hexdigest()})
        self.assertEqual(self.verify()["mode"], "sampled-cache")

    def test_same_block_second_read_detects_instability_with_and_without_baseline(self):
        read = integrity._read
        for warm in (False, True):
            with self.subTest(warm=warm):
                if warm:
                    self.assertIsNone(self.verify()["blocker"])
                    info = self.model.stat()
                    os.utime(self.model, ns=(info.st_atime_ns, info.st_mtime_ns + 1000000000))
                reads = []

                def glitch(stream, offset, count):
                    value = read(stream, offset, count)
                    if offset == 64 and count == 32:
                        reads.append(offset)
                        if len(reads) == 1:
                            return b"x" + value[1:]
                    return value

                with patch.object(integrity, "_read", side_effect=glitch):
                    result = self.verify()
                self.assertEqual(result["blocker"], "HARDWARE_READ_INSTABILITY")
                self.assertEqual(result["unstable_block"]["offset"], 64)
                self.assertEqual(reads, [64, 64])
                self.assertEqual(self.verify()["mode"], "full")


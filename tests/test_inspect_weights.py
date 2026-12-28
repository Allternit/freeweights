import json
from pathlib import Path
import struct
import tempfile
import unittest

from freeweights_cli.inspect_weights import inspect_file


class Inspection(unittest.TestCase):
    def test_layout_and_truncation(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d)/"model.safetensors"
            header = json.dumps({"t":dict(dtype="I16",shape=[2],data_offsets=[0,4])}).encode()
            f.write_bytes(struct.pack("<Q",len(header))+header+b"1234")
            self.assertEqual(inspect_file(f)["elements"],2)
            f.write_bytes(f.read_bytes()[:-1])
            with self.assertRaises(ValueError):
                inspect_file(f)

    def test_gguf(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d)/"model.gguf"
            f.write_bytes(struct.pack("<4sIQQ",b"GGUF",3,0,0))
            self.assertEqual(inspect_file(f)["version"],3)
            f.write_bytes(struct.pack("<4sIQQ",b"GGUF",3,200,0))
            with self.assertRaises(ValueError):
                inspect_file(f)

    def test_gguf_directory(self):
        def string(value):
            return struct.pack("<Q", len(value)) + value
        def image(width=32, offset=0, alignment=64, kind=2):
            meta = string(b"general.alignment") + struct.pack("<II", 4, alignment)
            meta += string(b"tokens") + struct.pack("<IIQ", 9, 8, 2) + string(b"hi") + string(b"there")
            tensor = string(b"t") + struct.pack("<IQIQ", 1, width, kind, offset)
            raw = struct.pack("<4sIQQ", b"GGUF", 3, 1, 2) + meta + tensor
            return raw + bytes(-len(raw) % 64) + bytes(18)
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp)/"weights.gguf"
            f.write_bytes(image())
            self.assertEqual(inspect_file(f)["dtypes"], {"Q4_0": 1})
            for data in (image(31), image(offset=1), image(alignment=3), image(kind=4),
                         image()[:-1], image()[:50], image() + bytes(64)):
                f.write_bytes(data)
                with self.assertRaises(ValueError):
                    inspect_file(f)

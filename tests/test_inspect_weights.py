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

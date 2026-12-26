"""Read bounded local weight metadata. Never load a model or execute its code."""
import json
import math
import os
from collections import Counter

WIDTH = {"BOOL":1, "U8":1, "I8":1, "F8_E4M3":1, "F8_E5M2":1, "U16":2,
         "I16":2, "BF16":2, "F16":2, "I32":4, "U32":4, "F32":4, "I64":8,
         "U64":8, "F64":8}
MAX_HEADER = 32 * 1024 * 1024


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate header key")
    return result


def inspect_file(path):
    if not os.path.isfile(path):
        raise ValueError("expected a local weight file")
    with open(path, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        head = f.read(8)
        if len(head) != 8:
            raise ValueError("truncated header")
        if head[:4] == b"GGUF":
            version = int.from_bytes(head[4:], "little")
            if version not in (2, 3) or size < 24:
                raise ValueError("expected little-endian GGUF v2 or v3")
            tensors = int.from_bytes(f.read(8), "little")
            fields = int.from_bytes(f.read(8), "little")
            if tensors * 24 + fields * 13 > size - 24:
                raise ValueError("impossible GGUF counts")
            return dict(format="gguf", version=version, tensors=tensors,
                        metadata_fields=fields, bytes=size, inspection="prefix only")
        n = int.from_bytes(head, "little")
        if not 2 <= n <= min(MAX_HEADER, size - 8):
            raise ValueError("invalid or unsupported header length")
        header = json.loads(f.read(n).decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(header, dict):
        raise ValueError("expected a Safetensors object")
    metadata = header.pop("__metadata__", {})
    if not isinstance(metadata, dict) or not all(isinstance(v, str) for v in metadata.values()):
        raise ValueError("invalid metadata")
    counts, regions, elements = Counter(), [], 0
    for tensor in header.values():
        if not isinstance(tensor, dict):
            raise ValueError("invalid tensor")
        dtype, dims, offsets = (tensor.get(k) for k in ("dtype","shape","data_offsets"))
        if (not isinstance(dtype, str) or dtype not in WIDTH or not isinstance(dims, list)
                or len(dims) > 64 or not isinstance(offsets, list) or len(offsets) != 2
                or any(type(x) is not int or not 0 <= x <= 2**63-1 for x in dims + offsets)):
            raise ValueError("unsupported dtype, shape or offsets")
        count = math.prod(dims)
        if offsets[1] - offsets[0] != count * WIDTH[dtype]:
            raise ValueError("shape and stored byte count disagree")
        regions.append(tuple(offsets))
        elements += count
        counts[dtype] += 1
    end = 0
    for start, stop in sorted(regions):
        if start != end:
            raise ValueError("overlap or gap in tensor data")
        end = stop
    if end != size - 8 - n:
        raise ValueError("tensor data length mismatch")
    return dict(format="safetensors", tensors=len(header), dtypes=dict(counts),
                elements=elements, bytes=size, inspection="header and layout")

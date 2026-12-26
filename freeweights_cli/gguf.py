"""Bounded GGUF directory reader. No tensor payloads or native libraries required."""
from collections import Counter
import math

# ggml type number -> (display name, elements per block, stored bytes per block).
# Removed types are deliberately absent. Verify changes against ggml_type_size and ggml_blck_size.
TYPES = {
    0: ("F32",1,4), 1: ("F16",1,2), 2: ("Q4_0",32,18), 3: ("Q4_1",32,20),
    6: ("Q5_0",32,22), 7: ("Q5_1",32,24), 8: ("Q8_0",32,34), 9: ("Q8_1",32,36),
    10: ("Q2_K",256,84), 11: ("Q3_K",256,110), 12: ("Q4_K",256,144),
    13: ("Q5_K",256,176), 14: ("Q6_K",256,210), 15: ("Q8_K",256,292),
    16: ("IQ2_XXS",256,66), 17: ("IQ2_XS",256,74), 18: ("IQ3_XXS",256,98),
    19: ("IQ1_S",256,50), 20: ("IQ4_NL",32,18), 21: ("IQ3_S",256,110),
    22: ("IQ2_S",256,82), 23: ("IQ4_XS",256,136), 24: ("I8",1,1),
    25: ("I16",1,2), 26: ("I32",1,4), 27: ("I64",1,8), 28: ("F64",1,8),
    29: ("IQ1_M",256,56), 30: ("BF16",1,2), 34: ("TQ1_0",256,54),
    35: ("TQ2_0",256,66), 39: ("MXFP4",32,17), 40: ("NVFP4",64,36),
    41: ("Q1_0",128,18), 42: ("Q2_0",64,18), 43: ("F8_E4M3",1,1),
}
WIDTHS = {0:1, 1:1, 2:2, 3:2, 4:4, 5:4, 6:4, 7:1, 10:8, 11:8, 12:8}


def inspect_gguf(f, version, size, limit):
    if version not in (2, 3):
        raise ValueError("expected little-endian GGUF v2 or v3")

    def take(n):
        if n > min(limit, size) - f.tell():
            raise ValueError("truncated or oversized GGUF directory")
        data = f.read(n)
        if len(data) != n:
            raise ValueError("truncated GGUF directory")
        return data

    def number(width=4):
        return int.from_bytes(take(width), "little")

    def name(maximum, seen):
        n = number(8)
        if not 0 < n <= maximum:
            raise ValueError("invalid GGUF name length")
        key = take(n).decode("utf8")
        if "\x00" in key or key in seen:
            raise ValueError("invalid or duplicate GGUF name")
        seen.add(key)
        return key

    def values(kind, count):
        if kind == 8:
            if count > 1_000_000:
                raise ValueError("too many GGUF strings")
            for _ in range(count):
                take(number(8))
        elif kind in WIDTHS:
            raw = take(count * WIDTHS[kind])
            if kind == 7 and any(v > 1 for v in raw):
                raise ValueError("invalid GGUF boolean")
        else:
            raise ValueError("unknown or nested GGUF metadata type")

    tensors, fields = number(8), number(8)
    if tensors > 200_000 or fields > 100_000:
        raise ValueError("excessive GGUF directory count")
    keys, names = set(), set()
    alignment = 32
    for _ in range(fields):
        key, kind = name(65535, keys), number()
        if key == "general.alignment":
            if kind != 4:
                raise ValueError("expected uint32 alignment")
            alignment = number()
            if not 1 <= alignment <= 65536 or alignment & (alignment - 1):
                raise ValueError("invalid GGUF alignment")
        elif kind == 9:
            values(number(), number(8))
        else:
            values(kind, 1)

    counts, regions, elements = Counter(), [], 0
    for _ in range(tensors):
        name(63, names)
        rank = number()
        if not 1 <= rank <= 4:
            raise ValueError("invalid GGUF rank")
        dims = [number(8) for _ in range(rank)]
        kind, offset = number(), number(8)
        if kind not in TYPES:
            raise ValueError(f"unsupported GGUF tensor type {kind}")
        dtype, block, width = TYPES[kind]
        if not all(dims) or dims[0] % block or offset % alignment:
            raise ValueError("invalid GGUF dimensions or alignment")
        count = math.prod(dims)
        if count > 2**63 - 1:
            raise ValueError("GGUF tensor exceeds signed size limit")
        regions.append((offset, offset + count // block * width))
        elements += count
        counts[dtype] += 1

    def aligned(n):
        return (n + alignment - 1) // alignment * alignment

    start = aligned(f.tell())
    end = 0
    for offset, stop in sorted(regions):
        if offset != aligned(end):
            raise ValueError("overlap or unexpected gap in GGUF tensors")
        end = stop
    minimum = start + end if tensors else f.tell()
    if not minimum <= size <= start + aligned(end):
        raise ValueError("GGUF tensor data length mismatch")
    return dict(format="gguf", version=version, tensors=tensors, metadata_fields=fields,
                bytes=size, inspection="header and layout", dtypes=dict(counts),
                elements=elements, alignment=alignment)

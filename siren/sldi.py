"""SLDI decompressor, reimplemented from sub_1d7e80 in SCUS_973.55."""
import struct


def decompress(src: bytes) -> bytes:
    if len(src) < 0x10 or src[:4] != b'SLDI':
        raise ValueError('not an SLDI')
    total = struct.unpack_from('<I', src, 0x0C)[0]
    out = bytearray()
    p = 0x10
    n_src = len(src)

    while len(out) < total:
        if p >= n_src:
            raise ValueError(f'unexpected end of SLDI stream at 0x{p:x}')
        b = src[p]
        kind = b & 0xC0

        if kind == 0x40:  # 01LLLLLL: short literals
            n = b & 0x3F
            if p + 1 + n > n_src:
                raise ValueError(f'truncated literal run at 0x{p:x}')
            out += src[p + 1:p + 1 + n]
            p += 1 + n
        elif kind == 0x00:
            if b & 0x20:  # 001xxxxx: literals, 16-bit length
                if p + 3 > n_src:
                    raise ValueError(f'truncated 16-bit literal header at 0x{p:x}')
                n = src[p + 1] | (src[p + 2] << 8)
                if p + 3 + n > n_src:
                    raise ValueError(f'truncated 16-bit literal run at 0x{p:x}')
                out += src[p + 3:p + 3 + n]
                p += 3 + n
            else:  # 000LLLLL: literals, 13-bit length
                if p + 2 > n_src:
                    raise ValueError(f'truncated 13-bit literal header at 0x{p:x}')
                n = ((b & 0x1F) << 8) | src[p + 1]
                if p + 2 + n > n_src:
                    raise ValueError(f'truncated 13-bit literal run at 0x{p:x}')
                out += src[p + 2:p + 2 + n]
                p += 2 + n
        elif kind == 0x80:
            if b & 0x20:  # 101xxxxx: 16-bit offset
                if p + 4 > n_src:
                    raise ValueError(f'truncated 16-bit match at 0x{p:x}')
                off = src[p + 1] | (src[p + 2] << 8)
                n = src[p + 3]
                p += 4
            else:  # 100OOOOO: 13-bit offset
                if p + 3 > n_src:
                    raise ValueError(f'truncated 13-bit match at 0x{p:x}')
                off = ((b & 0x1F) << 8) | src[p + 1]
                n = src[p + 2]
                p += 3
            if off <= 0 or off > len(out):
                raise ValueError(f'invalid back-reference offset {off} at 0x{p:x}')
            start = len(out) - off
            for i in range(n):  # byte by byte: copy may overlap
                out.append(out[start + i])
        else:
            raise ValueError(f'invalid control byte 0x{b:02x} at offset 0x{p:x}')

        if len(out) > total:
            raise ValueError(f'decompressed size {len(out)} exceeded expected {total}')

    if len(out) != total:
        raise ValueError(f'final size {len(out)} != {total}')
    return bytes(out)

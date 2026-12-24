"""SLDI decompressor and compressor, reimplemented from sub_1d7e80 in SCUS_973.55."""
import struct

MIN_MATCH = 4
MAX_MATCH = 255 # the length is one byte
WINDOW = 0xFFFF # the longest offset fits in 16 bits
SHORT_OFF = 0x2000  # offsets below this fit in the 3-byte form
MAX_LIT = 0x1FFF     # 13-bit literal length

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

def _literals(out: bytearray, data: bytes, start: int, end: int) -> None:
    """Writes data[start:end] as literal runs of up to 8191 bytes."""
    while start < end:
        n = min(end - start, MAX_LIT)
        if n <= 0x3F:
            out.append(0x40 | n)    #01LLLLLL
        else: 
            out+= bytes(((n >> 8) & 0x1F, n & 0xFF)) # 000LLLLL LLLLLLLL
        out += data[start:start + n]
        start += n
        
def _match(out: bytearray, off: int, n: int) -> None:
    if off < SHORT_OFF:
        out += bytes((0x80 | (off >> 8), off & 0xFF, n))    # 100OOOOO OOOOOOOO len
    else:
        out +=  bytes((0xA0, off & 0xFF, off >> 8, n))     # 101xxxxx off16 len
        
DEPTH = 8                # how many earlier spots to try at each position

def _remember(head: dict, prev: list, data: bytes, k: int) -> None:
    """Puts position k at the front of the chain of its 4-byte sequence."""
    key = data[k:k + MIN_MATCH]
    prev[k & WINDOW] = head.get(key, -1)
    head[key] = k

def _longest(head: dict, prev: list, data: bytes, i: int, depth: int) -> tuple[int, int]:
    """Walks the chain of data[i:i+4] and returns (length, position) of the longest copy."""
    best_n, best_j = 0, -1
    limit = min(MAX_MATCH, len(data) - i)
    j = head.get(data[i:i + MIN_MATCH], -1)
    while j >= 0 and i - j <= WINDOW and depth > 0:
        n = MIN_MATCH                       # everything in this chain shares the first 4 bytes
        while n < limit and data[j + n] == data[i + n]:
            n += 1
        if n > best_n:
            best_n, best_j = n, j
            if n == limit:
                break                       # cannot get any longer
        j = prev[j & WINDOW]
        depth -= 1
    return best_n, best_j

def compress(data: bytes, depth: int = DEPTH) -> bytes:
    out = bytearray(b'SLDI' + struct.pack('<III', 1, 0, len(data)))
    head: dict[bytes, int] = {}          # 4-byte sequence -> newest position
    prev = [-1] * (WINDOW + 1)           # position -> older position with the same 4 bytes
    lit = 0
    i, size = 0, len(data)
    while i + MIN_MATCH <= size:
        n, j = _longest(head, prev, data, i, depth)
        _remember(head, prev, data, i)
        if n == 0 or (n == MIN_MATCH and i - j >= SHORT_OFF):   # 4 bytes for 4 bytes: no gain
            i += 1
            continue
        _literals(out, data, lit, i)
        _match(out, i - j, n)
        for k in range(i + 1, i + n):
            _remember(head, prev, data, k)
        i += n
        lit = i
    _literals(out, data, lit, size)
    struct.pack_into('<I', out, 8, len(out))
    return bytes(out)


def fit(comp: bytes, room: int) -> bytes:
    """Pads an SLDI to exactly `room` bytes, the size of the PSS data stream.

    The loading FMV (US 0x1FC23C) can only be skipped with START when the bytes
    received equal the size at +0x08, and it counts whole packets. So +0x08 must
    be the full stream size, as on the disc; otherwise the whole FMV plays (~1 min).
    The padding is 0x40 tokens (a run of 0 literals: reads 1 byte, writes nothing)
    right after the header, not zeros at the end: the game decompresses in place
    (0x1D7DB8) with the compressed data moved to the end of the buffer, and padding
    at the start keeps the reader the same distance ahead of the writer."""
    extra = room - len(comp)
    if extra < 0:
        raise ValueError(f'SLDI has {len(comp):,} bytes, the stream holds only {room:,}')
    out = bytearray(comp[:0x10]) + b'\x40' * extra + comp[0x10:]
    struct.pack_into('<I', out, 8, room)
    return bytes(out)

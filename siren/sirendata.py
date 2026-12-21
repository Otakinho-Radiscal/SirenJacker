"""SirenGameData: the stage package carried in the 0x90 stream of dataNN.pss."""

import struct
import zlib

MAGIC = b'SirenGameData\0\0\0'
NONE = 0xFFFFFFFF          # offset of group markers and empty records
ALIGN = 0x10               # every block starts on 16 bytes...
SE_BANK = 0x1E             # sound-effect bank tag
SE_ALIGN = 0x40            # ...except the sound-effect bank (64, as in both regions)


class SirenData:
    def __init__(self, raw: bytes):
        if raw[:16] != MAGIC:
            raise ValueError('not a SirenGameData')

        self.version, count, size, crc, self.table_off = struct.unpack_from('<HHIII', raw, 0x10)
        if size != len(raw):
            raise ValueError(f'header says {size} bytes, got {len(raw)}')
        self.tags: list[int] = []
        self.offs: list[int] = []
        for i in range(count):
            tag, _, off = struct.unpack_from('<HHI', raw, self.table_off + 8 * i)
            self.tags.append(tag)
            self.offs.append(off)
        # one block per distinct offset; two records may share the same block
        starts = sorted({o for o in self.offs if o != NONE} | {self.table_off, len(raw)})
        self.blocks: dict[int, bytes] = {}
        for o in set(self.offs) - {NONE}:
            self.blocks[o] = raw[o:starts[starts.index(o) + 1]]

    def index(self, tag: int, nth: int = 0) -> int:
        hits = [i for i, t in enumerate(self.tags) if t == tag and self.offs[i] != NONE]
        if nth >= len(hits):
            raise KeyError(f'no record {nth} with tag 0x{tag:02X}')
        return hits[nth]

    def get(self, tag: int, nth: int = 0) -> bytes:
        return self.blocks[self.offs[self.index(tag, nth)]]

    def put(self, tag: int, data: bytes, nth: int = 0) -> None:
        self.blocks[self.offs[self.index(tag, nth)]] = data

    def build(self) -> bytes:
        se_blocks = {o for t, o in zip(self.tags, self.offs) if t == SE_BANK}
        out = bytearray(0x20)
        new_off: dict[int, int] = {}
        table_at = 0
        for old in sorted(list(self.blocks) + [self.table_off]):
            align = SE_ALIGN if old in se_blocks else ALIGN
            out += bytes(-len(out) % align)
            if old == self.table_off:
                table_at = len(out)
                out += bytes(8 * len(self.tags))
            else:
                new_off[old] = len(out)
                out += self.blocks[old]
        for i, (tag, off) in enumerate(zip(self.tags, self.offs)):
            struct.pack_into('<HHI', out, table_at + 8 * i, tag, 0, NONE if off == NONE else new_off[off])
        out[:0x10] = MAGIC
        struct.pack_into('<HHIII', out, 0x10, self.version, len(self.tags), len(out), 0, table_at)
        struct.pack_into('<I', out, 0x18, zlib.crc32(out) ^ 0xFFFFFFFF)
        return bytes(out)

"""
fnt.py - reads Siren text files (.fnt format: messages + embedded font)

Header:
  0x00  source filename (long names may bleed into the next field)
  0x10  version '0.1'
  0x14  u32 A    glyph block offset
  0x18  u32 B    glyph block size (200 bytes per glyph)
  0x1C  u32 C    file size
  0x20  u32      message (label) count
  0x24  u32      labels offset (16 bytes each, e.g. 'M007')
  0x28  u32      offset table offset (u16 per message)
  0x2C  u32      flag: 1 = proportional font (US), 0 = fixed-width (JP)

Message: u16 code count, the codes, 0x7FFF. 16-byte aligned.
  flag 1: offset = table entry * 16; code = width << 8 | glyph
  flag 0: offset = table entry;      code = glyph
  0x7FFE = newline, 0x7FFD = new page, 0x7FFF = end

Glyph: 20 x 20 pixels, 4 bits per pixel (low nibble = left pixel).
Glyphs appear in order of first occurrence. The same character has identical
pixels across all US files, so a 'glyph hash -> char' dict (JSON) can read any
US text once built.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import zlib

SIDE = 20
GLYPH_SIZE = SIDE * SIDE // 2  # 200 bytes


# --reading

class Fnt:
    def __init__(self, d: bytes):
        if len(d) < 0x30:
            raise ValueError('file too small for a .fnt')
        self.d = d
        self.name = d[:0x14].split(b'\0')[0].decode('latin1')
        (self.a, self.b, self.c, self.n, self.labels_off, self.table_off, self.flag) = struct.unpack_from('<7I', d, 0x14)
        if self.a + self.b > len(d) or self.b % GLYPH_SIZE:
            raise ValueError('glyph block out of bounds (is this really a .fnt?)')

    def glyphs(self) -> list[bytes]:
        return [self.d[self.a + i * GLYPH_SIZE:self.a + (i + 1) * GLYPH_SIZE]
                for i in range(self.b // GLYPH_SIZE)]

    def labels(self) -> list[str]:
        o = self.labels_off
        if o + 16 * self.n > len(self.d):
            raise ValueError('labels table out of bounds')
        return [self.d[o + 16 * i:o + 16 * (i + 1)].split(b'\0')[0].decode('latin1')
                for i in range(self.n)]

    def messages(self) -> list[list[int]]:
        if self.table_off + 2 * self.n > len(self.d):
            raise ValueError('offset table out of bounds')
        out = []
        for pos in struct.unpack_from(f'<{self.n}H', self.d, self.table_off):
            a = pos * 16 if self.flag else pos
            if a + 2 > len(self.d):
                raise ValueError(f'message offset 0x{a:x} out of bounds')
            quant = struct.unpack_from('<H', self.d, a)[0]
            if a + 2 + 2 * quant > len(self.d):
                raise ValueError(f'message at 0x{a:x} (count {quant}) out of bounds')
            out.append(list(struct.unpack_from(f'<{quant}H', self.d, a + 2)))
        return out


def glyph_hash(g: bytes) -> str:
    return hashlib.md5(g).hexdigest()


def load_dict(path: str) -> dict[str, str]:
    if path and os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    return {}


def open_fnt(path: str) -> Fnt:
    """Accepts a .fnt or a dataNN.pss (grabs the stage text, entry 0x0A)."""
    with open(path, 'rb') as f:
        d = f.read()
    if path.lower().endswith('.pss'):
        import pss
        import sldi
        blob = pss.stream(d, pss.DATA)
        if not blob:
            raise ValueError(f'{path} has no data stream (0x90)')
        gd = sldi.decompress(blob)
        if not gd.startswith(b'SirenGameData'):
            raise ValueError(f'{path} missing stage package')
        n = struct.unpack_from('<H', gd, 0x12)[0]
        off = struct.unpack_from('<I', gd, 0x1C)[0]
        regs = [struct.unpack_from('<H2xI', gd, off + 8 * i) for i in range(n)]
        text = [o for tag, o in regs if tag == 0x0A]
        if not text:
            raise ValueError('package has no text (entry 0x0A)')
        o = text[0]
        size = struct.unpack_from('<I', gd, o + 0x1C)[0]  # field C = size
        d = gd[o:o + size]
    return Fnt(d)


# --text

def decode(f: Fnt, codes: list[int], table: list[str]) -> str:
    s = ''
    for c in codes:
        if c == 0x7FFF:
            break
        if c == 0x7FFE:
            s += '\n'
        elif c == 0x7FFD:
            s += '{page}\n'
        elif 0x7F00 <= c <= 0x7FFF:
            s += f'{{{c:04x}}}'
        else:
            g = c & 0xFF if f.flag else c
            s += table[g] if g < len(table) else f'{{missing glyph {g}}}'
    return s


# --lib free PNG

def save_png(path: str, w: int, h: int, px: bytearray) -> None:
    """Saves a grayscale image (1 byte per pixel)."""
    rows = b''.join(b'\0' + bytes(px[y * w:(y + 1) * w]) for y in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack('>I', len(data)) + kind + data +
                struct.pack('>I', zlib.crc32(kind + data)))

    with open(path, 'wb') as out:
        out.write(b'\x89PNG\r\n\x1a\n')
        out.write(chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 0, 0, 0, 0)))
        out.write(chunk(b'IDAT', zlib.compress(rows)))
        out.write(chunk(b'IEND', b''))


# --cmd stuff

def cmd_info(a):
    f = open_fnt(a.fnt)
    dic = load_dict(a.dict)
    gs = f.glyphs()
    known = sum(glyph_hash(g) in dic for g in gs)
    print(f'{a.fnt}: source {f.name!r}, {f.n} messages, flag {f.flag} '
          f'({"proportional, US" if f.flag else "fixed-width, JP"})')
    print(f'  {len(gs)} glyphs, {known} recognized by dict')


def cmd_sheet(a):
    """Draws glyphs in a grid, 16 per row. Already known ones appear dimmed."""
    f = open_fnt(a.fnt)
    dic = load_dict(a.dict)
    gs = f.glyphs()
    cell, z, cols = SIDE + 4, 3, 16
    rows = (len(gs) + cols - 1) // cols
    w, h = cols * cell * z, rows * cell * z
    px = bytearray([40]) * (w * h)
    for i, g in enumerate(gs):
        bright = 6 if glyph_hash(g) in dic else 17  # known = darker
        ox, oy = (i % cols) * cell + 2, (i // cols) * cell + 2
        for k, b in enumerate(g):
            for j, v in enumerate((b & 15, b >> 4)):
                x, y = ox + (2 * k + j) % SIDE, oy + (2 * k + j) // SIDE
                for dy in range(z):
                    for dx in range(z):
                        px[(y * z + dy) * w + x * z + dx] = max(40, v * bright)
    save_png(a.out, w, h, px)
    print(f'{a.out}: {len(gs)} glyphs, 16 per row (dimmed ones are already in dict)')


def cmd_label(a):
    """Maps glyphs to characters. If 'chars' has one char per UNKNOWN glyph,
    labels only unknown ones; if one per glyph in the file, labels all."""
    f = open_fnt(a.fnt)
    dic = load_dict(a.dict)
    gs = f.glyphs()
    new = [g for g in gs if glyph_hash(g) not in dic]
    if len(a.chars) == len(new):
        target = new
    elif len(a.chars) == len(gs):
        target = gs
    else:
        raise ValueError(f'{len(a.chars)} chars given, but file has {len(gs)} glyphs '
                         f'({len(new)} unknown)')
    for g, ch in zip(target, a.chars):
        dic[glyph_hash(g)] = ch
    with open(a.dict, 'w', encoding='utf-8') as out:
        json.dump(dic, out, ensure_ascii=False, indent=0)
    print(f'{a.dict}: {len(target)} glyphs labeled, {len(dic)} total')


def cmd_text(a):
    f = open_fnt(a.fnt)
    dic = load_dict(a.dict)
    table = [dic.get(glyph_hash(g), f'{{?{i}}}') for i, g in enumerate(f.glyphs())]
    pairs = list(zip(f.labels(), f.messages()))  # read first, so errors don't leave an empty file
    with open(a.out, 'w', encoding='utf-8') as out:
        for lbl, codes in pairs:
            out.write(f'[{lbl}]\n{decode(f, codes, table)}\n')
    missing = sum(t.startswith('{?') for t in table)
    print(f'{a.out}: {f.n} messages' + (f'; {missing} unlabeled glyphs' if missing else ''))


def main():
    ap = argparse.ArgumentParser(description='Reads Forbidden Siren .fnt text files')
    ap.add_argument('-d', '--dict', default='glyphs_us.json', help='glyph dictionary')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('info', help='header and recognized glyphs')
    p.add_argument('fnt', help='.fnt or dataNN.pss file')
    p.set_defaults(f=cmd_info)

    p = sub.add_parser('sheet', help='render glyphs to a PNG')
    p.add_argument('fnt')
    p.add_argument('out', help='.png file')
    p.set_defaults(f=cmd_sheet)

    p = sub.add_parser('label', help='teach characters to the dictionary')
    p.add_argument('fnt')
    p.add_argument('chars', help='characters in sheet order')
    p.set_defaults(f=cmd_label)

    p = sub.add_parser('text', help='export messages to .txt')
    p.add_argument('fnt')
    p.add_argument('out', help='.txt file')
    p.set_defaults(f=cmd_text)

    a = ap.parse_args()
    try:
        raise SystemExit(a.f(a) or 0)
    except (ValueError, OSError, struct.error) as err:
        raise SystemExit(f'error: {err}')


if __name__ == '__main__':
    main()

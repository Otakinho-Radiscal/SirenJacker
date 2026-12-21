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

Layout (what 'pack' rebuilds byte for byte):
  0x30         labels, 16 bytes each (name + zeros)
  after them   offset table, then 0xFF up to a multiple of 16
  then         messages in order, each padded with 0xFF to 16 bytes  -> A
  A            glyph block (B bytes); C = A + B rounded up to 16
  end          0xFF until the file size is 15 mod 16
The original tool also stored a glyph for the page break mark (a black square)
at the point where the first 0x7FFD shows up, even though no code draws it.
Each glyph has a fixed width in US files (the high byte of its code).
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


# --writing

PAGE = 'page'  # key for the page-break glyph in the new glyph list


def align16(x: int) -> int:
    return (x + 15) & ~15


def is_control(c: int) -> bool:
    return 0x7F00 <= c <= 0x7FFF


def widths(f: Fnt) -> dict[int, int]:
    """glyph index -> width byte, learned from the codes (US files only)."""
    out = {}
    if f.flag:
        for codes in f.messages():
            for c in codes:
                if not is_control(c):
                    out.setdefault(c & 0xFF, c >> 8)
    return out


def page_glyph(f: Fnt) -> bytes | None:
    """The glyph no code uses: the page-break mark (None if there is none)."""
    used = {c & 0xFF if f.flag else c for codes in f.messages() for c in codes if not is_control(c)}
    unused = [g for i, g in enumerate(f.glyphs()) if i not in used]
    return unused[0] if len(unused) == 1 else None


def glyph_bank(sources: list[Fnt], dic: dict[str, str]) -> dict[str, tuple[bytes, int | None]]:
    """char -> (pixels, width). The first source that has a char wins."""
    bank = {}
    for f in sources:
        w = widths(f)
        for i, g in enumerate(f.glyphs()):
            ch = dic.get(glyph_hash(g))
            if ch is not None and ch not in bank:
                bank[ch] = (g, w.get(i))
    return bank


def read_text(path: str, labels: list[str]) -> list[str]:
    """Reads a file written by 'text'. Labels must stay the same and in order."""
    with open(path, encoding='utf-8') as f:
        s = f.read().replace('\r\n', '\n')
    bodies, pos = [], 0
    for i, lbl in enumerate(labels):
        head = f'[{lbl}]\n'
        if not s.startswith(head, pos):
            line = s.count('\n', 0, pos) + 1
            raise ValueError(f'{path}: expected [{lbl}] at line {line}')
        start = pos + len(head)
        if i + 1 < len(labels):
            end = s.find(f'\n[{labels[i + 1]}]\n', start)
            if end < 0:
                raise ValueError(f'{path}: [{labels[i + 1]}] not found after [{lbl}]')
            pos = end + 1
        else:
            end = len(s) - 1 if s.endswith('\n') else len(s)
            pos = len(s)
        bodies.append(s[start:end])
    if pos != len(s):
        raise ValueError(f'{path}: extra text after the last message')
    return bodies


def tokens(body: str):
    """Yields chars, control codes (int) and ('glyph', n) for {?n}."""
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == '\n':
            yield 0x7FFE
        elif ch == '{':
            end = body.find('}', i)
            if end < 0:
                raise ValueError(f'unclosed {{ in {body[i:i + 20]!r}')
            tag = body[i + 1:end]
            if tag == 'page':
                yield 0x7FFD
                if body.startswith('\n', end + 1):  # 'text' writes {page} + newline
                    end += 1
            elif tag.startswith('?') and tag[1:].isdigit():
                yield ('glyph', int(tag[1:]))
            elif len(tag) == 4 and all(c in '0123456789abcdefABCDEF' for c in tag):
                yield int(tag, 16)
            else:
                raise ValueError(f'unknown tag {{{tag}}}')
            i = end
        else:
            yield ch
        i += 1


def build(tpl: Fnt, labels: list[str], bodies: list[str],
          bank: dict[str, tuple[bytes, int | None]]) -> bytes:
    """Builds a .fnt like the original tool: same header name and flag as the
    template, glyphs in order of first use, only the glyphs the text needs."""
    tpl_glyphs, tpl_widths = tpl.glyphs(), widths(tpl)
    page = page_glyph(tpl)
    if page is None and '\u25a0' in bank:  # no page glyph here: borrow the black square
        page = bank['\u25a0'][0]
    glyphs, index, missing, msgs = [], {}, set(), []

    def slot(key, pixels):
        if key not in index:
            index[key] = len(glyphs)
            glyphs.append(pixels)
        return index[key]

    for body in bodies:
        codes = []
        for t in tokens(body):
            if isinstance(t, int):
                if t == 0x7FFD and page is not None:
                    slot(PAGE, page)
                codes.append(t)
                continue
            if isinstance(t, tuple):  # {?n}: keep the template's glyph n
                n = t[1]
                if n >= len(tpl_glyphs):
                    raise ValueError(f'{{?{n}}}: the template has only {len(tpl_glyphs)} glyphs')
                pixels, width = tpl_glyphs[n], tpl_widths.get(n)
            elif t in bank:
                pixels, width = bank[t]
            else:
                missing.add(t)
                continue
            g = slot(glyph_hash(pixels), pixels)
            if tpl.flag:
                if width is None:
                    raise ValueError(f'no width known for {t!r} (it is never used in the source files)')
                if width == 0x7F:
                    raise ValueError(f'width 0x7F for {t!r} would look like a control code')
                codes.append(width << 8 | g)
            else:
                codes.append(g)
        msgs.append(codes)
    if missing:
        raise ValueError('no glyph for: ' + ' '.join(sorted(missing)) +
                         ' (label a file that has them, or add it with --glyphs)')
    if tpl.flag and len(glyphs) > 256:
        raise ValueError(f'{len(glyphs)} glyphs, but US codes only fit 256')

    n = len(labels)
    labels_off = 0x30
    table_off = labels_off + 16 * n
    pos = align16(table_off + 2 * n)
    positions, body_bytes = [], bytearray()
    for codes in msgs:
        positions.append(pos // 16 if tpl.flag else pos)
        m = struct.pack(f'<{len(codes) + 2}H', len(codes), *codes, 0x7FFF)
        m += b'\xff' * (-len(m) % 16)
        body_bytes += m
        pos += len(m)
    if max(positions, default=0) > 0xFFFF:
        raise ValueError('text too long: message offsets no longer fit in 16 bits')

    a, b = pos, len(glyphs) * GLYPH_SIZE
    out = bytearray(tpl.d[:0x14])
    out += struct.pack('<7I', a, b, align16(a + b), n, labels_off, table_off, tpl.flag)
    for lbl in labels:
        raw = lbl.encode('latin1')
        if len(raw) > 15:
            raise ValueError(f'label too long: {lbl}')
        out += raw.ljust(16, b'\0')
    out += struct.pack(f'<{n}H', *positions)
    out += b'\xff' * (align16(len(out)) - len(out))
    out += body_bytes
    out += b''.join(glyphs)
    out += b'\xff' * ((15 - len(out) % 16) % 16)
    return bytes(out)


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


def cmd_pack(a):
    tpl = open_fnt(a.fnt)
    dic = load_dict(a.dict)
    labels = tpl.labels()
    bodies = read_text(a.txt, labels)
    bank = glyph_bank([tpl] + [open_fnt(p) for p in a.glyphs], dic)
    data = build(tpl, labels, bodies, bank)
    with open(a.out, 'wb') as out:
        out.write(data)
    new = Fnt(data)
    print(f'{a.out}: {new.n} messages, {len(new.glyphs())} glyphs, '
          f'{len(data)} bytes (template {len(tpl.d)})')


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

    p = sub.add_parser('pack', help='build a .fnt from an edited .txt')
    p.add_argument('fnt', help='original .fnt or dataNN.pss (header, labels, flag)')
    p.add_argument('txt', help='edited text, as written by "text"')
    p.add_argument('out', help='new .fnt file')
    p.add_argument('-g', '--glyphs', nargs='*', default=[], metavar='SRC',
                   help='more .fnt/.pss files to take missing characters from')
    p.set_defaults(f=cmd_pack)

    a = ap.parse_args()
    try:
        raise SystemExit(a.f(a) or 0)
    except (ValueError, OSError, struct.error) as err:
        raise SystemExit(f'error: {err}')


if __name__ == '__main__':
    main()

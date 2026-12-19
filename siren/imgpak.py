"""
imgpak.py - Siren image package, the magicless format

  0x00  u32     0x10 (where the table starts)
  0x04  u32     image count
  0x08  u32[2]  0, 0
  0x10  u32[n]  offset of each image; table is padded to a multiple of 16

Each image:
  name    32 bytes (16 in MainMenu.pac and 97_menu)
  u32     pixel data size
  u32     palette size
  u16     width, u16 height
  u8      format (4 = 4 bits per pixel, 5 = 8 bits per pixel)
  u8      3
  u16     0
  pixels, then palette
"""
from __future__ import annotations

import argparse
import json
import os
import struct
from dataclasses import dataclass

INFO = struct.Struct('<IIHHBBH')  # 16-byte header after the file name
MANIFEST = '_imgpak.json'


def align16(x: int) -> int:
    return (x + 15) & ~15


@dataclass
class Image:
    name: str
    name_width: int  # 32 or 16
    info: bytes      # 16-byte header
    body: bytes      # pixels and palette

    def fields(self):
        pix, pal, w, h, fmt, _, _ = INFO.unpack(self.info)
        return pix, pal, w, h, fmt


def is_imgpak(d: bytes) -> bool:
    if len(d) < 0x10:
        return False
    t, n, z1, z2 = struct.unpack_from('<4I', d, 0)
    return t == 0x10 and z1 == z2 == 0 and n > 0 and 0x10 + 4 * n <= len(d)


def name_width(d: bytes, start: int, end: int) -> int:
    """Names are usually 32 bytes (16 in two archives).
    Since the header doesn't specify which, try both and pick the one
    where name + 16 + pixels + palette matches the entry size."""
    for w in (32, 16):
        if start + w + 16 > end:
            continue
        pix, pal = struct.unpack_from('<II', d, start + w)
        if w + 16 + pix + pal == end - start:
            return w
    raise ValueError(f'image at {start:#x}: size does not match 32- or 16-byte name')


def parse(d: bytes) -> list[Image]:
    if not is_imgpak(d):
        raise ValueError('not an image pack')
    n, = struct.unpack_from('<I', d, 4)
    offs = list(struct.unpack_from(f'<{n}I', d, 0x10)) + [len(d)]
    if any(a > b for a, b in zip(offs, offs[1:])):
        raise ValueError('offset table out of order or past EOF')
    images = []
    for i in range(n):
        start, end = offs[i], offs[i + 1]
        w = name_width(d, start, end)
        name = d[start:start + w].split(b'\0')[0].decode('latin1')
        info = d[start + w:start + w + 16]
        images.append(Image(name, w, info, d[start + w + 16:end]))
    return images


def build(images: list[Image]) -> bytes:
    n = len(images)
    out = bytearray(align16(0x10 + 4 * n))
    struct.pack_into('<4I', out, 0, 0x10, n, 0, 0)
    for i, im in enumerate(images):
        struct.pack_into('<I', out, 0x10 + 4 * i, len(out))
        out += im.name.encode('latin1').ljust(im.name_width, b'\0')
        out += im.info + im.body
    return bytes(out)


# -- unpack/repack dir

def safe(name: str) -> str:
    return ''.join(c if c.isalnum() or c in '._-' else '_' for c in name) or '_'


def extract(d: bytes, outdir: str) -> None:
    """Write each image as a .bin (16-byte header + pixels + palette)."""
    os.makedirs(outdir, exist_ok=True)
    manifest = []
    for i, im in enumerate(parse(d)):
        fname = f'{i:02d}_{safe(im.name)}.bin'
        with open(os.path.join(outdir, fname), 'wb') as f:
            f.write(im.info + im.body)
        manifest.append({'name': im.name, 'name_width': im.name_width, 'file': fname})
    with open(os.path.join(outdir, MANIFEST), 'w', encoding='utf-8') as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)


def pack(indir: str) -> bytes:
    with open(os.path.join(indir, MANIFEST), encoding='utf-8') as f:
        manifest = json.load(f)
    images = []
    for item in manifest:
        with open(os.path.join(indir, item['file']), 'rb') as f:
            raw = f.read()
        images.append(Image(item['name'], item['name_width'], raw[:16], raw[16:]))
    return build(images)


# -- CLI

def read_bytes(path: str) -> bytes:
    with open(path, 'rb') as f:
        return f.read()


def cmd_list(a):
    for i, im in enumerate(parse(read_bytes(a.pak))):
        pix, pal, w, h, fmt = im.fields()
        bits = {4: '4-bit', 5: '8-bit'}.get(fmt, f'fmt {fmt}')
        print(f'{i:2}  {im.name:<20} {w:4}x{h:<4} {bits:<6} pixels {pix:7}  palette {pal:5}  name {im.name_width}')


def cmd_extract(a):
    extract(read_bytes(a.pak), a.outdir)
    print('extracted to', a.outdir)


def cmd_pack(a):
    data = pack(a.indir)
    with open(a.pak, 'wb') as f:
        f.write(data)
    print('packed', a.pak)


def cmd_verify(a):
    d = read_bytes(a.pak)
    same = build(parse(d)) == d
    print('identical' if same else 'different')
    return 0 if same else 1


def main():
    ap = argparse.ArgumentParser(description='image pack: list, extract, pack, and verify')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('list', help='list images')
    p.add_argument('pak')
    p.set_defaults(f=cmd_list)

    p = sub.add_parser('extract', help='extract to a directory with manifest')
    p.add_argument('pak')
    p.add_argument('outdir')
    p.set_defaults(f=cmd_extract)

    p = sub.add_parser('pack', help='repack an extracted directory')
    p.add_argument('indir')
    p.add_argument('pak')
    p.set_defaults(f=cmd_pack)

    p = sub.add_parser('verify', help='rebuild and compare byte-for-byte')
    p.add_argument('pak')
    p.set_defaults(f=cmd_verify)

    a = ap.parse_args()
    try:
        raise SystemExit(a.f(a) or 0)
    except (ValueError, OSError) as err:
        raise SystemExit(f'error: {err}')


if __name__ == '__main__':
    main()

"""
spd.py - SPD container reader/writer (Forbidden Siren, PS2)

  0x00  char[4]  'SPD\\0'
  0x04  u16      version (2)
  0x06  u16      entry count
  0x08  u32      total size
  0x0C  u32      zlib CRC32 of entire SPD (with this field zeroed)
  0x10  u32      name pointer table offset
  0x14  u32      data offset table offset
  0x18  u32      size table offset
  0x1C  u32      0

Layout rules (verified across all 821 US disc SPDs: 295 files + 526 nested):
  - tables start at 0x20; 4*n bytes each, 16-byte aligned
  - names follow: align16(len + NUL) each; NN_menu has trailing garbage after NUL (kept in Entry.name_slot)
  - data follows names in entry order, 16-byte aligned each
  - empty slot: offset & size = 0xFFFFFFFF (name kept)
  - padding is zero-filled; total size = end of last data block, 16-byte aligned
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import zlib
from dataclasses import dataclass

MAGIC = b'SPD\0'
EMPTY = 0xFFFFFFFF
HEADER = struct.Struct('<4sHHII4I') #0x20 bytes
MANIFEST = '_spd.json'

def align16(x:int) -> int:
    return (x+15) & ~15

@dataclass
class Entry:
    name: str
    data: bytes | None #None = empty slot
    name_slot: bytes | None = None # orignal bytes with the name, with the garbage after the NUL
    
def name_slot(name: str, original: bytes | None) -> bytes:
    raw = name.encode('latin1') + b'\0'
    slot = raw.ljust(align16(len(raw)), b'\0')
    # NN_menu SPDs contain trailing garbage after NUL left by the original tool.
    # Reuse original slot if name is unchanged for a byte-identical rebuild.
    if original and len(original) == len(slot) and original.startswith(raw):
        return original
    return slot

def is_spd(data: bytes) -> bool:
    return data [:4] == MAGIC

def crc_of(data: bytes) -> int:
    buf = bytearray(data)
    buf [0x0C:0x10] = bytes(4)
    return zlib.crc32(buf)

def parse(d: bytes, check_crc: bool = True) -> list[Entry]:
     magic, ver, n, size, crc, t_names, t_offs, t_sizes, _ = HEADER.unpack_from(d, 0)
     if magic != MAGIC:
         raise ValueError('not an SPD')
     if ver != 2 or size != len(d):
         raise ValueError(f'weird header: version {ver}, size {size} (file {len(d)})')
     if check_crc and crc != crc_of(d):
         raise ValueError('CRC32 dont match')
     
     entries = []
     for i in range (n):
         p_name, = struct.unpack_from('<I', d, t_names + 4 * i)
         off, = struct.unpack_from('<I', d, t_offs + 4 * i)
         size, = struct.unpack_from('<I', d, t_sizes + 4 * i)
         end = d.index(b'\0', p_name)
         name = d[p_name:end].decode('latin1')
         slot = d[p_name:p_name + align16(end - p_name + 1)]
         entries.append(Entry(name, None if off == EMPTY else d[off:off + size], slot))
     return entries
 
def build(entries: list [Entry]) -> bytes:
    n = len(entries)
    t = align16(4 * n) #table sizes
    t_names, t_offs, t_sizes = 0x20, 0x20 + t, 0x20 + 2 * t
    out = bytearray(0x20 + 3 * t)
    
    for i, e in enumerate(entries): #names
        struct.pack_into('<I', out, t_names + 4 * i, len(out))
        out += name_slot(e.name, e.name_slot)
        
    for i, e in enumerate(entries):
        if e.data is None:
            off = size = EMPTY
        else:
            off, size = len(out), len(e.data)
            out += e.data.ljust(align16(size), b'\0')
        struct.pack_into('<I', out, t_offs + 4 * i, off)
        struct.pack_into('<I', out, t_sizes + 4 * i, size)
            
    HEADER.pack_into(out, 0, MAGIC, 2, n, len(out), 0, t_names, t_offs, t_sizes, 0)
    struct.pack_into('<I', out, 0x0C, crc_of(out))
    return bytes(out)

#extract / repack folder

def safe(name: str) -> str:
    return ''.join(c if c.isalnum() or c in '._-' else '_' for c in name) or '_'

def extract(data: bytes, outdir: str, recursive: bool = False) -> None:
    os.makedirs(outdir, exist_ok=True)
    manifest = []
    for i, e in enumerate(parse(data)):
        item = {'name': e.name}                          # 'name' only = empty slot
        if e.name_slot != name_slot(e.name, None):       # keep trailing garbage, if any
            item['name_slot'] = e.name_slot.hex()
        if e.data is not None:
            fname = f'{i:02d}_{safe(e.name)}'
            if recursive and is_spd(e.data):
                extract(e.data, os.path.join(outdir, fname), True)
                item['spd'] = fname
            else:
                with open(os.path.join(outdir, fname), 'wb') as f:
                    f.write(e.data)
                item['file'] = fname
        manifest.append(item)
    with open(os.path.join(outdir, MANIFEST), 'w', encoding='utf-8') as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
                    
def pack(indir: str) -> bytes:
    with open(os.path.join(indir, MANIFEST), encoding='utf-8') as f:
        manifest = json.load(f)
        entries = []
        for item in manifest:
            if 'spd' in item:
                data = pack(os.path.join(indir, item['spd']))
            elif 'file' in item:
                with open(os.path.join(indir, item['file']), 'rb') as f:
                    data = f.read()
                
            else:
                data = None
            slot = bytes.fromhex(item['name_slot']) if 'name_slot' in item else None
            entries.append(Entry(item['name'], data, slot))
        return build(entries)
    
def verify(data: bytes) -> tuple[int, int]:
    """Rebuilds this SPD and any nested SPDs. Returns (ok, total)."""
    ok = int(build(parse(data)) == data)
    total = 1
    for e in parse(data):
        if e.data is not None and is_spd(e.data):
            o, t = verify(e.data)
            ok, total = ok + o, total + t
    return ok, total

#--cmd stuff

def label(data: bytes) -> str:
    m = data[:4]
    return m.decode('latin1') if all(32 <= b < 127 for b in m) else m.hex()

def tree(data: bytes, depth: int = 0) -> None:
    for e in parse(data):
        pad = '  ' * depth
        if e.data is None:
            print(f'{pad}{e.name:<24} (empty)')
            continue
        print(f'{pad}{e.name:<24} {label(e.data):<10} {len(e.data):>10}')
        if is_spd(e.data):
            tree(e.data, depth + 1)
                
def cmd_list(a):
    tree(open(a.pac, 'rb').read())
    
def cmd_extract(a):
    extract(open(a.pac, 'rb').read(), a.outdir, a.recursive)
    print ('extracted to', a.outdir)
    
def cmd_pack(a):
    with open(a.pac, 'wb') as f:
        f.write(pack(a.indir))
    print('wrote', a.pac)
    
def cmd_verify(a):
    files = []
    for p in a.paths:
        if os.path.isdir(p):
            files += [os.path.join(r, f) for r, _, fs in os.walk(p) for f in fs] 
        else:
            files.append(p)
    ok = total = 0
    for f in sorted(files):
        with open(f, 'rb') as fh:
            if fh.read(4) != MAGIC:
                continue
            fh.seek(0)
            o, t= verify(fh.read())
        ok, total = ok + o, total + t
        if o != t:
            print('FAIL', f)
    print(f'{ok}/{total} SPDs rebuilt identically (including the nested ones)')
    return 0 if ok == total else 1
    
def main():
    ap = argparse.ArgumentParser(description='SPD: list, extract, repack, and verify')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('list', help='show the entry tree')
    p.add_argument('pac')
    p.set_defaults(f=cmd_list)

    p = sub.add_parser('extract', help='extract to a folder with a manifest')
    p.add_argument('pac')
    p.add_argument('outdir')
    p.add_argument('-r', '--recursive', action='store_true', help='unpack nested SPDs')
    p.set_defaults(f=cmd_extract)

    p = sub.add_parser('pack', help='repack an extracted folder')
    p.add_argument('indir')
    p.add_argument('pac')
    p.set_defaults(f=cmd_pack)

    p = sub.add_parser('verify', help='rebuild and compare byte by byte')
    p.add_argument('paths', nargs='+')
    p.set_defaults(f=cmd_verify)

    a = ap.parse_args()
    try:
        raise SystemExit(a.f(a) or 0)
    except (ValueError, OSError) as err:      # format or file error
        raise SystemExit(f'error: {err}')


if __name__ == '__main__':
    main()

"""
tbl.py - SIREN.TBL reader/writer (Forbidden Siren, PS2)

Index of all files in the SIREN.000-008 archive.
The entire file is XORed with 0xFF. Once decoded:

  0x00  char[4]  'SDT4'
  0x04  u32      entry count
  0x08  u32      file size
  0x0C  u32      CRC32 (see crc_of)
  0x10  u32      entry table offset (0x20)
  0x14  u32      name table offset
  0x18  u32      unknown (US = 1, JP = 0), preserved as-is
  0x1C  u32      reserved (0)

  entry (12 bytes): u32 absolute disc LBA, u32 size, u32 name offset
  names: NUL-terminated ASCII, '\\' separator, 2-byte aligned
  file is zero-padded to a multiple of 16
"""

from __future__ import annotations

import argparse
import os
import struct
import zlib
from dataclasses import dataclass

SECTOR = 2048
FIRST_LBA = 90000   # this is where the first LBA is located on both discs
MAGIC = b'SDT4'
HEADER = struct.Struct('<4s7I') # 0x20 bytes
ENTRY = struct.Struct('<3I') #12 bytes

@dataclass
class Entry:
    name: str
    lba: int
    size: int
    
    @property
    def sectors(self) -> int:
        return (self.size + SECTOR - 1) // SECTOR
    
@dataclass
class Table:
    entries: list[Entry]
    unk18: int = 0
    
def xor_ff(data: bytes) -> bytes:
    #XOR with 0xFF is its own inverse: the same function encodes and decodes
    return bytes(b ^ 0xFF for b in data)

def crc_of(dec: bytes) -> int:
     # Standard zlib CRC32 of the decoded TBL with the checksum field zeroed.
    # Stored in the raw file (after XOR), so parse() and build() read/write
    # this field from 'raw' rather than 'dec'.
    buf = bytearray(dec)
    buf[0x0C:0x10] = bytes(4)
    return zlib.crc32(buf)

def parse(raw: bytes, check_crc: bool = True) -> Table:
    dec = xor_ff(raw)
    magic, n, size, _, off_ent, off_names, unk18, _ = HEADER.unpack_from(dec)
    if magic != MAGIC:
        raise ValueError(f'Invalid magic: {magic!r}')
    if size != len(dec):
        raise ValueError(f'header size {size} bytes, file size is {len(raw)}')
    if check_crc and struct.unpack_from('<I', raw, 0x0C)[0] != crc_of(dec):
        raise ValueError('CRC32 mismatch')
    
    entries = []
    for i in range (n):
        lba, fsize, p = ENTRY.unpack_from(dec, off_ent + i * ENTRY.size)
        start = off_names + p
        name = dec [start:dec.index (b'\0', start)].decode('ascii')
        entries.append(Entry(name, lba, fsize))
    return Table(entries, unk18)

def build(table: Table) -> bytes:
    n = len(table.entries)
    off_ent = HEADER.size
    off_names = off_ent + n * ENTRY.size
    
    entry_table, names = bytearray(), bytearray()
    for e in table.entries:
        entry_table += ENTRY.pack(e.lba, e.size, len(names))
        names += e.name.encode('ascii') + b'\0'
        if len(names) % 2:  #each name starts in even adresses
            names += b'\0'
            
    size = (off_names + len(names) + 15) & ~15 #the number is a multiple of 16
    dec = bytearray(size)
    HEADER.pack_into(dec, 0, MAGIC, n, size, 0, off_ent, off_names, table.unk18, 0)
    dec[off_ent:off_names] = entry_table
    dec[off_names:off_names + len(names)] = names
    
    raw = bytearray(xor_ff(dec))
    struct.pack_into('<I', raw, 0x0C, crc_of(dec)) #checksum on the raw file
    return bytes(raw)

def relayout(table: Table, first_lba: int = FIRST_LBA) -> int:
    """Rebuilds the LBAs contiguously in the current order. Returns the first free LBA."""
    lba = first_lba
    for e in table.entries:
        e.lba = lba
        lba += e.sectors
    return lba

def read_file(iso, e: Entry) -> bytes:
    iso.seek(e.lba * SECTOR)
    return iso.read(e.size)

def write_file(iso, e: Entry, data: bytes) -> None:
    """Overwrites a file in place. Same size only: the TBL stays as it is."""
    if len(data) != e.size:
        raise ValueError(f'{e.name} has {e.size} bytes, new data has {len(data)}')
    iso.seek(e.lba * SECTOR)
    iso.write(data)

def matches(e: Entry, name: str | None, ftype: str | None) -> bool:
    low = e.name.lower()
    if name:
        target = name.lower().replace('/', '\\')
        if low != target and not low.endswith('\\' + target):
            return False
    if ftype and not low.endswith('.' + ftype.lower().lstrip('.')):
        return False
    return True
    
#stuff for the terminal

def cmd_list(a):
    tbl = parse(open(a.tbl, 'rb').read())
    print(f'{"#":>4}  {"name":<28} {"LBA":>9} {"size":>12}')
    for i, e in enumerate(tbl.entries):
        print(f'{i:>4}  {e.name:<28} {e.lba:>9} {e.size:>12}')
    total = sum(e.size for e in tbl.entries)
    print(f'\n{len(tbl.entries)} files, {total:,} bytes, adress 0x18 = {tbl.unk18}')
    
def cmd_verify(a):
    raw = open(a.tbl, 'rb').read()
    ok = build(parse(raw)) == raw
    print('OK: exact byte-for-byte match' if ok else 'FAILED: reconstruction mismatch')
    return 0 if ok else 1

def cmd_extract(a):
    tbl = parse(open(a.tbl, 'rb').read())
    sel = [e for e in tbl.entries if matches(e, a.name, a.type)]
    with open(a.iso, 'rb') as iso:
        for e in sel:
            out = os.path.join(a.out, *e.name.split('\\'))
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(out, 'wb') as f:
                f.write(read_file(iso, e))
            print('extracted', e.name)
        print(f'{len(sel)} files are in {a.out}')
                
def cmd_put(a):
    tbl = parse(open(a.tbl, 'rb').read())
    sel = [e for e in tbl.entries if matches(e, a.name, None)]
    if len(sel) != 1:
        raise ValueError(f'{a.name!r} matches {len(sel)} files, expected 1')
    with open(a.file, 'rb') as f:
        data = f.read()
    with open(a.iso, 'r+b') as iso:  # r+b: read and write, without truncating
        write_file(iso, sel[0], data)
    print(f'{sel[0].name} written at LBA {sel[0].lba} ({len(data):,} bytes)')

def main():
    ap = argparse.ArgumentParser (description='SIREN.TBL: list, check, extract, and overwrite')
    sub = ap.add_subparsers(dest= 'cmd', required=True)
    p = sub.add_parser('list', help='lists the entries')
    p.add_argument('tbl')
    p.set_defaults(f=cmd_list)
  
    p = sub.add_parser('verify', help='read and rebuild; check for byte-identical output')
    p.add_argument('tbl')
    p.set_defaults(f=cmd_verify)
    
    p = sub.add_parser('extract', help='extracts the iso files')
    p.add_argument('tbl')
    p.add_argument('iso')
    p.add_argument('--out', default='Siren files')
    p.add_argument('--name', help='ex.: data01.pss or movie/data01.pss')
    p.add_argument('--type', help='ex.: pss, pac, tm2')
    p.set_defaults(f=cmd_extract)

    p = sub.add_parser('put', help='overwrite a file in the ISO (same size only)')
    p.add_argument('tbl')
    p.add_argument('iso')
    p.add_argument('name', help='ex.: data01.pss')
    p.add_argument('file')
    p.set_defaults(f=cmd_put)
    
    a = ap.parse_args()
    try:
        raise SystemExit(a.f(a) or 0)
    except (ValueError, OSError) as err:      #file or format error
        raise SystemExit(f'error: {err}') 
    
if __name__ == '__main__':
    main()

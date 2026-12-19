"""
voice_extract.py - extracts voice lines (and cutscene audio) as WAV

Needs two files from the SAME region:
  movie/dataNN.pss   holds the stage package (channel 0xBD, type 0x90)
  str/strNN.bin      all voice lines for the stage, packed back-to-back

Data path:
  PSS --(pss.stream 0x90)--> SLDI --(sldi.decompress)--> SirenGameData
  SirenGameData: +0x12 u16 record count, +0x1C u32 records offset
  record (8 bytes): u16 tag, u16 0, u32 offset  ->  tag 0x25 is the voice index
  index: u32 count, u32 names offset (relative to index), u32, u32,
         then {u32 name offset, s32 sector in strNN} per clip

strNN.bin format: stereo PS-ADPCM. Each 2048-byte sector holds 1024 bytes for
the left channel followed by 1024 for the right. No end markers: each clip runs
from its sector up to the start of the next one. Voices are 32 kHz (measured in PCSX2).
"""
from __future__ import annotations

import argparse
import os
import struct
import wave
from array import array

import pss
import sldi

SECTOR = 2048  # bytes per sector (left half + right half)
HALF = 1024    # bytes per channel in each sector
F0 = [0, 60, 115, 98, 122]
F1 = [0, 0, -52, -55, -60]


# --stage package and voice index

def records(gd: bytes) -> list[tuple[int, int]]:
    if len(gd) < 0x20 or gd[:13] != b'SirenGameData':
        raise ValueError('not SirenGameData')
    n = struct.unpack_from('<H', gd, 0x12)[0]
    off = struct.unpack_from('<I', gd, 0x1C)[0]
    if off + 8 * n > len(gd):
        raise ValueError('SirenGameData record table out of bounds')
    return [struct.unpack_from('<H2xI', gd, off + 8 * i) for i in range(n)]


def voice_index(gd: bytes) -> list[tuple[str, int]]:
    """Returns [(name, sector), ...] in index order."""
    ix = [o for tag, o in records(gd) if tag == 0x25]
    if not ix:
        raise ValueError('package missing voice index (tag 0x25)')
    base = ix[0]
    if base + 8 > len(gd):
        raise ValueError('voice index header out of bounds')
    cont, names = struct.unpack_from('<II', gd, base)
    if base + 16 + 8 * cont > len(gd):
        raise ValueError('voice index entries out of bounds')
    out = []
    for i in range(cont):
        no, sector = struct.unpack_from('<Ii', gd, base + 16 + 8 * i)
        a = base + names + no
        if a < 0 or a >= len(gd):
            raise ValueError(f'voice name offset out of bounds at entry {i}')
        end = gd.index(b'\0', a)
        out.append((gd[a:end].decode('latin1'), sector))
    return out


# --PS-ADPCM

def adpcm(buf: bytes) -> array:
    """Decodes a single channel: each 16-byte frame becomes 28 16-bit samples."""
    out = array('h')
    s1 = s2 = 0
    for i in range(0, len(buf) - 15, 16):
        shift = buf[i] & 0x0F
        filt = min(buf[i] >> 4, 4)
        f0, f1 = F0[filt], F1[filt]
        for b in buf[i + 2:i + 16]:
            for nib in (b & 0x0F, b >> 4):  # low nibble first
                if nib >= 8:
                    nib -= 16  # signed 4-bit: -8..7
                s = ((nib << 12) >> shift) + ((s1 * f0 + s2 * f1 + 32) >> 6)
                s = -32768 if s < -32768 else 32767 if s > 32767 else s
                out.append(s)
                s2, s1 = s1, s
    return out


def voice_to_wav(data: bytes, path: str, rate: int) -> float:
    usable = len(data) - (len(data) % SECTOR)
    data = data[:usable]
    left = b''.join(data[i:i + HALF] for i in range(0, usable, SECTOR))
    right_ = b''.join(data[i + HALF:i + SECTOR] for i in range(0, usable, SECTOR))
    L, R = adpcm(left), adpcm(right_)
    n_samples = min(len(L), len(R))
    L, R = L[:n_samples], R[:n_samples]
    stereo = array('h', b'\x00' * (4 * n_samples))
    stereo[0::2] = L
    stereo[1::2] = R
    with wave.open(path, 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(stereo.tobytes())
    return n_samples / rate if rate else 0.0


# --cmd stuff

def load(pss_path: str) -> list[tuple[str, int]]:
    with open(pss_path, 'rb') as f:
        blob = pss.stream(f.read(), pss.DATA)
    if not blob:
        raise ValueError(f'{pss_path} missing stage package (only present in data01-32)')
    gd = sldi.decompress(blob)
    if not gd.startswith(b'SirenGameData'):
        # films (data33-78) carry only a small SLDI that is not a stage package
        raise ValueError(f'{pss_path} has no stage package (only data01-32 do)')
    return voice_index(gd)


def cmd_list(a):
    voices = load(a.pss)
    for name, sector in voices:
        print(f'{sector:6}  {name}')
    print(f'{len(voices)} voices')


def cmd_extract(a):
    if a.rate <= 0:
        raise ValueError('--rate must be a positive number of Hz')
    voices = load(a.pss)
    with open(a.str, 'rb') as f:
        s = f.read()
    total = len(s) // SECTOR
    starts = sorted({sector for _, sector in voices}) + [total]
    for name, sector in voices:
        if sector < 0 or sector >= total:
            print(f'skipping {name}: sector {sector} is outside {a.str}')
            continue
        end = starts[starts.index(sector) + 1]  # runs up to the start of the next clip
        folder, file = os.path.split(name.replace('\\', '/'))
        if folder:
            os.makedirs(os.path.join(a.out, folder), exist_ok=True)
        dst = os.path.join(a.out, folder, os.path.splitext(file)[0] + '.wav')
        dur = voice_to_wav(s[sector * SECTOR:end * SECTOR], dst, a.rate)
        print(f'{dst} {dur:.2f} s')


def main():
    ap = argparse.ArgumentParser(description='Extract stage voice clips as WAV')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('list', help='show the stage voice index')
    p.add_argument('pss', help='stage movie/dataNN.pss')
    p.set_defaults(f=cmd_list)

    p = sub.add_parser('extract', help='save one WAV per clip')
    p.add_argument('pss', help='stage movie/dataNN.pss')
    p.add_argument('str', help='str/strNN.bin from the same stage and region')
    p.add_argument('-o', '--out', default='clips', help='output folder')
    p.add_argument('--rate', type=int, default=32000, help='sample rate (default 32000)')
    p.set_defaults(f=cmd_extract)

    a = ap.parse_args()
    try:
        raise SystemExit(a.f(a) or 0)
    except (ValueError, OSError) as err:
        raise SystemExit(f'error: {err}')


if __name__ == '__main__':
    main()

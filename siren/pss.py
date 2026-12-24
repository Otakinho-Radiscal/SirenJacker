"""
pss.py - PSS FMV reader

A PSS is an MPEG-2 Program Stream: a sequence of packets, each starting with
00 00 01 + a stream ID byte:

  BA  pack header: 14 bytes + (byte 13 & 7) stuffing; carries clock (SCR)
  BB  system header                 (standard packet: 6 bytes + length)
  E0  MPEG-2 video                  (standard packet)
  BD  private stream 1              (standard packet; holds game audio and data)
  BE  padding                       (standard packet)
  B9  program end

Standard packet: 00 00 01 <id>, u16 length (big-endian), then payload. In BD,
after the PES header (9 bytes + d[p+8]), 4 bytes identify the sub-stream:
  FF A0 00 00  audio
  FF 90 00 00  stage data (SLDI with SirenGameData, only in data01-32)

The audio stream starts with a Sony header:
  0x00  'SShd', u32 0x18
  0x08  u32 format (1 = 16-bit little-endian PCM)
  0x0C  u32 sample rate (48000)
  0x10  u32 channels (2)
  0x14  u32 interleave (0x200: alternating 512-byte blocks per channel)
  0x18  u32 loop start, u32 loop end (0xFFFFFFFF)
  0x20  'SSbd', u32 audio data size in bytes
  0x28  samples
"""
from __future__ import annotations

import argparse
import os
import struct
import sys
import wave
from array import array
from dataclasses import dataclass

AUDIO = 0xA0
DATA = 0x90


def packets(d: bytes):
    """Iterates over the PSS and yields (offset, type, subtype, payload) for each packet.
    subtype is only present for BD (0xA0 or 0x90); otherwise None."""
    p = 0
    n = len(d)
    while p < n - 6:
        if d[p:p+3] != b'\x00\x00\x01':  # not at a packet start: advance 1 byte
            p += 1
            continue
        sid = d[p+3]
        if sid == 0xBA:  # pack: fixed size + stuffing
            if p + 14 > n:
                break
            p += 14 + (d[p+13] & 7)
            continue
        if sid == 0xB9:  # program end
            return
        size = struct.unpack_from('>H', d, p+4)[0]
        end = min(p + 6 + size, n)
        if sid == 0xBD:
            if p + 9 > end:
                break
            q = p + 9 + d[p+8]  # skip PES header
            if q + 4 > end:
                break
            yield p, sid, d[q+1], d[q+4:end]  # strip the 4-byte FF xx 00 00
        else:
            yield p, sid, None, d[p+6:end]
        p = end


def stream(d: bytes, sub: int) -> bytes:
    """Joins the payload of all BD packets of a subtype in order."""
    return b''.join(body for _, sid, s, body in packets(d) if sid == 0xBD and s == sub)


def replace_stream(d: bytes, sub: int, new: bytes) -> bytes:
    """Writes new over the payload of the BD packets of a subtype, in order.
    The PSS keeps its size: leftover payload is filled with zeros."""
    out = bytearray(d)
    pos = 0
    for p, sid, s, body in packets(d):
        if sid != 0xBD or s != sub:
            continue
        start = p + 9 + d[p + 8] + 4  # same skip as packets(): PES header + FF xx 00 00
        chunk = new[pos:pos + len(body)]
        out[start:start + len(body)] = chunk + bytes(len(body) - len(chunk))
        pos += len(chunk)
    if pos < len(new):
        raise ValueError(f'stream 0x{sub:02X} holds {pos} bytes, new data has {len(new)}')
    return bytes(out)


def last_scr(d: bytes) -> float:
    """System Clock Reference (SCR) of the last pack, in seconds: approximates FMV duration."""
    k = d.rfind(b'\x00\x00\x01\xba')
    if k == -1 or k + 9 > len(d):
        raise ValueError('no valid pack header (SCR) found in PSS')
    b = d[k+4:k+9]
    # 33 bits across 5 bytes, separated by marker bits (always 1)
    scr = (((b[0] >> 3) & 7) << 30 | (b[0] & 3) << 28 | b[1] << 20 |
           (b[2] >> 3) << 15 | (b[2] & 3) << 13 | b[3] << 5 | b[4] >> 3)
    return scr / 90000  # the clock ticks at 90 kHz


@dataclass
class Audio:
    kind: int
    rate: int
    channels: int
    interleave: int
    size: int  # size declared in SSbd
    raw: bytes  # raw samples as stored on disc

    @property
    def seconds(self) -> float:
        denom = self.rate * self.channels * 2
        return self.size / denom if denom else 0.0


def parse_audio(a: bytes) -> Audio:
    if len(a) < 0x28 or a[:4] != b'SShd' or a[0x20:0x24] != b'SSbd':
        raise ValueError('audio stream missing SShd/SSbd header')
    kind, rate, ch, il = struct.unpack_from('<4I', a, 8)
    size = struct.unpack_from('<I', a, 0x24)[0]
    if kind != 1:
        raise ValueError(f'unsupported audio type {kind} (PCM only, type 1)')
    return Audio(kind, rate, ch, il, size, a[0x28:0x28+size])


def deinterleave(raw: bytes, channels: int, block: int) -> bytes:
    """Blocks [L L L ... R R R ...] -> interleaved samples [L R L R ...], just how WAV likes it."""
    step = block * channels
    if step <= 0:
        return b''
    raw = raw[:len(raw) - (len(raw) % step)]  # complete blocks only
    out = array('h', b'\x00' * len(raw))
    for c in range(channels):
        part = b''.join(raw[i + c*block:i + (c+1)*block] for i in range(0, len(raw), step))
        out[c::channels] = array('h', part)  # channel c goes into positions c, c+ch, c+2ch...
    if sys.byteorder == 'big':  # array uses native byte order; disc is little-endian
        out.byteswap()
    return out.tobytes()


def write_wav(path: str, au: Audio) -> None:
    with wave.open(path, 'wb') as w:
        w.setnchannels(au.channels)
        w.setsampwidth(2)
        w.setframerate(au.rate)
        w.writeframes(deinterleave(au.raw, au.channels, au.interleave))


def inputs(paths: list[str]) -> list[str]:
    """Accepts .pss files and folders (grabs the .pss files inside)."""
    out = []
    for p in paths:
        if os.path.isdir(p):
            out += sorted(os.path.join(p, n) for n in os.listdir(p) if n.lower().endswith('.pss'))
        else:
            out.append(p)
    return out


# --cmd stuff

def cmd_info(a):
    for path in inputs(a.pss):
        with open(path, 'rb') as f:
            d = f.read()
        count = {}
        for _, sid, sub, _ in packets(d):
            key = f'{sid:02X}' if sub is None else f'{sid:02X}/{sub:02X}'
            count[key] = count.get(key, 0) + 1
        au = parse_audio(stream(d, AUDIO))
        short = au.size - len(au.raw)  # missing bytes at the end
        print(f'{os.path.basename(path)}: {len(d):,} bytes')
        print('  packets: ' + ', '.join(f'{k}={v}' for k, v in sorted(count.items())))
        print(f'  audio: PCM {au.rate} Hz, {au.channels} ch, {au.interleave:#x} blocks, '
              f'{au.size:,} bytes = {au.seconds:.2f} s' + (f' (stream {short} bytes shorter)' if short else ''))
        print(f'  last SCR: {last_scr(d):.2f} s')


def cmd_wav(a):
    for path in inputs(a.pss):
        with open(path, 'rb') as f:
            d = f.read()
        au = parse_audio(stream(d, AUDIO))
        os.makedirs(a.out, exist_ok=True)
        dst = os.path.join(a.out, os.path.splitext(os.path.basename(path))[0] + '.wav')
        write_wav(dst, au)
        print(f'{dst}  {au.seconds:.2f} s')


def cmd_data(a):
    if os.path.isdir(a.pss):
        raise ValueError(f'{a.pss!r} is a directory, expected a .pss file')
    with open(a.pss, 'rb') as f:
        d = f.read()
    blob = stream(d, DATA)
    if not blob:
        raise ValueError('this PSS has no data stream (0x90)')
    with open(a.out, 'wb') as f:
        f.write(blob)
    print(f'{a.out}: {len(blob):,} bytes, starts with {blob[:4]!r}')


def cmd_put(a):
    import sldi
    with open(a.pss, 'rb') as f:
        d = f.read()
    with open(a.data, 'rb') as f:
        new = f.read()
    room = len(stream(d, DATA))
    out = replace_stream(d, DATA, sldi.fit(new, room))   # the SLDI must fill the stream
    with open(a.out, 'wb') as f:
        f.write(out)
    print(f'{a.out}: {len(new):,} bytes, padded to {room:,} ({room - len(new):,} bytes of 0x40)')


def main():
    ap = argparse.ArgumentParser(description='PSS: info, WAV audio, and stage data')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('info', help='packets, audio, and duration')
    p.add_argument('pss', nargs='+', help='.pss files or folders')
    p.set_defaults(f=cmd_info)

    p = sub.add_parser('wav', help='convert audio to WAV')
    p.add_argument('pss', nargs='+', help='.pss files or folders')
    p.add_argument('-o', '--out', default='.', help='output folder')
    p.set_defaults(f=cmd_wav)

    p = sub.add_parser('data', help='save stage data stream (SLDI)')
    p.add_argument('pss')
    p.add_argument('out')
    p.set_defaults(f=cmd_data)

    p = sub.add_parser('put', help='replace the stage data stream (keeps the PSS size)')
    p.add_argument('pss')
    p.add_argument('data', help='new SLDI')
    p.add_argument('out')
    p.set_defaults(f=cmd_put)

    a = ap.parse_args()
    try:
        raise SystemExit(a.f(a) or 0)
    except (ValueError, OSError) as err:
        raise SystemExit(f'error: {err}')


if __name__ == '__main__':
    main()

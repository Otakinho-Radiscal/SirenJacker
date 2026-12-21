#!/usr/bin/env python3
"""
msgtest.py - test displaying a stage message on screen without freezing gameplay (US, PCSX2 + PINE).

How the game opens a sign message (msg_open, 0x1C01A0 -> 0x1BC4D0):
  0x1EE6348 = 1                    (sub_1C0180(1), before opening)
  window 0x1EE62F0: +4 type, +0x10 .fnt pointer, +8 message index, +0 state = 0
  0x1E9CA14 + 4*msg = 0
  0x1A97DDC = 4                    <- "message mode" request: this is what freezes
Each frame, 0x168978 copies the request (DDC) to the current mode (0x1A97DDB) and,
when non-zero, skips gameplay updates.

Window (panel 1 = message, at 0x1EE6348 = window + 0x58):
  - 0x1BC510 draws the text with the opacity at +0xC, in any state;
    state 0 = fade in, 1 = idle, 2 = fade out, 3 = close panel
  - 0x1BC7C0 checks Cross/Circle only in state 1 and transitions to 2 (close)
State 4 is unused by the game: text stays on screen and buttons do not close it.

Tests:
  python msgtest.py status                  show mode, window, and stage .fnt
  python msgtest.py show 29                 open message 29 without message mode; buttons do not close
  python msgtest.py show 29 --x             same, as the game opens it (fade in; Cross closes)
  python msgtest.py fade                    close with fade out (state 2)
  python msgtest.py upload subtest.fnt      write a .fnt to RAM (default 0xF0000)
  python msgtest.py show 0 --fnt 0xF0000    show message 0 from that .fnt
  python msgtest.py hide                    close immediately (state 3)
  python msgtest.py resume                  with a sign open normally, clear mode (test B)
"""
from __future__ import annotations

import argparse
import socket
import struct

MODE = 0x1A97DDB              # u8, current mode (0 = gameplay, 4 = message)
MODE_REQ = 0x1A97DDC          # u8, requested mode
WIN = 0x1EE62F0               # text window: +0 state, +4 type, +8 msg, +0xC opacity, +0x10 .fnt
MSG_FLAG = WIN + 0x58         # u32, panel type (1 = message, 0 = none)
STILL = 4                     # unused game state: draws without fade or button dismiss
READ_FLAGS = 0x1E9CA14        # u32 per message, cleared on open
STAGE_FNT = 0x1A989B4         # u32, pointer to stage .fnt (sign text)
SCENE = 0x1A97DD4             # u16, loaded scene
FREE = (0x96000, 0x100000)    # zeroed across all six savestates, below program code

READ8, READ16, READ32, WRITE8, WRITE32 = 0, 1, 2, 4, 6


class Pine:
    def __init__(self, host: str = '127.0.0.1', port: int = 28011):
        self.s = socket.create_connection((host, port), timeout=2)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.s.close()

    def _recv(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self.s.recv(n - len(buf))
            if not chunk:
                raise OSError('PCSX2 closed the connection')
            buf.extend(chunk)
        return bytes(buf)

    def _call(self, payload: bytes) -> bytes:
        self.s.sendall(struct.pack('<I', 4 + len(payload)) + payload)
        size, status = struct.unpack('<IB', self._recv(5))
        rest = self._recv(size - 5)
        if status != 0:
            raise RuntimeError('PINE rejected the request (is a game running?)')
        return rest

    def u8(self, addr: int) -> int:
        return self._call(struct.pack('<BI', READ8, addr))[0]

    def u16(self, addr: int) -> int:
        return struct.unpack('<H', self._call(struct.pack('<BI', READ16, addr)))[0]

    def u32(self, addr: int) -> int:
        return struct.unpack('<I', self._call(struct.pack('<BI', READ32, addr)))[0]

    def w8(self, addr: int, value: int) -> None:
        self._call(struct.pack('<BIB', WRITE8, addr, value))

    def w32(self, addr: int, value: int) -> None:
        self._call(struct.pack('<BII', WRITE32, addr, value))

    def write_block(self, addr: int, data: bytes, per_msg: int = 4096) -> None:
        """Write many words: PINE accepts multiple commands in a single message."""
        data += b'\0' * (-len(data) % 4)
        words = struct.unpack(f'<{len(data) // 4}I', data)
        for i in range(0, len(words), per_msg):
            chunk = words[i:i + per_msg]
            self._call(b''.join(struct.pack('<BII', WRITE32, addr + 4 * (i + k), w)
                                for k, w in enumerate(chunk)))


def fnt_at(p: Pine, fnt: int) -> int:
    """Validate a .fnt header in RAM and return its message count."""
    a, b, c, n = (p.u32(fnt + off) for off in (0x14, 0x18, 0x1C, 0x20))
    if not (0 < n < 1000 and b % 200 == 0 and a < c):
        raise RuntimeError(f'does not look like a .fnt at {fnt:#x}')
    return n


def stage_fnt(p: Pine) -> tuple[int, int]:
    """Stage .fnt address and message count."""
    fnt = p.u32(STAGE_FNT)
    if not 0x100000 <= fnt < 0x2000000:
        raise RuntimeError(f'suspicious .fnt pointer ({fnt:#x}): are you in a stage?')
    return fnt, fnt_at(p, fnt)


def cmd_status(p: Pine, a) -> None:
    fnt, n = stage_fnt(p)
    print(f'scene {p.u16(SCENE)}; mode {p.u8(MODE)}, req {p.u8(MODE_REQ)}; flag {p.u32(MSG_FLAG)}')
    print(f'window: state {p.u32(WIN)}, type {p.u32(WIN + 4)}, msg {p.u32(WIN + 8)}, '
          f'opacity {p.u32(WIN + 0xC):#x}, fnt {p.u32(WIN + 0x10):#x}')
    print(f'stage .fnt at {fnt:#x}, {n} messages')


def cmd_upload(p: Pine, a) -> None:
    with open(a.file, 'rb') as f:
        data = f.read()
    if len(data) < 0x30 or struct.unpack_from('<I', data, 0x24)[0] != 0x30:
        raise RuntimeError(f'{a.file} does not look like a .fnt')
    if not (FREE[0] <= a.addr and a.addr + len(data) <= FREE[1]) or a.addr % 16:
        raise RuntimeError(f'use a 16-byte aligned address between {FREE[0]:#x} and {FREE[1]:#x} '
                           f'(file is {len(data)} bytes)')
    p.write_block(a.addr, data)
    back = b''.join(struct.pack('<I', p.u32(a.addr + k)) for k in range(0, 0x30, 4))
    if back != data[:0x30]:
        raise RuntimeError('readback does not match file')
    print(f'{a.file}: {len(data)} bytes written to {a.addr:#x}, {fnt_at(p, a.addr)} messages')


def cmd_show(p: Pine, a) -> None:
    if a.fnt is None:
        fnt, n = stage_fnt(p)
    else:
        fnt, n = a.fnt, fnt_at(p, a.fnt)
    if not 0 <= a.msg < n:
        raise RuntimeError(f'this .fnt has messages 0..{n - 1}')
    if p.u8(MODE):
        raise RuntimeError('already in message mode; close the text first')
    # same as msg_open, without requesting message mode (0x1A97DDC)
    p.w32(MSG_FLAG, 1)
    p.w32(WIN + 4, 1)
    p.w32(WIN + 0x10, fnt)
    p.w32(WIN + 8, a.msg)
    p.w32(READ_FLAGS + 4 * a.msg, 0)
    if a.x:
        p.w32(WIN, 0)  # last: state 0 fades in, then Cross closes
        print(f'opened message {a.msg} like the game, without message mode (Cross closes)')
    else:
        p.w32(WIN + 0xC, 0x80)  # full opacity, since there is no fade-in
        p.w32(WIN, STILL)
        print(f'opened message {a.msg} in state {STILL}: Cross should not close; use fade or hide')


def cmd_fade(p: Pine, a) -> None:
    if p.u32(WIN) in (2, 3):
        raise RuntimeError('window is already closing or closed')
    p.w32(WIN, 2)
    print('fade out (state 2)')


def cmd_hide(p: Pine, a) -> None:
    p.w32(WIN, 3)
    p.w32(MSG_FLAG, 0)
    print('window closed (state 3)')


def cmd_resume(p: Pine, a) -> None:
    if p.u32(WIN) != 1:
        raise RuntimeError('no open message: open a sign in-game and retry')
    p.w8(MODE, 0)
    print('cleared mode with message open; gameplay resumed and text still visible?')


def main():
    ap = argparse.ArgumentParser(description='test on-screen text without freezing gameplay')
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=28011)
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('status').set_defaults(f=cmd_status)
    s = sub.add_parser('show')
    s.add_argument('msg', type=int, help='message index in stage text (M029 = 29)')
    s.add_argument('--x', action='store_true', help='open like the game (Cross closes)')
    s.add_argument('--fnt', type=lambda v: int(v, 0), help='address of another .fnt in RAM')
    s.set_defaults(f=cmd_show)
    s = sub.add_parser('upload')
    s.add_argument('file', help='.fnt file to write to RAM')
    s.add_argument('--addr', type=lambda v: int(v, 0), default=0xF0000)
    s.set_defaults(f=cmd_upload)
    sub.add_parser('fade').set_defaults(f=cmd_fade)
    sub.add_parser('hide').set_defaults(f=cmd_hide)
    sub.add_parser('resume').set_defaults(f=cmd_resume)
    a = ap.parse_args()
    try:
        with Pine(a.host, a.port) as p:
            a.f(p, a)
    except ConnectionRefusedError:
        raise SystemExit('error: PCSX2 did not respond (is it open with PINE enabled?)')
    except (OSError, RuntimeError) as err:
        raise SystemExit(f'error: {err}')


if __name__ == '__main__':
    main()

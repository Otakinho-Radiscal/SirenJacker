"""
warp.py - jumps to any Siren (US, SCUS-97355) stage or cutscene in PCSX2 via PINE.

The game stores a pending next-scene ID at 0x1A97CB4 (u16, normally 0):
  - scene_select (0x20E9D0): if pending is non-zero, loads it instead of the
    requested scene and stores the requested one as pending;
  - scene end (0x20EE40): if pending is non-zero, promotes it to next scene.
Write the target scene ID and trigger a scene transition (Retry, Link Navigator
selection, or skipping a cutscene).

Scenes: 1-32 stages, 33-78 cutscenes, 79 = data/sc79.pac.

Usage:
  python warp.py          show current and pending scene
  python warp.py <id>     next scene transition goes to <id>
  python warp.py 0        cancel
"""
from __future__ import annotations

import argparse
import socket
import struct

CURRENT = 0x1A97CB2     # u16, current scene (last requested)
PENDING = 0x1A97CB4     # u16, pending next scene

READ16, WRITE16 = 1, 5  # PINE opcodes


class Pine:
    def __init__(self, host: str = '127.0.0.1', port: int = 28011):
        self.s = socket.create_connection((host, port), timeout=2)

    def close(self) -> None:
        self.s.close()

    def __enter__(self) -> Pine:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _recv(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self.s.recv(n - len(buf))
            if not chunk:
                raise OSError('PCSX2 closed the connection')
            buf.extend(chunk)
        return bytes(buf)

    def _call(self, payload: bytes) -> bytes:
        """Send [u32 size][payload] and return everything after the status byte."""
        self.s.sendall(struct.pack('<I', 4 + len(payload)) + payload)
        size, status = struct.unpack('<IB', self._recv(5))
        rest = self._recv(size - 5)
        if status != 0:
            raise RuntimeError('PINE rejected the request (is a game running?)')
        return rest

    def read16(self, addr: int) -> int:
        return struct.unpack('<H', self._call(struct.pack('<BI', READ16, addr)))[0]

    def write16(self, addr: int, value: int) -> None:
        self._call(struct.pack('<BIH', WRITE16, addr, value))


def scene_name(n: int) -> str:
    if n == 0:
        return 'none'
    if 1 <= n <= 32:
        return f'stage {n}'
    if 33 <= n <= 78:
        return f'cutscene data{n:02d}.pss'
    if n == 79:
        return 'scene 79 (sc79.pac)'
    return f'{n} (out of range)'


def main():
    ap = argparse.ArgumentParser(description='jump to any scene on the next transition')
    ap.add_argument('scene', nargs='?', type=int, help='1-32 stage, 33-78 cutscene, 79 sc79; 0 cancels')
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=28011)
    a = ap.parse_args()

    if a.scene is not None and not 0 <= a.scene <= 79:
        raise SystemExit('error: scene ID must be 1-79 (0 cancels)')
    try:
        with Pine(a.host, a.port) as p:
            if a.scene is not None:
                p.write16(PENDING, a.scene)
            print('current:', scene_name(p.read16(CURRENT)))
            print('pending:', scene_name(p.read16(PENDING)))
    except ConnectionRefusedError:
        raise SystemExit('error: PCSX2 did not respond (is it open with PINE enabled on the right port?)')
    except (OSError, RuntimeError) as err:
        raise SystemExit(f'error: {err}')
    if a.scene:
        print('now trigger a scene transition: Retry, Link Navigator, or skip the cutscene')


if __name__ == '__main__':
    main()

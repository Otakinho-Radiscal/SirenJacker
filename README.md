# SirenJacker

Tools to take apart and rebuild the files of **Forbidden Siren** (PS2), for
modding. Each tool reads one kind of file, lets you change what is inside and
writes it back in a form the game accepts.

## Before you start

- Python 3.10 or newer. No extra packages.
- Your own disc image of the game. This repository contains **no game data**.
- `SIREN.TBL`, copied out of the disc image with any ISO tool (7-Zip, for example).
- PCSX2 with PINE turned on, only for the live tools (`warp.py`, `msgtest.py`).

Run every tool from the repository folder as `python siren/<tool>.py`. Add `-h`
to any tool or command to see its options. Work on a **copy** of the disc image
when writing to it.

## How the game files fit together

```
disc image
└── SIREN.TBL              index of every file on the disc
    ├── movie/dataNN.pss   one per stage: the intro FMV AND the stage itself
    │     ├── video
    │     ├── audio        FMV soundtrack
    │     └── stage data   compressed (SLDI) stage package
    │           ├── models, textures, collision
    │           ├── stage text and its font
    │           ├── voice index and voice events
    │           └── sound-effect bank (short voices: shouts, grunts, breathing)
    ├── str/strNN.bin      gameplay voices, streamed while you play
    └── texture/*.pac      menus, archive and other packages
```

A stage loads in the background while its FMV plays, so one `dataNN.pss`
holds both. A `.pac` is just a name: inside it can be an SPD package, an image
package or compressed data, and the tools tell them apart by their first bytes.

## The tools

| Tool | Works on | Commands |
|---|---|---|
| `tbl.py` | the disc index: list, extract, write files back | `list`, `verify`, `extract`, `put` |
| `pss.py` | FMVs: info, audio, the stage data stream | `info`, `wav`, `data`, `put` |
| `sldi.py` | the compression of stage packages (Python library) | `compress()`, `decompress()` |
| `sirendata.py` | stage packages: read, swap records, rebuild (Python library) | `SirenData` |
| `spd.py` | SPD packages | `list`, `extract`, `pack`, `verify` |
| `imgpak.py` | image packages | `list`, `extract`, `pack`, `verify` |
| `fnt.py` | game text and its font | `info`, `sheet`, `label`, `text`, `pack` |
| `voice_extract.py` | a stage's voice clips, as WAV | `list`, `extract` |
| `warp.py` | *live, PCSX2*: jump to a stage or cutscene | `warp.py <scene>` |
| `msgtest.py` | *live, PCSX2*: your own text on screen during gameplay | `status`, `show`, `upload`, `fade`, `hide`, `resume` |

Every tool that rebuilds a file was tested on the original game files:
rebuilding without changes gives back the same bytes (the compressor gives a
different but equivalent stream). So the tools change only what you ask for.

## Examples

### Files on the disc

```sh
python siren/tbl.py list SIREN.TBL
python siren/tbl.py extract SIREN.TBL game.iso --name archive.pac --out files
python siren/tbl.py extract SIREN.TBL game.iso --type pss --out files
```

`extract` keeps the folders of the disc: `archive.pac` lands in
`files/texture/archive.pac`. To write a changed file back:

```sh
python siren/tbl.py put SIREN.TBL game_copy.iso archive.pac archive_new.pac
```

`put` only takes a file of the same size as the original; adding bigger or new
files is planned (`iso.py`).

### FMVs

```sh
python siren/pss.py info files/movie/data01.pss
python siren/pss.py wav files/movie -o wav                    # every FMV's audio as WAV
python siren/pss.py data files/movie/data01.pss data01.sldi   # the stage package, still compressed
python siren/pss.py put files/movie/data01.pss new.sldi data01_new.pss
```

`put` writes a new stage package into the FMV, which keeps its size; the new
package can be smaller than the old one, not bigger.

### Packages

```sh
python siren/spd.py list files/texture/archive.pac
python siren/spd.py extract files/texture/archive.pac archive    # -r also opens SPDs inside SPDs
python siren/spd.py pack archive archive_new.pac

python siren/imgpak.py list archive/02_arc_tex
python siren/imgpak.py extract archive/02_arc_tex arc_tex
python siren/imgpak.py pack arc_tex archive/02_arc_tex
```

Both `extract` commands write a `.json` manifest next to the parts, and `pack`
reads it back, so keep it in the folder. Images come out as raw PS2 data
(`.tm2.bin`); conversion to PNG is planned.

### Text

```sh
python siren/fnt.py info archive/01_arc_font
python siren/fnt.py text archive/01_arc_font archive.txt
#   ... edit archive.txt ...
python siren/fnt.py pack archive/01_arc_font archive.txt archive/01_arc_font
python siren/spd.py pack archive archive_new.pac
```

Each text file carries its own font, with only the letters it uses. `fnt.py`
reads the letters through a glyph dictionary (`glyphs_us.json`, or `-d`). The
first time, `sheet` draws the letters of a file to a PNG and `label` tells the
tool which character each one is; after that, `text` writes readable text.
Letters the dictionary does not know come out as `{?N}`. A ready-made
dictionary will come with the complete program.

`pack` builds the file again from the edited text. If you use a letter that
file never had, give it other files to borrow it from with `-g`:

```sh
python siren/fnt.py pack archive/01_arc_font archive.txt new_font -g files/movie/data01.pss
```

`info`, `text` and `-g` also accept a `dataNN.pss` and read the stage text in it.

### Voices

```sh
python siren/voice_extract.py list files/movie/data01.pss
python siren/voice_extract.py extract files/movie/data01.pss files/str/str01.bin -o voices01
```

Use the `strNN.bin` of the same stage number and the same region as the FMV.

### Stage packages

Stage packages are edited from Python. A package is a list of records, each
with a tag:

| Tag | Record |
|---|---|
| `0x0A` | stage text (same format as the `.fnt` files) |
| `0x1E` | sound-effect bank, including the playable character's short voices |
| `0x23` | voice events: which line plays for which situation |
| `0x25` | voice index: where each clip sits in `strNN.bin` |

This puts the Japanese sound-effect bank (and with it the Japanese shout) into
the US stage 1:

```python
import sys; sys.path.insert(0, 'siren')
import sldi, sirendata

us = sirendata.SirenData(sldi.decompress(open('data01_us.sldi', 'rb').read()))
jp = sirendata.SirenData(sldi.decompress(open('data01_jp.sldi', 'rb').read()))
us.put(0x1E, jp.get(0x1E))
open('data01_new.sldi', 'wb').write(sldi.compress(us.build()))
```

`build()` lines the records up again and updates the header and its checksum.
Then `pss.py put` and `tbl.py put` take it back to the disc image.

### Live tools (PCSX2)

```sh
python siren/warp.py 8            # the next stage change goes to stage 8
python siren/warp.py 0            # cancel

python siren/msgtest.py upload my_text.fnt         # a .fnt made with fnt.py pack
python siren/msgtest.py show 0 --fnt 0xF0000       # message 0, game keeps running
python siren/msgtest.py hide
```

`warp.py` takes 1–32 for stages and 33–78 for cutscenes.

## Planned

- `iso.py`: add new or bigger files at the end of the disc image and update the index.
- Images to PNG and back; models out to a format Blender can open.
- One program that bundles all the tools, with glyph dictionaries for the US
  and Japanese text.
- Support for more releases of the game.

## Notes

The reverse-engineering notes (file formats, memory addresses, how the game
plays its voices) are kept in a separate document.

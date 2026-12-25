# Contributors

People outside the project whose work is in the product. Listed by first contribution.

Releases are published from a private working repo (see `CONTRIBUTING.md`). Pull requests have been
merged here since August 2026. Earlier outside work was ported by hand, and before v1.6.1 that left
no trace in the commit history, so this file keeps the record.

---

### Héctor Zelaya, [@nuxero](https://github.com/nuxero)

The largest external contribution to this project, across three releases.

- **[PR #1](https://github.com/TwelveTake-Studios/reaper-mcp/pull/1)** and
  [issue #2](https://github.com/TwelveTake-Studios/reaper-mcp/issues/2) - diagnosed the broken
  call paths behind `create_midi_item`, `add_midi_note`, `add_midi_notes_batch`,
  `get_midi_notes`, `get_item_info`, all six `set_item_*` tools and `get_track_peak`, which were
  calling raw REAPER API names that fell through to a generic fallback unable to resolve
  track/item/take pointers. Contributed several of the fixes and tools. Shipped in **v1.3.1**.
- **[PR #6](https://github.com/TwelveTake-Studios/reaper-mcp/pull/6)** - the ReaEQ band API and
  tool design behind `find_eq`, `get_eq_bands`, `set_eq_band`, `get_eq_band_enabled` and
  `set_eq_band_enabled`, including the dB to normalized gain mapping. Shipped in **v1.4.0**.
- **[PR #7](https://github.com/TwelveTake-Studios/reaper-mcp/pull/7)** - the Nix flake dev
  shell (`flake.nix`), pinning Python and managing a virtualenv via `nix develop` or direnv.

### [@freke70](https://github.com/freke70)

- **[Issue #3](https://github.com/TwelveTake-Studios/reaper-mcp/issues/3)** - independently
  diagnosed the same MIDI call-path bugs as PR #1, plus the module-level `__name__` override
  that stopped `python reaper_mcp_server.py` from starting at all. Shipped in **v1.3.1**.

### [@SNChicago](https://github.com/SNChicago)

- **[PR #9](https://github.com/TwelveTake-Studios/reaper-mcp/pull/9)** - found that
  `track_fx_get_list` returned a full track-info payload instead of the documented FX array, so
  callers had no FX index to address and no way to distinguish a bypassed plugin from an active
  one, and contributed the dedicated bridge handler that fixes it. Also found that
  `create_project`'s `name` parameter was never used, and that the call it gated saved an
  untitled project. Shipped in **v1.6.1**, along with a wider audit the report prompted.

### [@incloon](https://github.com/incloon)

- **[Issue #17](https://github.com/TwelveTake-Studios/reaper-mcp/issues/17)** - found that the
  bridge's JSON decoder had no handler for `\uXXXX`, so the backslash was dropped and the
  digits survived as literal text: every non-ASCII character the server sent was destroyed on
  its way into REAPER, and the call still reported success. Identified the exact line, the
  reason it fails, and the damage downstream, including the unopenable media paths written
  into the project file. Also reported the second half, that responses were read with the
  machine's ANSI codepage instead of UTF-8. Shipped in **v1.7.1**.

### [@adavius-oss](https://github.com/adavius-oss)

- **[Issue #18](https://github.com/TwelveTake-Studios/reaper-mcp/issues/18)** - found that
  `insert_audio_file` could put the file on a different track from the one asked for and
  then report that no item had been created, so a retry left a duplicate. Supplied the
  one-line fix, running action 40914 once the target track is selected, already tested on a
  six-line dialogue alternating between two tracks. Shipped in **v1.7.6**.

### [@gitickle](https://github.com/gitickle)

- **[Issue #20](https://github.com/TwelveTake-Studios/reaper-mcp/issues/20)** - found that a
  sine-wave volume envelope drawn with `add_envelope_point` ended up entirely silent, traced it
  to the tool describing values as 0.0-1.0 while the bridge passed them to REAPER unconverted,
  and supplied a reproduction and a prompt that works around it. Shipped in **v1.9.0**.

### Artem Kolos, [@tipharez-allmighty](https://github.com/tipharez-allmighty)

- **[PR #30](https://github.com/TwelveTake-Studios/reaper-mcp/pull/30)** - made
  `get_item_info`, `get_track_items` and `get_selected_items` report where an audio item's recording
  is on disk and which part of it plays. Ships in **v1.14.0**.
- **[PR #28](https://github.com/TwelveTake-Studios/reaper-mcp/pull/28)** - added
  `get_project_file_fx` and `import_fx_from_project`, which bring an FX, or a track's whole chain,
  with its settings from another saved project into the open one, with a new bridge function, lupa
  tests and a live check on Linux. Ships in **v1.13.0**.
- **[PR #27](https://github.com/TwelveTake-Studios/reaper-mcp/pull/27)** - found that
  `get_track_fx_chunk` could not see CLAP, LV2, AU or other non-VST plugins, so every FX after
  one came back at the wrong index, and rewrote the bridge's chain reader to follow REAPER's own
  layout, with lupa tests and a live check on Linux. Shipped in **v1.12.0**.
- **[PR #26](https://github.com/TwelveTake-Studios/reaper-mcp/pull/26)** - added
  `track_fx_copy_to_track`, which copies or moves an FX with its settings to another track and
  checks the FX and both tracks exist before it does. Shipped in **v1.12.0**.

### Vishal Habib, [@vishalhabib99](https://github.com/vishalhabib99)

- **[PR #31](https://github.com/TwelveTake-Studios/reaper-mcp/pull/31)** - found that eleven optional
  number arguments, in `insert_track`, `render_project`, `render_region`, `measure_loudness` and
  `measure_spectrum`, listed null as their default and then refused it, and made them accept it, with
  tests. Shipped in **v1.17.1**.

---

## Work in forks that this project has benefited from

Nobody below opened a PR or an issue here. Their work was found by going and looking, which is
the only reason it is credited at all, and is a reason to keep looking.

### Lee Saenz, [@fadelabs](https://github.com/fadelabs)

An independent audit of this project in the MIT-licensed
[fadelabs/reaper-mcp](https://github.com/fadelabs/reaper-mcp) fork, written up in
`AUDIT-FIXES.md`. It found **four of the bugs fixed in v1.6.1 before this project did**, and
specified the fixes rather than only reporting symptoms:

- `track_fx_get_list` returning track info instead of an FX list, naming `GetTrackFXList` as the
  fix and the exact `TrackFX_GetCount` + `TrackFX_GetFXName` + `TrackFX_GetEnabled` per-FX shape
  that shipped here.
- `create_project`'s `name` parameter being inert, with the recommendation to remove it, which
  is what v1.6.1 did.
- `insert_audio_file` needing a real bridge handler. His fork's handler is called
  `InsertAudioFile`, the same name this one now uses, written six weeks earlier.
- The shifted-argument track naming bug, reported against `insert_track`, whose remaining
  unfixed cases here were `create_bus` and `add_parallel_compression`.

His fork also carries security work on the HTTP bridge, JSON decoder depth and size guards, and
request-id collisions. The v1.6.1 implementations were written independently, but the diagnoses
were his first. @SNChicago credited this fork in PR #9, which is how it was found.

### Caio Lins, [@caio-soundraw](https://github.com/caio-soundraw)

Identified the macOS bridge-path failure in **February 2026**, six months before v1.6.1 fixed
it. His fork works around it with a wrapper resolving
`~/Library/Application Support/REAPER/Scripts/mcp_bridge_data` and logging the resolved
directory and whether it exists, which is the same path and the same diagnostic v1.6.1 builds
into the server. He also independently diagnosed and fixed the MIDI call-path bugs, reaching
the same time-based `InsertMIDINote` and `CreateMIDIItem` routing that shipped in v1.3.1.

### Kaan Özkan, [@ozzaii](https://github.com/ozzaii)

- **[Issue #22](https://github.com/TwelveTake-Studios/reaper-mcp/issues/22)** - reported that
  the bridge's start message opened REAPER's console on every launch once REAPER started the
  bridge by itself, which musicians read as an error, and gave the fix: the two lines to change
  and the existing `REAPER_MCP_DEBUG` switch to put them behind. Shipped in **v1.9.3**.

- **[Issue #23](https://github.com/TwelveTake-Studios/reaper-mcp/issues/23)** - reported that a
  tool call could hang until it timed out because the bridge deleted a request file before the
  server had written the request into it, showed it happening in the macOS file-system log, and
  gave the fix: leave a request file the bridge reads empty for a later pass. Shipped in **v1.9.4**.

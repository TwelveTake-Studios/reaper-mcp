# Changelog

All notable changes to TwelveTake REAPER MCP are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.18.0] - 2026-12-30

**This release needs the 1.18.0 bridge. After you update, run
`uvx twelvetake-reaper-mcp@1.18.0 --install-bridge`, or `twelvetake-reaper-mcp --install-bridge` if you
installed with pip.** If REAPER is running the 1.7.8 bridge or later, you do not have to do anything in
REAPER. If you installed the bridge with ReaPack, synchronize your packages instead. Until the bridge is
updated, every tool answers with what to do.

### Added
- **Every open project, not only the one in front.** `list_open_projects` lists the projects in REAPER's
  tabs, and `switch_project` brings one to the front by name. From then on edits stay with that song: if
  you bring another tab to the front, the next edit is refused instead of changing the wrong song.
- **Like levels across an album.** `measure_projects` measures the master mix of every open song the same
  way and shows how far apart they are. `match_projects` works out the master fader change that brings them
  to like levels, by their loudest passages or by the whole song, without passing the true peak limit you
  set. It changes nothing until you ask it to.
- **Drum plugin outputs on their own tracks.** `split_instrument_outputs` puts a multi-output instrument's
  outputs, such as kick, snare and toms, on their own tracks in a bus folder, reports each output's level
  and leaves out the silent ones.
- **Album sets.** `save_project_set` saves the list of open projects to one file, and `open_project_set`
  opens them all again, each in its own tab.
- **MP3 files.** `render_project` and `render_region` make an MP3 when the file name ends in `.mp3`, at 320 kbps
  unless you choose another rate (`REAPER_MP3_KBPS`). A project already set to render MP3 keeps its own MP3
  settings.
- **Plugins offline.** `track_fx_set_offline` takes a plugin offline and brings it back. Offline it keeps its
  settings and gives back its memory, which matters with several drum samplers or many songs open.

### Changed
- **Reverse reverb.** `add_reverse_reverb` now ends each swell exactly where the singing starts, then fades it
  under the voice. Before, the swell peaked 0.8 seconds early. It works from the track's finished sound, so amp
  sims, tuning and other plugins are heard in the swell, and it fits itself to the song: a swell lasts one bar
  at the song's tempo, and each sits the same distance under its own line. A faint pickup before the first word
  no longer catches the swell. It also works on other parts, such as a guitar coming in.

### Fixed
- **Switched-off FX chains.** When a track's whole FX chain was switched off, its plugins were still listed
  as on. `track_fx_get_list` and `get_project_summary` now say so (`chain_bypassed`), and
  `track_fx_set_enabled` with `fx_index` -1 switches the chain on or off.
- **Removing a large plugin.** Removing a plugin that takes more than five seconds to unload, such as a
  drum sampler, reported a timeout although REAPER had removed it. Removing a plugin or a track, undo and
  redo now wait as long as adding a plugin does (`REAPER_FX_LOAD_TIMEOUT`).
- **ReaEQ master gain.** `set_eq_band` with `bandtype` -1 set the wrong level: 0 dB came out as -11.1 dB. The
  gain you ask for is now the gain ReaEQ shows, and `get_eq_bands` reports it as `gain_db`.
- **Loudness of a track with a sidechain.** `measure_loudness` and `measure_tracks` counted the signal that
  feeds a compressor's sidechain as part of the track, so a bass ducked by the kick measured much louder than
  it plays. They now measure the channels you hear.
- **Stems from a project with two render formats.** A project set to write a second file, such as an MP3
  beside the WAV, made `render_stems`, `render_regions` and `add_reverse_reverb` fail. They now write their
  WAV files and leave the project's formats as they were. `render_project` now writes only the file you name.
- **Oversampling lost on import.** `import_fx_from_project` brought a plugin over with its oversampling switched
  off, so a limiter could let true peaks past its ceiling. The setting now comes with the plugin.
- **REAPER busy saving.** While REAPER saved a large project, a tool could fail and say the bridge was not
  running. Tools now wait for REAPER to finish (`REAPER_BUSY_TIMEOUT`), and say it is busy if it takes longer.
- **Measuring the master with tracks.** `measure_tracks` refused -1, the master. It now measures the master
  beside the tracks you list.

## [1.17.1] - 2026-12-25

The bridge has not changed. If REAPER is running the 1.17.0 bridge, you do not have to update it.

### Fixed
- **Optional settings sent as null.** Eleven optional numbers, such as the start and end times in
  `measure_loudness`, were listed with null as their default, but a call that sent null failed before
  it reached REAPER. Null now works the same as leaving the setting out. The settings are in
  `insert_track`, `render_project`, `render_region`, `measure_loudness` and `measure_spectrum`.
  *(Contributed by Vishal Habib, [@vishalhabib99](https://github.com/vishalhabib99), in
  [PR #31](https://github.com/TwelveTake-Studios/reaper-mcp/pull/31).)*
- **Default track name.** `insert_track` listed null as the default for `name` and then refused it. The
  default is now an empty name.

## [1.17.0] - 2026-12-22

**This release needs the 1.17.0 bridge. After you update, run
`uvx twelvetake-reaper-mcp@1.17.0 --install-bridge`, or `twelvetake-reaper-mcp --install-bridge` if you
installed with pip.** If REAPER is running the 1.7.8 bridge or later, you do not have to do anything in
REAPER. If you installed the bridge with ReaPack, synchronize your packages instead. Until the bridge is
updated, every tool answers with what to do.

### Added
- **Reverse reverb in one step.** `add_reverse_reverb` adds a swell of reversed reverb that rises into
  the first word of each vocal line you name and hands off to the voice. It opens from dark to bright as
  it comes, then falls away quickly after the word while its center drops, so the tail wraps around the
  voice instead of covering it. It finds where each word really starts from the audio, sets the swell
  just under the vocal, and uses only REAPER's own plugins. It is one undo step, and every setting can
  be changed.
- **High-pass and low-pass with ReaEQ.** `set_eq_band_type` turns a ReaEQ band into a high pass, low
  pass, notch or any other ReaEQ type and switches it on or off, so a ReaEQ the assistant adds can cut
  lows and highs. `get_eq_bands` now says each band's type and whether it is on.
- **Channel count.** `set_track_channels` sets how many channels a track carries, such as 32 for a drum
  plugin's separate outputs, so each drum can be routed to its own track. `get_track` reports it.
- **Folders.** `get_track` and `get_project_summary` say which folder each track sits in and how deep.

### Changed
- **Plugin positions.** Adding a plugin answers with its position in the chain (`fx_index`), as the
  descriptions said it would.
- **Streaming ceiling.** The mastering chain's note recommends a ceiling of about -1 dB for streaming, the
  level most streaming services ask for, instead of -0.3 dB.
- **ReaEQ bandwidth.** `set_eq_band` describes its third setting as bandwidth in octaves, which is what
  ReaEQ uses, and says that 1.9 gives a high or low pass with no peak at its cutoff.

### Fixed
- **Measurements that came back stale.** With REAPER's option to skip likely-silent files turned on,
  measuring a track with no items of its own, such as a drum plugin's separate outputs, could return the
  previous measurement or fail.
- **Plugins that were not found.** Adding a plugin by a name REAPER does not know answered as if it had
  worked. It now says so and points to `list_installed_fx`.
- **MIDI sends.** The sends REAPER 7.78 makes when it builds MIDI routing to a drum or sampler plugin
  showed as "mode 8". They now read as "pre-receive", and `set_send` can set that mode.
- **Switches and -inf.** `set_fx_param` said a switch set to "On", or a level set to "-inf dB", had not
  matched when it had.
- **Near-silent tracks.** A track carrying only faint noise, such as an amp sim's hiss, got full loudness
  figures. It now measures as silent, with its peak still shown.

## [1.16.0] - 2026-12-20

**This release needs the 1.16.0 bridge and an updated TwelveTake MCP Analyzer. After you update,
run `uvx twelvetake-reaper-mcp@1.16.0 --install-bridge`, or `twelvetake-reaper-mcp --install-bridge`
if you installed with pip; it installs both.** If REAPER is running the 1.7.8 bridge or later, you
do not have to do anything in REAPER. If you installed the bridge with ReaPack, synchronize your
packages instead. Until the bridge is updated, every tool answers with what to do.

### Added
- **Tempo and time signature changes.** `add_tempo_marker`, `set_tempo_marker` and
  `delete_tempo_marker` change the tempo, the time signature or both, at a bar or at a time, with a
  gradual ramp if asked. With `ramp_to_bpm` and `ramp_to_bar`, `add_tempo_marker` makes a whole
  gradual change in one step, such as speeding up from bar 5 to reach 160 BPM at bar 9. A tempo
  change moves the clips after it and can change their length and speed, as it does when you
  change the tempo by hand, so each answer lists every clip that moved or changed. With
  `keep_audio_in_place`, audio clips stay where they are while MIDI follows the new tempo.
- **Bars and seconds.** `convert_position` converts between them through every tempo and time
  signature change. `add_regions` marks many sections in one step, by bars or by seconds.
- **Finding a song's sections.** `summarize_midi_by_bar` goes through a track's MIDI bar by bar:
  the notes or drums played, the lowest and highest note, how hard they're played, and the bars
  where the pattern changes, which is where sections usually start.
- **Metronome and ripple editing.** `set_metronome` turns the click on or off, and
  `set_ripple_editing` sets ripple editing to off, one track or all tracks. With nothing given, each
  reports the current setting.
- **Stems and section files.** `render_stems` renders one WAV file per track with each track's own
  effects and fader, or through the master's processing as well. `render_regions` renders the
  master mix of each region to its own file, named after the region. Every file is checked for
  silence.
- **Song details in the files.** `set_render_metadata` sets the title, artist, album, year, genre,
  track number, ISRC and comment that REAPER writes into the WAV, MP3 and FLAC files it renders,
  and turns on REAPER's "Embed metadata" option. `get_render_metadata` shows what is set.
- **Setups you reuse.** `save_fx_chain`, `load_fx_chain` and `list_fx_chains` save and load FX
  chains with every plugin's settings. `save_track_template`, `apply_track_template` and
  `list_track_templates` do the same for tracks, folders included.
- **Measuring every track at once.** `measure_tracks` measures many tracks in one pass instead of
  one at a time, with `measure_loudness`'s figures for each, and `measure_spectrum`'s when asked.
- **Tool groups.** `REAPER_MCP_TOOL_GROUPS` chooses which groups of tools the assistant sees:
  tracks, mixing (FX, sends and presets), midi, editing (items, takes and selection), markers
  (markers, regions, tempo and the metronome), automation and delivery (rendering and measuring).
  The project, transport and undo tools are always on, and the default is every group. Some AI
  apps accept only a limited number of tools, and turning off the groups you don't use keeps
  REAPER MCP under that limit.

### Changed
- **Bars in markers and regions.** `add_marker` and `add_region` take bar numbers as well as
  seconds. `get_tempo` gives each tempo marker's bar, and the new time signature where one
  changes, with the same field names the new tempo tools use.

### Fixed
- **Timeouts while importing plugins.** When `import_fx_from_project` ran out of time loading
  several plugins, its answer named the wrong setting to raise. It now names
  `REAPER_FX_LOAD_TIMEOUT`.

## [1.15.0] - 2026-12-17

**This release needs the 1.15.0 bridge. After you update, run
`uvx twelvetake-reaper-mcp@1.15.0 --install-bridge`, or `twelvetake-reaper-mcp --install-bridge` if
you installed with pip.** If REAPER is running the 1.7.8 bridge or later, you do not have to do
anything in REAPER. If you installed the bridge with ReaPack, synchronize your packages instead.
Until the bridge is updated, every tool answers with what to do.

### Added
- **Mixing with the plugins you own.** The assistant could set REAPER's own EQ band by band, but saw
  every other plugin's controls as numbers from 0 to 1. `get_fx_params` reads a plugin's controls
  with the values the plugin shows ("-6.0 dB", "4:1", "On"), and `set_fx_param` sets a control by
  its name to the value it should show, then reads it back and reports what the plugin took. Both
  work for any plugin, on a track or on an item. `list_installed_fx` lists the plugins installed in
  REAPER, so the assistant suggests ones you have.
- **Checking the routing.** The assistant could create sends but not see them afterward.
  `get_track_sends` lists every send, receive and hardware output with where it goes, its level,
  pan, mute and pre- or post-fader mode, and `set_send` changes any of them.
- **Editing clips.**
  - `remove_silence` cuts the quiet stretches out of a clip or a whole track. It keeps a little sound
    on each side of every cut, fades the new edges, and can close the gaps.
  - `normalize_items` brings clips to a peak, RMS or loudness (LUFS) level, one at a time or
    together, and can show the change before making it. It sets the clip's volume and leaves the
    audio files alone.
  - `set_item_rate` changes speed and pitch, and adjusts the clip's length so all of it still plays.
  - `reverse_items` plays clips backwards, `glue_items` joins clips into one, and `render_item_fx`
    prints a clip's effects into a new take and keeps the original.
  - `split_item` splits at a list of positions in one call, and `set_item_fade_in` and
    `set_item_fade_out` set REAPER's fade shapes as well as their lengths.

### Fixed
- **Closing a project while REAPER shows a message.** REAPER 7.86 can crash when a project tab is
  closed while one of its messages is open. `run_action` and `run_action_by_name` now refuse an
  action that closes a project while a message is open, and name the message. On macOS and Linux
  this check needs the SWS extension.
- **Measurements asked for together.** When the assistant asked for several measurements at once, the
  later ones could report a timeout while REAPER was still working on the earlier ones. Each one now
  waits its turn, and its time limit starts when its turn comes.
- **Adding a plugin that takes a while to load.** Adding a large plugin, such as an amp simulator,
  could report a failure after 5 seconds even though the plugin loaded. Adding and copying plugins now
  waits up to 60 seconds (`REAPER_FX_LOAD_TIMEOUT`). If a plugin takes even longer, the tool checks the
  FX chain and reports the plugin as added once it is there.
- **Measuring a silent track.** `measure_loudness` and `measure_spectrum` reported a silent track as a
  true peak of -316 dB. They now say the track is silent.
- **Measuring a hard-panned track.** `measure_spectrum` left out correlation and balance without saying
  why when only one channel carries sound. It now says so.
- **How long a track plays.** Both measurement tools now report `audible_seconds`, how long the track
  plays in the measured range, and add a note when it plays for less than half of it, so a guitar that
  only plays in the intro is not mistaken for a quiet one. `REAPER_MEASURE_AUDIBLE_DB` (default -60)
  sets the level that counts as playing.

## [1.14.3] - 2026-12-16

**This release needs the 1.14.3 bridge. After you update, run
`uvx twelvetake-reaper-mcp@1.14.3 --install-bridge`, or `twelvetake-reaper-mcp --install-bridge` if
you installed with pip.** If REAPER is running the 1.7.8 bridge or later, you do not have to do
anything in REAPER. If you installed the bridge with ReaPack, synchronize your packages instead.
Until the bridge is updated, every tool answers with what to do.

### Changed
- **Plugins start at factory settings.** `add_eq`, `add_compressor`, `add_limiter`,
  `track_fx_add_by_name`, `take_fx_add_by_name` and `find_eq` loaded the default preset saved in
  REAPER for the plugin, so a saved EQ default could already cut the lows and highs before the
  assistant set a band. Every plugin the assistant adds now starts at the plugin's factory settings.
  A plugin already on the track is not changed.

### Fixed
- **Rendering a range with no sound.** When a project's render settings skip files that are likely
  silent, rendering a range with no sound opened REAPER's "Nothing to render!" message, and REAPER
  MCP stopped responding until someone clicked OK. `render_project` and `render_region` now write
  the file and report that it is silent.
- **Renders added to the project.** When a project's render settings add rendered files to the
  project, every render from `render_project` or `render_region` put the file on a new track. Renders
  no longer change the project. In both cases the project's render settings stay as they were.

## [1.14.2] - 2026-12-14

**This release needs the 1.14.2 bridge. After you update, run
`uvx twelvetake-reaper-mcp@1.14.2 --install-bridge`, or `twelvetake-reaper-mcp --install-bridge` if
you installed with pip.** If REAPER is running the 1.7.8 bridge or later, you do not have to do
anything in REAPER. If you installed the bridge with ReaPack, synchronize your packages instead.
Until the bridge is updated, every tool answers with what to do.

### Added
- **`track_fx_set_oversampling`** sets the oversampling of an FX plugin, from off to about 768 kHz.
  A limiter such as ReaLimit can let true peaks pass its ceiling, and oversampling brings them much
  closer to it. `track_fx_get_list` now reports the oversampling level of each plugin that has it
  turned on.
- **Mixing by song section.** The server now tells the assistant to treat your markers and regions as
  the sections of the song. See "Mixing by Song Section" in the README.

### Changed
- **`create_bus` now routes its source tracks only to the bus.** Before, the tracks also stayed
  routed to the master or their parent folder, so their audio reached the mix twice. If you want a
  parallel bus, pass `keep_direct=True`.

### Fixed
- **Actions on offline audio files.** By default, REAPER takes audio files offline when you switch to
  another program. If `run_action` then ran Glue or Freeze, REAPER removed the item from the project
  without reporting an error. Stems rendered as silence, and Apply FX, Normalize and Reverse stopped
  at a message in REAPER. `run_action` and `run_action_by_name` now bring the project's audio files
  back online before they run an action. When an action renders, glues or freezes, they also list any
  audio file that REAPER cannot find in `missing_files`.
- **Sidechain setup on a track that already has sends.** REAPER numbers a track's sends by the
  position of their destination tracks, but `setup_sidechain_send` and `setup_sidechain_compression`
  assumed that the new send was the last one. When it was not, they reported a failure after
  applying the sidechain's level and channels to a different send.
- **Send levels on a track with a hardware output.** `set_send_volume`, `add_parallel_compression`
  and the sidechain tools could change the level of the hardware output instead of the send.
- **Long actions.** `run_action` returned a timeout after 5 seconds, while REAPER continued the
  action. Actions that render, glue, freeze or normalize now have as much time as `render_project`:
  600 seconds, or the number of seconds in `REAPER_RENDER_TIMEOUT`.
- **New volume, pan and width envelopes.** Depending on a REAPER preference, creating one of these
  envelopes moves the track's current setting into the envelope's first point and resets the track's
  control. `add_envelope_point` now reports this in `moved_from_track`, and a note explains when the
  new point has replaced that setting.
- **Width envelopes on the wrong track.** When `add_envelope_point` created a Width or Width (Pre-FX)
  envelope, REAPER could add it to the track you last used instead of the requested track, and the
  tool returned an error. The envelope is now created on the requested track.
- **Slow renders.** When the project's render speed setting slows a render, `render_project` and
  `render_region` now report the setting in `render_speed`, and a note explains where to change it.
- **Sends that do not exist.** The tools that change a send now return an error when the track has no
  send with that index. Before, they reported success.

## [1.14.1] - 2026-12-14

**This release needs the 1.14.1 bridge. After you update, run
`uvx twelvetake-reaper-mcp@1.14.1 --install-bridge`, or `twelvetake-reaper-mcp --install-bridge` if
you installed with pip.** If REAPER is running the 1.7.8 bridge or later, you do not have to do
anything in REAPER. If you installed the bridge with ReaPack, synchronize your packages instead.
Until the bridge is updated, every tool answers with what to do.

### Fixed
- **Silent renders and empty measurements.** By default, REAPER takes audio files offline when you
  switch to another program. `render_project` and `render_region` could then write a silent file and
  report success, `measure_loudness` and `measure_spectrum` could return no levels, and
  `find_silence` could skip every item. These tools now bring the project's audio files back online
  first, as REAPER does when you press Play.
- **Missing audio files are now reported.** When REAPER cannot find an audio file that the project
  uses, renders and measurements list it in `missing_files`. Before, its items were silent with no
  explanation.
- **Saved default presets no longer change the mastering chain.** If you had saved a default preset
  for ReaEQ, ReaComp or ReaLimit, `add_mastering_chain` and `add_parallel_compression` loaded it.
  Both now start each plugin at its factory settings. `add_eq`, `add_compressor` and `add_limiter`
  still load your default preset.

## [1.14.0] - 2026-12-13

**This release needs the 1.14.0 bridge. After you update, run
`uvx twelvetake-reaper-mcp@1.14.0 --install-bridge`, or `twelvetake-reaper-mcp --install-bridge` if
you installed with pip.** If REAPER is running the 1.7.8 bridge or later, you do not have to do
anything in REAPER. If you installed the bridge with ReaPack, synchronize your packages instead.
Until the bridge is updated, every tool answers with what to do.

### Added
- **MIDI controllers.** Ten tools for the CC, pitch bend, program change and aftertouch events in a
  MIDI item:
  - `add_midi_cc`, `add_pitch_bend`, `add_program_change` and `add_aftertouch` each add one event.
    A program change can carry a bank select, and aftertouch covers channel pressure and poly
    aftertouch.
  - `add_midi_cc_ramp` and `add_pitch_bend_ramp` each add a smooth ramp between two values. A ramp is
    two events joined by a REAPER curve, so you can drag either end in the MIDI editor.
  - `add_midi_events_batch` adds many events in one call, as one undo step. If any event in the list
    is invalid, none are added.
  - `get_midi_events`, `set_midi_event` and `delete_midi_events` list, change and delete these
    events. They do not affect notes.
  - By default, a new event replaces an existing one of the same type, channel and beat; for a CC,
    the controller number must match too. A ramp replaces all matching events between its start and
    end, and a program change also replaces the bank select at its beat. Pass `replace=False` to keep
    the existing events.
  - Pitch bends are given in semitones. Set `bend_range` to match the instrument's pitch bend range
    (default 2).
- **Audio file details for items.** `get_item_info`, `get_track_items` and `get_selected_items` now
  report the active take's audio file as `source_file`, and the position in that file where the item
  starts as `source_offset`. They also report `playrate`, `pitch`, `reversed` and the number of
  `stretch_markers`. A client can use these to read the recording itself. `source_offline` marks a
  file that is offline or missing. When an item loops its source, `loop_start` and `loop_end` give
  the part of the file that repeats.
  *(Contributed by Artem Kolos, [@tipharez-allmighty](https://github.com/tipharez-allmighty), in
  [PR #30](https://github.com/TwelveTake-Studios/reaper-mcp/pull/30).)*

### Fixed
- **The package now requires `mcp` 1.21.2 or later.** It accepted versions back to 1.2.0, so the
  server could fail to start when an older `mcp` was already installed.

## [1.13.0] - 2026-12-07

**This release needs the 1.13.0 bridge. After you update, run
`uvx twelvetake-reaper-mcp@1.13.0 --install-bridge`, or `twelvetake-reaper-mcp --install-bridge` if
you installed with pip.** If REAPER is running the 1.7.8 bridge or later, you do not have to do
anything in REAPER. If you installed the bridge with ReaPack, synchronize your packages instead.
Until the bridge is updated, every tool answers with what to do.

### Added
- **Folder limits.** Set `REAPER_MCP_ALLOWED_PATHS` to the folders the assistant may work in, and
  every tool is refused unless the project open in REAPER is saved inside one of them.
  `open_project` still works, so the assistant can open an approved project. The paths given to
  `open_project`, `insert_audio_file`, `render_project`, `render_region`, `get_project_file_fx`
  and `import_fx_from_project` must be full paths inside one of the folders, with symbolic links
  followed. `run_action` and `run_action_by_name` are refused unless
  `REAPER_MCP_ALLOW_ACTIONS=1`, because an action can open, save or render any file.
  `REAPER_MCP_ALLOW_UNSAVED=0` also refuses a project that has never been saved. Unset, nothing
  changes. See "Limiting What the Assistant Can Reach" in the README.
- **`get_project_file_fx`** lists the FX on each track, and the master, of a saved project
  without opening it.
- **`import_fx_from_project`** copies one of those FX, with all its parameters and plugin state,
  into a track of the open project, as one undo step. `fx_index=-1` copies the track's whole chain
  in order, still as one undo step; if an FX fails to load, it stops there and reports which FX
  were imported. Any plugin type REAPER saves works. The FX's automation envelopes are not
  carried over, because their points belong to the other project's timeline.
  `REAPER_FX_LOAD_TIMEOUT` (default 60) is how many seconds it waits for each FX to load.
  *(Contributed by Artem Kolos, [@tipharez-allmighty](https://github.com/tipharez-allmighty), in
  [PR #28](https://github.com/TwelveTake-Studios/reaper-mcp/pull/28).)*
- **`REAPER_MCP_DISABLED_TOOLS`** removes the named tools from the list the assistant sees.
- **`--show-access`** prints the limits and disabled tools in force, and the server prints the same
  lines to stderr when it starts.

## [1.12.0] - 2026-12-04

**This release needs the 1.12.0 bridge. After you update, run
`uvx twelvetake-reaper-mcp@1.12.0 --install-bridge`, or `twelvetake-reaper-mcp --install-bridge` if
you installed with pip.** If REAPER is running the 1.7.8 bridge or later, you do not have to do
anything in REAPER. If you installed the bridge with ReaPack, synchronize your packages instead.
Until the bridge is updated, every tool answers with what to do.

### Added
- **`track_fx_copy_to_track`** copies an FX, with all its parameters and internal state, from one
  track to another (or duplicates it on the same track), like Ctrl+dragging it in REAPER.
  `position` places it in the destination chain (default: the end), and `move=True` removes it
  from the source. It checks that the FX and both tracks exist before copying, and returns the
  FX's new index as `dest_fx_index`.
  *(Contributed by Artem Kolos, [@tipharez-allmighty](https://github.com/tipharez-allmighty), in
  [PR #26](https://github.com/TwelveTake-Studios/reaper-mcp/pull/26).)*

### Fixed
- **`get_track_fx_chunk` could not see LV2, CLAP, AU or other non-VST plugins.** It found FX by
  searching for `<VST`, `<VST3` and `<JS`, so any other plugin type returned "FX not found" and
  shifted the index of every FX after it. It now reads the chain line by line, as REAPER writes
  it: each entry starts with `BYPASS`, and its first block is the plugin, whatever the type.
  Input FX and take FX no longer count toward the index, and a plugin name containing `<` or
  `>` no longer cuts the chunk short.
  *(Contributed by Artem Kolos, [@tipharez-allmighty](https://github.com/tipharez-allmighty), in
  [PR #27](https://github.com/TwelveTake-Studios/reaper-mcp/pull/27).)*

## [1.11.0] - 2026-11-09

**This release needs the 1.11.0 bridge. After you update, run
`uvx twelvetake-reaper-mcp@1.11.0 --install-bridge`, or `twelvetake-reaper-mcp --install-bridge` if
you installed with pip.** If REAPER is running the 1.7.8 bridge or later, you don't have to do
anything in REAPER. If you installed the bridge with ReaPack, synchronize your packages instead.
Until the bridge is updated, every tool answers with what to do.

### Added
- **`find_silence`** finds the quiet stretches in an item's audio, or in every audio item on a
  track: where nothing peaks above `threshold_db` (-40 dBFS unless you say otherwise) for at least
  `min_length_s` (0.5 s). Each stretch comes back in project seconds with its edges measured to the
  sample, and says whether it touches the item's start or end, so you can split or trim exactly on
  it. Take offset, play rate, reversed takes and looped items are mapped; MIDI and empty items are
  listed as skipped. It reads the audio before item and take volume, fades and FX, and adds no undo
  step.

## [1.10.1] - 2026-11-04

This release updates the server only. If REAPER is running the 1.10.0 bridge, you don't have to do
anything in REAPER. If you're updating from 1.9.5 or earlier, update the bridge as the 1.10.0 notes
below describe.

### Fixed
- **`render_region` always returned an error.** It now renders the master mix over the region
  numbered `region_index` in `get_regions`, from its start to its end. It takes `render_project`'s
  other options and gives the same response, plus `region` with the region's number, name, start
  and end.

## [1.10.0] - 2026-11-04

**This release needs the 1.10.0 bridge. After you update, run
`uvx twelvetake-reaper-mcp@1.10.0 --install-bridge`, or `twelvetake-reaper-mcp --install-bridge` if
you installed with pip.** If REAPER is running the 1.7.8 bridge or later, you don't have to do
anything in REAPER. If you installed the bridge with ReaPack, synchronize your packages instead.
Until the bridge is updated, every tool answers with what to do.

### Added
- **`move_tracks`** moves tracks to just above another track, or to the end. They keep the order
  they're in now, whatever order you list them in. A folder moves with its children. With
  `into_folder`, the tracks go inside the track above, which becomes a folder if it wasn't one.
  Your track selection stays as it was.
- **`set_track_display`** shows or hides tracks in the arrange view and the mixer, the master track
  included, and sets track height in pixels. 0 returns a track to REAPER's default height, and a
  height below REAPER's minimum draws at the minimum. `get_track`, `get_all_tracks`,
  `get_master_track` and `get_project_summary` now give `hidden_in` for a hidden track, saying
  where it's hidden (`["arrange"]`, `["mixer"]` or both); a track that's showing has no
  `hidden_in`.
- **`set_take_name`** renames a take, the active one unless you pick another. An item shows its
  active take's name, so this is also how you rename an item.
- **`rename_marker` and `rename_region`** change only the name: a marker keeps its position and
  color, a region its start, end and color. An empty name clears the name.
- **`get_play_rate` and `set_play_rate`** read and set the project playback rate, from 0.25 to 4
  (1.0 is normal speed).

Every change these tools make is one undo step, including showing, hiding or resizing a track and
changing the playback rate.

### Fixed
- **Undoing an edit to a MIDI item made by `create_midi_item` could remove the item too.** Creating
  the item didn't always add a step to REAPER's undo history, so undoing the next edit to it
  removed the item as well. `create_midi_item` is now its own undo step.

## [1.9.5] - 2026-11-03

**After you update, run `twelvetake-reaper-mcp --install-bridge`.** If REAPER is running the 1.7.8
bridge or later, you don't have to do anything in REAPER. If you installed with ReaPack,
synchronize your packages instead.

### Fixed
- **`render_project` didn't give plugins time to load, so a render could come out silent.**
  REAPER's "Delay render start" option waits before a render so sample libraries and slow plugins
  can finish loading. The tool kept that setting but rendered without it, because REAPER asks how
  long to wait and that prompt would stop the bridge. The tool now does the wait itself, without
  the prompt. REAPER keeps working while it waits. By default the tool waits as long as your
  project's setting says, or not at all when the option is off. Pass `delay_seconds` to choose the
  wait for one render, or 0 for none.
  *(Found while looking into [issue #21](https://github.com/TwelveTake-Studios/reaper-mcp/issues/21)
  from [@Xleone1](https://github.com/Xleone1).)*

### Added
- **`render_project` reports the rendered file's peak level and when its sound starts.** The
  response gives `peak_dbfs`, `silent: true` when the file has no signal at all, and
  `sound_starts_s`, how far into the file the sound first rises above `sound_threshold_db`
  (-60 dBFS unless you set it). When a render is silent, or never gets above that level, the
  response says what to try. Your AI assistant can spot a silent render, or one whose sound starts
  late, without opening the file.

## [1.9.4] - 2026-10-28

**After you update, run `twelvetake-reaper-mcp --install-bridge`.** If REAPER is running the 1.7.8
bridge or later, you don't have to do anything in REAPER. If you installed with ReaPack,
synchronize your packages instead.

### Fixed
- **On macOS and Linux, a tool call could occasionally time out even though REAPER was idle.** The
  server creates each request file first and writes the request into it a moment later. If the
  bridge read the file in between, it found it empty and deleted it. The request never reached
  REAPER, so the call waited until it timed out. The bridge now leaves an empty request file in
  place and answers the request once the server has written it. Windows was not affected. On
  macOS and Linux, the server now requires bridge 1.9.4 or later.
  *(Reported with the fix by Kaan Özkan ([@ozzaii](https://github.com/ozzaii)) in
  [issue #23](https://github.com/TwelveTake-Studios/reaper-mcp/issues/23).)*
- **The error for an out-of-date bridge told you to re-run the bridge in REAPER, even when that
  wasn't needed.** A running bridge at version 1.7.8 or later reloads itself when
  `--install-bridge` replaces it. The error now gives the command to run, or tells you to
  synchronize your packages when REAPER runs the bridge from ReaPack.

## [1.9.3] - 2026-10-21

**After you update, run `twelvetake-reaper-mcp --install-bridge`.** If REAPER is running the 1.7.8
bridge or later, you don't have to do anything in REAPER. If you installed with ReaPack,
synchronize your packages instead.

### Changed
- **The bridge no longer writes to REAPER's console when it starts.** It wrote its version and
  folder there every time it started. REAPER opens the console window when a script writes to it,
  so the window could come up whenever the bridge started, including at launch when REAPER starts
  the bridge for you. To see the message, launch REAPER with `REAPER_MCP_DEBUG=1` set. The console
  still opens when there is something you need to act on: a second copy that did not start, a
  request the bridge could not process, or a reload that failed.
  *(Reported with the fix by Kaan Özkan ([@ozzaii](https://github.com/ozzaii)) in
  [issue #22](https://github.com/TwelveTake-Studios/reaper-mcp/issues/22).)*
- **`test_connection.py` told you to look for the start message.** When the bridge does not answer,
  it now tells you how to run the bridge from the action list.

## [1.9.2] - 2026-10-20

This release updates the server only. The bridge script remains at version 1.9.1 and does not
need to be redeployed.

### Fixed
- **`render_project` rendered the entire project when given only part of a range.** With only
  `start_time`, only `end_time`, or an `end_time` at or before `start_time`, the tool ignored the
  range. It now renders from `start_time` to the end of the project, or from the start of the
  project to `end_time`, as its description states, and it returns an error when `end_time` is
  not later than `start_time`. `tail_seconds` still extends the render past the end.
- **Render and measurement timeouts named the wrong setting.** When `render_project`,
  `measure_loudness` or `measure_spectrum` timed out, the error advised raising
  `REAPER_FILE_TIMEOUT` (default 5 seconds). These tools wait for `REAPER_RENDER_TIMEOUT`
  (default 600 seconds), and the error now names that setting. `--help` now lists
  `REAPER_RENDER_TIMEOUT`.
- **Installing from `requirements.txt` could install an incompatible MCP library.** The file
  allowed version 2 of the `mcp` package, which removed the `mcp.server.fastmcp` module the
  server is built on, so a source installation failed at startup. `requirements.txt` now
  requires `mcp>=1.2.0,<2.0`, as the package does.
- **Failed deletions returned no explanation.** `delete_marker`, `delete_region` and
  `delete_send` returned `ok: false` without an `error` when the marker, region or send did not
  exist. They now report what was not found, for example "No marker numbered 7". Every tool now
  includes an `error` whenever it returns `ok: false`.
- **`test_connection.py` used a Windows-only path to the bridge directory.** It now locates the
  directory the same way the server does.
- **`save_fx_preset` and `render_region` were presented as working.** Both tools always return
  an error: REAPER's API cannot save a named FX preset, and `render_region` is not implemented.
  Their descriptions and the README now say so. To render a region, use `render_project` with
  the region's start and end from `get_regions`.

### Added
- **Python 3.14 support.** The server is tested on Python 3.14, and the package lists it as
  supported.

### Changed
- **Unknown command-line options are refused.** A mistyped option such as `--instal-bridge`
  previously started the server, which then waited for a client. The command now prints its
  usage and exits with status 2.

## [1.9.1] - 2026-10-18

**After you update, run `twelvetake-reaper-mcp --install-bridge`.** If REAPER is running the 1.7.8
bridge or later, you don't have to do anything in REAPER. If you installed with ReaPack,
synchronize your packages instead.

### Fixed
- **`add_envelope_point` refused on a track that didn't have that envelope yet.** It asked you to
  create the envelope in REAPER first. It now creates a missing Volume, Pan, Width, Mute or Trim
  Volume envelope, or a Pre-FX one, the way REAPER does when you show it: the new envelope starts
  with a point at 0:00 holding the track's current value. Your track selection stays as it was.
  *(Found while answering a follow-up from [@gitickle](https://github.com/gitickle) in
  [issue #20](https://github.com/TwelveTake-Studios/reaper-mcp/issues/20).)*
- **`render_project` erased the project's render start delay.** Every render through the tool
  reset the delay to 0 seconds, and rendered without the project's options to embed metadata,
  stretch markers and take markers or to render in two passes. The tool now uses those options
  and leaves the delay as you set it. It still renders without the delay, because REAPER's
  countdown window would stop the bridge until someone closed it.
- **The server reported the wrong version to your AI client.** 1.8.0 and 1.9.0 said they were
  version 1.30.0, the version of the MCP library they're built on. The server now reports its
  own version.

### Added
- **`render_project` tells you what the project's render settings did to the file.** A render
  uses the project's own normalization, limiter, fades, silence trimming and padding. The response
  now lists the ones that applied in `processing`, for example a -11 LUFS normalization target or
  a 3.5 s fade-out. Pass `skip_postprocessing` to render without them, for a file you want to
  measure or compare. The tool's description used to say that only the file format came from the
  project.

## [1.9.0] - 2026-10-17

**After you update, run `twelvetake-reaper-mcp --install-bridge`.** If REAPER is running the 1.7.8
bridge or later, you don't have to do anything in REAPER. If you installed with ReaPack,
synchronize your packages instead.

### Fixed
- **Volume automation from `add_envelope_point` could play as silence.** The tool described
  envelope values as 0.0 to 1.0, but a volume envelope's scale depends on its scaling mode. With
  fader scaling, REAPER stores 0 dB as 716.2, so every value from 0.0 to 1.0 was silence. A
  negative value, which AI clients sent when they worked in dB, was silence in either mode. You
  can now give a level in dB with `value_db` on Volume, Volume (Pre-FX) and Trim Volume, and the
  tool converts it for the envelope's scaling mode. If you send a negative raw value to a volume
  envelope, the tool refuses it and points you to `value_db`.
  *(Reported by [@gitickle](https://github.com/gitickle) in
  [issue #20](https://github.com/TwelveTake-Studios/reaper-mcp/issues/20).)*
- **The envelope tool descriptions now give the units REAPER uses.** A pan envelope runs from +1
  for left to -1 for right, the reverse of `set_track_pan`. An FX parameter envelope takes the
  parameter's own value, inside the range `track_fx_get_param` reports, so a JSFX dB slider
  takes dB.
- **`get_track_items` and `get_selected_items` left out each item's name.** They now include
  the take name, as `get_item_info` does.

### Added
- **`create_click_track`** gives you a click track for the song, on a new track at the end of
  the track list. It uses REAPER's click source, so it follows tempo and time signature changes
  and accents each downbeat. It covers the whole project unless you give it a start and end.
- **Envelope points now come back as REAPER displays them.** `add_envelope_point`,
  `get_envelope_points`, `add_fx_envelope_point` and `get_fx_envelope_points` include `shown`,
  for example "-6.00dB", "50%L" or "UNMUTE". On a volume envelope you also get `value_db`, and
  `scaling`, which is "fader" or "amplitude".
- `add_envelope_point` now returns the new point's `point_index`, as its description said it
  would.

## [1.8.0] - 2026-09-29

**After you update, run `twelvetake-reaper-mcp --install-bridge`.** It installs the new bridge and
the analyzer plugin that the measurement tools need. If REAPER is running the 1.7.8 bridge, you
don't have to do anything in REAPER. If you installed with ReaPack, synchronize your packages
instead.

### Added
- **`measure_loudness`** gives you integrated loudness, short-term and momentary maximum, loudness
  range, sample peak and true peak for the master, a track or a single item, over the whole
  project or a time range you choose. The loudness figures are REAPER's own. It passes the EBU's
  synthetic compliance signals within the EBU's tolerances: Tech 3341 loudness cases 1 to 5 and
  true-peak cases 15 to 19, and Tech 3342 loudness range cases 1 to 4.
- **`measure_spectrum`** gives you octave-band levels from 31.5 Hz to 16 kHz, the spectral
  centroid, the tilt in dB per octave, the stereo correlation overall and below 150 Hz, the
  side-to-mid level and the left/right balance.
- **The TwelveTake MCP Analyzer** is a small JSFX plugin that measures true peak, the spectrum and
  the stereo figures. `--install-bridge` installs it in REAPER's `Effects/TwelveTake` folder, and
  the ReaPack package includes it. Without it, `measure_loudness` still gives you REAPER's figures
  and tells you what it couldn't measure.
- Measuring doesn't write any files or add steps to your undo history. When it finishes, your
  selections, time selection and edit cursor are where you left them. It measures a track or item
  after its fader and pan. Measuring the master does mark the project as modified, even though
  nothing in it changed: REAPER can't add a plugin to the master without setting that flag.

### Fixed
- When a bridge reply contained an infinite or undefined number, such as the level of silence,
  the server couldn't read it. It waited out its whole timeout and then told you the call had
  timed out. The bridge now sends those numbers as null, and when a reply can't be read, the
  server tells you so within half a second.

## [1.7.8] - 2026-09-29

**The bridge changed. Redeploy it by hand one last time** (`twelvetake-reaper-mcp --install-bridge`,
then re-run the script in REAPER). From this version on, installing an update reloads the running
bridge for you.

### Added
- **Updates reload the bridge for you.** `--install-bridge` now asks a running bridge to load the
  new script, so an update needs no step inside REAPER. The server also asks an out-of-date bridge
  to reload before refusing it, which covers updates installed any other way.
- **REAPER can start the bridge by itself.** `--install-bridge --autostart` adds a marked block to
  REAPER's `Scripts/__startup.lua` and leaves anything else in that file alone;
  `--remove-autostart` takes it out again. It is opt-in because it changes your REAPER setup.
- **The bridge is a ReaPack package.** Import
  `https://github.com/TwelveTake-Studios/reaper-mcp/raw/main/index.xml` in
  Extensions > ReaPack > Import repositories and install "TwelveTake REAPER MCP bridge"; ReaPack
  then fetches new versions when it synchronizes. `--autostart` on its own sets up auto-start
  for a bridge that is already installed, and prefers the ReaPack copy. Both this and the
  auto-start block follow the approach in Reaper Daemon.
- `--reload-bridge` asks the running bridge to reload its script.
- The setup instructions in the README show each step of loading the bridge with screenshots.

### Changed
- A second copy of the bridge no longer runs alongside the first. It sees the running one and
  exits with a message in REAPER's console.
- `--install-bridge` says so when the running bridge was loaded from a different file than the
  one it just installed, such as a ReaPack copy, since that bridge keeps its own version.

### Fixed
- `get_time_signature` always reported a denominator of 4 and read tempo in REAPER's own beat
  unit, so a 6/8 project came back as 6/4 at 240 BPM. It now reads the time signature and tempo
  REAPER is actually using: 6/8 at 120.
- `--install-bridge` no longer leaves a backup when the bridge in REAPER's Scripts folder is
  already identical. Each run used to add another timestamped copy.

## [1.7.7] - 2026-09-28

The bridge did not change, so there is nothing to redeploy.

### Added
- **Listed in the official MCP Registry** as `com.twelvetake/reaper-mcp`, so MCP clients and
  directories that read the registry can find and install it. The listing is `server.json` in
  the repository.

## [1.7.6] - 2026-09-28

**The bridge changed. Redeploy `reaper_mcp_bridge.lua`** (`twelvetake-reaper-mcp
--install-bridge`, then re-run the script in REAPER). The server refuses an older bridge,
which still has both bugs below.

### Fixed
- **`insert_audio_file` could put the file on the wrong track and then report that nothing
  was created.** REAPER inserts media on the last-touched track, not the selected one. When
  another track had been touched last, the file landed on that track at the requested time,
  and the tool answered `ok: false` with a missing-file error, so retrying made a duplicate.
  The requested track is now made the last-touched one before the insert, and afterwards
  the last-touched track, the track selection and the edit cursor are put back as they
  were. If an item ever lands on a different track anyway, the error now says so instead of
  blaming the file.
  *(Reported with a tested fix by [@adavius-oss](https://github.com/adavius-oss) in
  [issue #18](https://github.com/TwelveTake-Studios/reaper-mcp/issues/18).)*
- **`duplicate_item` moved the edit cursor** to the end of the copy, which is what the
  REAPER action behind it does. The cursor now stays where it was. `explode_takes`,
  `crop_to_active_take` and `delete_take` run through the same code and keep it in place
  too.

## [1.7.5] - 2026-09-24

**The bridge changed. Redeploy `reaper_mcp_bridge.lua`** (`twelvetake-reaper-mcp
--install-bridge`, then re-run the script in REAPER). The server refuses an older bridge,
which has no handler for the new tool or for the tempo fixes.

### Added
- **`select_midi_notes`**: selects the notes in a MIDI item that match the shared pitch,
  beat-window and channel filter, the same selection you would make by clicking in REAPER's
  MIDI editor. By default it replaces the current selection; `exclusive=False` adds to it,
  and `selected=False` deselects the matching notes instead, so calling it with no filter
  and `selected=False` clears the selection. It is the writer that pairs with
  `get_selected_midi_notes`. Pitch, timing and velocity are never touched, and like the
  other selection tools it is not an undo step.

### Fixed
- **The sidechain tools built a sidechain the compressor could not hear.**
  `setup_sidechain_send` and `setup_sidechain_compression` routed the send to channels 3/4
  of a target track that only had 2 channels, so the send carried nothing. They now give
  the target 4 channels first; a track that already has more keeps them.
  `setup_sidechain_compression` and `configure_reacomp_sidechain` also set ReaComp's
  detector input to the wrong entry. `SignIn` moves in steps of 1/1084, so the old value
  of 1.0 selected the top of the range instead of Aux L+R. It is now 2/1084, which REAPER
  displays as `2`.
- **Notes landed early or late after a tempo change.** `add_midi_note` and
  `add_midi_notes_batch` turned beats into seconds at one tempo, the tempo under the edit
  cursor. With the cursor past a change from 120 to 180 BPM, a note asked for at beat 6
  landed on beat 4. The bridge now converts through REAPER's tempo map, so `start_beat`
  means the same thing here as it does in `get_midi_notes` and the other MIDI tools.
- **`get_tempo` reported the tempo under the edit cursor.** `ret` is now the tempo the
  project starts at, and a new `tempo_markers` list gives every tempo marker's time, BPM
  and whether it ramps.
- **`set_time_signature` could change the tempo the song starts at.** It wrote its marker
  at the project start using the tempo under the edit cursor, so with the cursor past a
  tempo change the start of the song took the later tempo. It now keeps the start tempo.
- **A stale-bridge refusal outlived the fix.** After seeing an out-of-date bridge, the
  server refused every call until the MCP connection was restarted, even once the new
  bridge was deployed and running. It now checks again on the next call.

## [1.7.4] - 2026-09-22

**The bridge changed. Redeploy `reaper_mcp_bridge.lua`** (`twelvetake-reaper-mcp
--install-bridge`, then re-run the script in REAPER). The server refuses an older bridge
with a message saying so, because a 1.7.3 bridge cannot run the batched calls below.

### Fixed
- **`undo` could reverse the wrong thing.** Only the eleven MIDI transform tools created
  an undo point. Everything else, including `delete_track`, `delete_item`,
  `clear_midi_item` and every mixer and routing edit, left nothing in REAPER's undo
  history. After an AI deleted a track, `undo` reversed whatever MIDI edit came before
  it and the track stayed deleted. Now every tool call that edits the project is exactly
  one step in the undo history, labeled with the tool that made it
  (`MCP: delete track`), whether it is undone from the AI or with Ctrl+Z.
- **Edits made of several REAPER calls are now one step.** `insert_track` with a name,
  `create_bus`, `add_parallel_compression`, `setup_sidechain_send`,
  `setup_sidechain_compression` and `add_midi_notes_batch` each made several calls and
  so left several undo points: undoing a named `insert_track` once left the track in
  place. A new batched request runs all of a tool's calls in one pass inside one undo
  block, and stops at the first call that fails.
- `add_midi_notes_batch` reported `ok: true` even when notes failed to insert. It now
  stops at the first failed note and reports `ok: false` with `failed_at`; the notes
  before it were inserted and one `undo` removes them all.

### Changed
- **Every tool now declares MCP annotations explicitly.** 54 read-only tools carry
  `readOnlyHint`, 29 that delete or overwrite something carry `destructiveHint: true`,
  and the other 93 carry `destructiveHint: false`. Before, 151 tools had none, which
  the MCP spec reads as "may be destructive", so a client could not tell `get_tempo`
  from `delete_track`. The server also uses these to decide which calls become undo
  steps. Transport, view, selection, `run_action`, `undo`/`redo` themselves and project
  open, save and render are deliberately not undo steps.
- The tool list is 84,256 bytes, up from 78,098. That is the cost of the annotations,
  and 78,098 was already the true figure for 1.7.3: the size check measured names,
  descriptions and schemas but not annotations, and reported 76,765. It now measures
  what a client receives.

## [1.7.3] - 2026-09-09

The bridge did not change; `BRIDGE_VERSION` stays at 1.7.1 and no redeploy is needed.

### Changed
- **The tool list is another 2,955 bytes smaller: 79,720 down to 76,765**, roughly 5,000
  fewer tokens than 1.6.8 on every turn of every session, before you type anything. No tool
  was added, removed or renamed, and no parameter or behavior changed, so every 1.7.2 call
  site keeps working. 1.7.0 moved the shared conventions into the server `instructions`
  block but left them restated in 27 docstrings: eight `take_fx_*` tools repeating the
  `fx_index` convention, the shared MIDI note filter spelled out in eight transform tools
  under four different wordings, the identical `Returns` shape in six of those (now stated
  once in `instructions`), and the filter restated again in two velocity docstrings.
  Anything that stated a real per-tool exception was kept, including `delete_track`'s
  refusal to delete the master track, `set_midi_note`'s clamp landing in `out_of_bounds`
  rather than `clamped`, and `remove_overlapping_midi_notes` on notes outside the filter
  never counting as an overlap partner.

### Fixed
- The server `instructions` block said this server "uses FILE-BASED communication by
  default", which implied an alternative transport after 1.7.2 removed the only other one.

## [1.7.2] - 2026-09-09

The bridge did not change; `BRIDGE_VERSION` stays at 1.7.1 and no redeploy is needed.

### Removed
- **The HTTP transport, which had not worked for a long time.** Deprecated since v1.2.1 and
  kept on the assumption that someone might still be using it. They could not have been:
  `parse_request` in `reaper_web_server.lua` split the request with a pattern that cannot
  produce an empty string, so the blank line separating headers from body never matched, the
  body offset was never set, and **every POST body was discarded**. The Python client sent
  the function name and arguments in that body, so no call it was handed could ever reach
  REAPER. `reaper_web_server.lua` and `reaper_web_server.py` are deleted, along with
  `reaper_call_http`, the pooled HTTP client and the transport branch in `dispatch`.
  Removing it also drops the `httpx` dependency and closes an unauthenticated
  `load()`-based parser that ran with `Access-Control-Allow-Origin: *`.
- `REAPER_COMM_MODE`, `REAPER_HOST` and `REAPER_PORT` no longer do anything. The file
  transport was already the default, so a user who never set them sees no change, and one
  who set `http` was getting errors rather than results.

## [1.7.1] - 2026-09-09

**The bridge changed — redeploy `reaper_mcp_bridge.lua`** (`twelvetake-reaper-mcp
--install-bridge`, then re-run the script in REAPER).

### Fixed
- **Every non-ASCII character was destroyed on its way into REAPER.** The server encoded
  arguments with `json.dumps`, whose default turns any non-ASCII character into a `\uXXXX`
  escape, and the bridge's decoder had no handler for `\u`, so the backslash was dropped
  and the digits survived as text. A track named `Café` became `Cafu00e9`, a marker named
  `Verse — reprise` became `Verse u2014 reprise`, and `可惜没如果` became
  `u53efu60dcu6ca1u5982u679c`. Media paths were hit the same way, so `insert_audio_file`
  and `open_project` wrote unopenable paths into the project. This was not locale-specific
  and not limited to CJK: the mangling happened inside the bridge, so it affected every
  user on every platform, and the call still reported success. The decoder now decodes
  `\uXXXX` to UTF-8 in a single left-to-right pass, and the server no longer escapes
  non-ASCII at all, which fixes the outbound direction even against a bridge that has not
  been redeployed yet.
  *(Reported by @incloon in [issue #17](https://github.com/TwelveTake-Studios/reaper-mcp/issues/17).)*
- **Surrogate pairs are combined rather than dropped.** Characters outside the Basic
  Multilingual Plane arrive as two `\uXXXX` escapes, and decoding each half separately
  produces invalid UTF-8. A track named `Gtr 🎸` now round-trips intact. An unpaired half
  decodes to U+FFFD instead of malformed bytes.
- **A path segment that looks like an escape is no longer eaten.** `C:\udead\kick.wav` is
  a legal Windows path. Unescaping in two passes (`\uXXXX` first, then the general case)
  consumes `\udead` as a codepoint and destroys the path, which is the same failure as the
  `Temp\reaper` corruption fixed in 1.3.2. The single-pass decoder consumes `\\` atomically
  and cannot reopen it.
- **Responses are read as UTF-8 rather than the machine's ANSI codepage.** The bridge
  always writes UTF-8, but the server read the response with the platform default. On
  Windows that silently produced mojibake for accented text (`Café` read back as `CafÃ©`)
  and raised `UnicodeDecodeError` for CJK, surfacing as `File request failed: 'gbk' codec
  can't decode byte 0xa5`. macOS and Linux were unaffected. A torn read of a partially
  written response is still retried rather than failing the call.
- **A control character in a track name no longer reports a phantom timeout.** The bridge
  encoder escaped only `\`, `"`, `\n` and `\r`, so a name containing a tab produced invalid
  JSON. The server treated it as an unfinished write and retried until the 5s timeout,
  whose message blamed REAPER not running. All control characters below U+0020 are now
  escaped, matching the HTTP transport, which already did this.

### Added
- Non-ASCII coverage in the test suite, which previously had none: eleven headless tests
  driving the real bridge Lua, and nineteen live tests round-tripping track, marker and
  region names through REAPER in Chinese, Japanese, accented Latin, typographic
  punctuation and emoji.

## [1.7.0] - 2026-08-21

**The bridge changed — redeploy `reaper_mcp_bridge.lua`** (`twelvetake-reaper-mcp
--install-bridge`, then re-run the script in REAPER).

### Fixed
- **A response could be read out of a slot the caller did not own, and nothing noticed.**
  Exclusive-create claiming makes a slot provably yours, but the transport falls back to
  an unclaimed write whenever the bridge version probe has no verdict yet — REAPER still
  starting, a machine under load, a bridge script not re-run after an upgrade — and the
  response carried nothing to check the answer against. Every request now carries an id
  and the bridge echoes it on every exit path; an answer bearing someone else's id is
  left alone for its owner rather than returned. A well-formed wrong answer is far worse
  than a timeout for anything editing a project. This also closes the abandonment case,
  where a slot reclaimed after a timeout could still read the previous call's answer
  because the stale response was newer than the new request.
  *(Reported by @SNChicago in [issue #16](https://github.com/TwelveTake-Studios/reaper-mcp/issues/16).)*
- **Every server process started on the same request slot.** The counter began at 0 in
  each process, so the first unclaimed write of every server targeted `request_1.json`.
  One stdio server is spawned per MCP client, and ten live processes against one mailbox
  were observed minutes after a single client restart. The ring now starts at a
  PID-derived offset.

### Changed
- **The tool-list payload is 17.5% smaller: 95,258 bytes down to 78,588** (roughly 4,500
  fewer tokens on every turn of every session, before the user types anything). No tools
  were added, removed or renamed and no parameter changed, so every 1.6.8 call site keeps
  working. The conventions that were repeated across 176 docstrings now live once in the
  server `instructions` block: 0-based indices, the `-1` master case, the `{ok, ...}`
  envelope, the shared MIDI note filter and its onset-only semantics. That let 51 no-op
  "Object with success status" Returns blocks, 201 tautological index lines and the twelve
  oversized MIDI docstrings come out.
- **MIDI note lists can be trimmed to what the caller needs.** Every note carries ten
  keys, including its timing in BOTH seconds and beats, so a 256-note item (eight bars of
  sixteenths) answers in about 43,000 bytes for a single call. Two opt-outs, both
  defaulting to the existing full response so nothing changes for existing callers:
  `fields=["pitch","start_beat"]` keeps only the named keys, and `return_notes=False` on a
  write drops the echo entirely. Asking for beats and dropping selected/muted roughly
  halves the response. An unrecognized field name is reported in `fields_ignored` and
  changes nothing: these wrap write tools, and the edit has already happened by the time
  the filter runs, so a typo in an output filter must not be reported as a failed edit.
- **The bridge announces its version in the REAPER console at startup.** REAPER runs the
  deployed copy of the script and no package upgrade updates it, so there was no way to
  see which bridge was actually running short of opening the file. The banner now reads
  `REAPER MCP Bridge <version> (File-based, Full API) started`.

## [1.6.8] - 2026-08-21

**No bridge change.** The bridge stays at 1.6.7; if you redeployed for 1.6.7 you are done.

### Fixed
- **`--version`, the `--help` header and the startup banner under-reported by two
  releases.** `__version__` was a literal that stopped tracking `pyproject.toml` after
  1.6.5, so 1.6.6 and 1.6.7 both shipped a server that announced itself as 1.6.5. The
  banner exists to turn "it just times out" into a one-look diagnosis, and the stale-bridge
  check beside it assumes the server and bridge versions are comparable facts. Someone who
  redeployed the 1.6.7 bridge, restarted, and read `1.6.5` in the log had every reason to
  conclude the upgrade had not taken.
  *(Reported by @SNChicago in [issue #15](https://github.com/TwelveTake-Studios/reaper-mcp/issues/15).)*

### Changed
- **A release whose version facts disagree now fails the test suite.** Six of them are
  hand-edited across four files: `__version__` against `pyproject.toml`, the newest
  CHANGELOG entry against `pyproject.toml`, `BRIDGE_VERSION` never ahead of the package it
  ships inside, `MIN_BRIDGE_VERSION` and `SLOT_CLAIM_BRIDGE_VERSION` never above the
  bundled bridge, and a redeploy notice whenever the bridge was bumped for that release.
  A `MIN_BRIDGE_VERSION` above the bundled bridge would make every tool refuse and cache
  the refusal, so that one is a bigger hazard than the version string this started with.

## [1.6.7] - 2026-08-20

**The bridge changed — redeploy `reaper_mcp_bridge.lua`** (`twelvetake-reaper-mcp
--install-bridge`, then re-run the script in REAPER).

### Fixed
- **A request slot written with a zero-padded name was never answered and never
  deleted.** The bridge matched `request_007.json`, converted the slot to a number, then
  rebuilt the path as `request_7.json` — which does not exist. The entry was skipped and
  re-enumerated on every tick, forever. Nothing removed it either: the bridge's response
  reaper and the server's startup sweep both only touch `response_*` files. That matters
  more than one stray file suggests, because the poll enumerates the whole directory each
  tick and its cost is linear in the number of entries: measured on REAPER 7.79, an empty
  mailbox costs about 6% of one core and 2000 stray entries costs about 21%, which is the
  same territory as the 1000-probe loop that the enumeration replaced. The request is now
  opened under the name that was actually enumerated, and the response mirrors its
  padding so the caller finds the answer where it is waiting for it.
- **A render longer than the transport deadline no longer has to report a failure.**
  1.6.6 made the deadline configurable, but a single global value is the wrong shape for
  this: raising it high enough for a realtime render also makes a genuinely dead bridge
  take that long to diagnose on every other call. `render_project` now carries its own
  deadline (`REAPER_RENDER_TIMEOUT`, default 600s) while everything else keeps the fast
  `REAPER_FILE_TIMEOUT` default of 5s.
  *(Reported by @SNChicago in [issue #11](https://github.com/TwelveTake-Studios/reaper-mcp/issues/11).)*

### Changed
- `reaper_call` accepts a keyword-only `timeout` that overrides the deadline for a single
  call, threaded through both the file and HTTP transports so the deadline no longer
  depends on which one is in use.

## [1.6.6] - 2026-08-13

**The bridge changed — redeploy `reaper_mcp_bridge.lua`** (`twelvetake-reaper-mcp
--install-bridge`, then re-run the script in REAPER).

### Fixed
- **`render_project` reported success for a file it never wrote.** Only a `.wav`
  extension sets the render format, so asking for any other extension rendered in
  whatever format the project was already configured for, under REAPER's own filename.
  Every render target then existed while the path the caller asked for did not, and the
  handler returned success with `output` pointing at the missing file. It now fails and
  names what REAPER actually wrote. Present in every release that had `render_project`.
- **Renders longer than five seconds no longer have to report a failure.** The bridge
  answers only once the work finishes, and renders run at roughly realtime, so the fixed
  5s deadline reported a timeout for work REAPER was completing normally. The deadline is
  now `REAPER_FILE_TIMEOUT` (default `5.0`), which the timeout message names at the moment
  you hit it. The HTTP transport's two hardcoded deadlines follow the same value.
  *(Reported by @SNChicago in [issue #11](https://github.com/TwelveTake-Studios/reaper-mcp/issues/11).)*
- **A request the server was still writing could come back as "Malformed request JSON".**
  Claiming a slot by exclusive create makes the request file briefly visible at zero bytes,
  and the bridge answered that empty window instead of waiting for it. Only reachable
  between the 1.6.5 poll and the slot claiming below, so no released version shipped both.

### Changed
- **Request slots are claimed by exclusive create**, so two MCP clients on one machine can
  no longer allocate the same slot and read each other's answers. Claiming turns itself on
  only once the deployed bridge reports 1.6.6 or newer; against an older one the server
  writes the request exactly as it always has, so upgrading the package without redeploying
  the bridge behaves as it did before rather than failing.
  *(By Walter [@SNChicago](https://github.com/SNChicago) in [PR #10](https://github.com/TwelveTake-Studios/reaper-mcp/pull/10).)*

## [1.6.5] - 2026-08-10

**The bridge changed — redeploy `reaper_mcp_bridge.lua`** (`twelvetake-reaper-mcp
--install-bridge`, then re-run the script in REAPER). The server still accepts a 1.6.1
bridge, so nothing breaks if you don't, but every fix below except the orphan sweep
lives in the bridge.

### Fixed
- **`render_project` rewrote seven of the project's render settings and restored none of
  them.** Output directory, filename pattern, format, source, and bounds — the user's own
  settings, silently replaced by whatever the last MCP render used, and saved into the
  project if the user saved for any other reason. The handler now snapshots all seven keys
  and restores them on every exit path, including the refusal path, which used to mutate
  the settings and then not render at all.
  *(Reported by @SNChicago in [issue #12](https://github.com/TwelveTake-Studios/reaper-mcp/issues/12).)*
- **`render_project` reported success without checking that a render happened** — and with
  `overwrite=true` it had already deleted the previous output, so a render that silently
  did nothing reported success for a file that no longer existed. `Main_OnCommand` signals
  failure by doing nothing, so the handler now verifies every expected target exists after
  the render — at more than zero bytes, since REAPER creates the target as a zero-byte
  stub the moment a render starts — and reports exactly what is missing, including whether
  an overwrite deleted the previous file first.
- **`overwrite=true` now refuses when the existing target cannot be deleted** (typically a
  file held open by another program on Windows). Before, the failed delete was silent,
  REAPER's modal overwrite prompt could block the bridge, and the stale old file was then
  reported as the fresh render output.
- **A `;` in the output filename no longer confuses the render.** REAPER joins multiple
  render targets with `;`, which is also a legal filename character; the handler now
  treats the unsplit string as a single path when it names a real file, so a name like
  `mix;v2.wav` neither dodges the overwrite refusal nor gets reported as "produced no
  output" after a successful render.
- **The bridge burned 26.8% of a core while completely idle**, probing request_1 through
  request_1000 with io.open on every defer tick — 31,300 failed opens per second, measured
  by @SNChicago in [issue #13](https://github.com/TwelveTake-Studios/reaper-mcp/issues/13).
  The poll is now one directory enumeration per tick, touching only files that exist. This
  is the change 1.6.1 reverted; what makes it safe now is the new server-side sweep below,
  which bounds the directory the bridge enumerates. `file_exists` also prefers REAPER's
  native `reaper.file_exists` (1.26x cheaper than an io.open probe) with the old probe as
  a fallback.
- **The server now sweeps orphaned response files at startup.** A timed-out call leaves
  its `response_N.json` behind, and after a process restart the slot counter starts over,
  so files in high slots were never revisited and accumulated forever. The sweep deletes
  only response files whose mtime is more than the transport timeout away from now, in
  either direction — anything inside that window may still have a live reader in another
  server process sharing the directory, and a file stamped in the future (clock step-back)
  has no reader at all.
- **The bridge reaps abandoned responses itself.** A response file continuously present
  for 30 seconds has no live reader (every server gives up at 5), so the bridge deletes
  it during its normal tick. This keeps the mailbox bounded even when the deployed bridge
  is newer than the installed server — the one pairing the startup sweep cannot cover —
  so the enumeration poll cannot degrade the way the reverted 1.6.1 attempt did.

## [1.6.4] - 2026-08-08

### Fixed
- **A timed-out call told you the work had not happened, when it usually had.** The bridge
  replies only once an operation finishes, and rendering blocks REAPER's defer loop for its
  whole duration, so any render longer than the five second transport timeout came back as a
  failure while REAPER went on to write a correct file. The old message then asserted that
  REAPER had never answered and suggested checking that REAPER was running and redeploying
  the bridge, every word of which is wrong in the one case where the work succeeded. The
  error now names the call that timed out instead of saying "File request", states plainly
  that the work may have completed, and warns against clearing the follow-on "target already
  exists" error with `overwrite=true`: REAPER creates the render target at zero bytes when it
  starts, so that file is the render you are waiting on, and overwriting deletes it. The
  original diagnostics for a genuinely dead bridge are still there, below that.
  *(Reported by @SNChicago in [issue #11](https://github.com/TwelveTake-Studios/reaper-mcp/issues/11).)*

## [1.6.3] - 2026-08-04

### Fixed
- **Every tool shipped its docstring indentation to the model on Python 3.10 through 3.12.**
  Python strips a docstring's common leading whitespace at compile time only from 3.13 onward,
  and tool descriptions come straight from docstrings. On older interpreters that was 6,028
  bytes of pure indentation in the `tools/list` payload, paid on every turn of every session,
  carrying no information. Descriptions are now dedented explicitly, so the payload is
  95,258 bytes on every supported Python instead of 101,286 on some of them.
  This surfaced as the new byte-ceiling test passing on 3.13 and failing on 3.10, which is
  the test doing its job on its first day.
- The README's bridge directory section still listed only the Windows path, months after
  macOS and Linux were supported. It now lists all three, plus the override.

## [1.6.2] - 2026-08-04

**Install-breaking fix. If you installed 1.6.1, upgrade.**

### Fixed
- **A fresh install of 1.6.1 could not start.** The `mcp` dependency was declared as
  `mcp>=1.2.0` with no upper bound. `mcp` 2.0.0 was published, it moved or removed
  `mcp.server.fastmcp`, and this server imports that at module scope, so any new install
  resolved to a version that raised `ModuleNotFoundError: No module named 'mcp.server.fastmcp'`
  before doing anything at all. Existing installs with an older `mcp` already present were
  unaffected, which is exactly why it was not noticed: the development environment had 1.28.0
  pinned. Now capped at `mcp>=1.2.0,<2.0`. *(Lee Saenz ([@fadelabs](https://github.com/fadelabs))
  capped this in his fork on 2026-07-30, before it broke anything here.)*

## [1.6.1] - 2026-08-04

Reliability and reach. No new tools; 176 total. **The bridge changed - reinstall
`reaper_mcp_bridge.lua` in REAPER**, and this release will tell you so instead of failing
in obscure ways: the server now checks the deployed bridge's version and refuses to run
against a stale one. `twelvetake-reaper-mcp --install-bridge` does the deploying for you.

**With thanks to [@SNChicago](https://github.com/SNChicago), whose
[PR #9](https://github.com/TwelveTake-Studios/reaper-mcp/pull/9) diagnosed and fixed two
contract bugs ported here, and whose report prompted the wider audit behind this release.**

**And to Lee Saenz ([@fadelabs](https://github.com/fadelabs)), whose independent audit in the
MIT-licensed [fadelabs/reaper-mcp](https://github.com/fadelabs/reaper-mcp) fork found four of
the bugs fixed below before this project did**, and specified the fixes: `track_fx_get_list`
returning track info instead of an FX list (naming `GetTrackFXList` and the exact
`TrackFX_GetCount` + `TrackFX_GetFXName` + `TrackFX_GetEnabled` shape shipped here);
`create_project`'s `name` parameter being inert, with the recommendation to remove it;
`insert_audio_file` needing a real bridge handler, which his fork calls `InsertAudioFile` as
this one now does; and the shifted-argument track naming bug whose remaining cases were
`create_bus` and `add_parallel_compression`. @SNChicago credited that fork in PR #9, which is
how it was found. The implementations here were written independently, but the diagnoses were
his first, and he had never opened an issue or PR here to say so.

**And to Caio Lins ([@caio-soundraw](https://github.com/caio-soundraw)), who identified the
macOS bridge-path failure in February 2026**, six months before the fix below, working around
it with a wrapper that resolved `~/Library/Application Support/REAPER/Scripts/mcp_bridge_data`
and logged the resolved directory, which is the same path and the same diagnostic this release
builds in. He also independently fixed the MIDI call-path bugs in his fork.

**Breaking:** `create_project`'s `name` parameter is removed. It never had any effect, and
callers still passing it are ignored rather than errored, but the published input schema
changes.

### Fixed
- **macOS and Linux users could not connect at all.** The bridge directory was built from a
  Windows-only `%APPDATA%` string, which does not expand on POSIX. It collapsed into a single
  relative directory name, got created in whatever folder the MCP client happened to be in,
  and the server spent every call talking to a directory REAPER had never heard of. Every
  call timed out after 5 seconds and the error blamed the bridge script, which was the one
  thing that was fine. The path is now resolved per platform, mirroring the bridge's own
  `GetResourcePath()`. The Windows path is byte-identical to before, so existing installs
  see no change. *(Identified by @caio-soundraw in February 2026, six months before this fix.)*
- **The wheel did not contain the bridge script.** `uvx twelvetake-reaper-mcp`, the install
  in the README, handed you a server and no bridge, unpacked into a throwaway cache with no
  path to dig it out of. Step 1 of the documented install could not be performed by the
  documented install method.
- **`track_fx_get_list` did not return an FX list.** It documented an `fx` array of index,
  name and enabled state, but called `GetTrackInfo`, whose payload carries only `fx_names`:
  bare strings, no index, no bypass state. Read-before-write on an FX chain was impossible,
  and a bypassed plugin was indistinguishable from an active one. It now has its own handler
  returning `fx[{index, name, enabled, offline}]` plus `fx_count`. *(Diagnosed and fixed by
  @SNChicago in PR #9, who credited @fadelabs' audit, which had named both the bug and this
  exact fix first.)*
- **`create_project(name)` ignored the name and saved your project instead.** The name was
  never sent to REAPER. Worse, passing one triggered a stray `Main_SaveProject`, which is a
  plain Ctrl+S: on a brand-new untitled project REAPER either raises a modal Save dialog,
  which blocks the bridge until a human clicks it, or writes a file nobody asked for. The
  save is gone. *(Diagnosed by @SNChicago in PR #9; @fadelabs' audit independently reached the
  same recommendation to remove the parameter.)*
- **`create_bus` and `add_parallel_compression` never named the bus.** A spurious leading
  argument shifted every other argument along, landing the name where the write flag belongs,
  where it coerced to false. The call became a silent read: the bus was created, kept its
  default name, and the tool reported success. Both now report an error if naming fails,
  including the index of the track they left behind. *(The remaining cases of the shifted-argument
  bug @fadelabs' audit reported against `insert_track`.)*
- **`insert_audio_file` ignored `track_index` and `position` entirely.** It called ReaScript's
  `InsertMedia(file, mode)`, which takes two arguments, with four, so both simply fell off the
  end. Audio landed on whatever track happened to be selected, at the edit cursor, and the tool
  reported success. It now has a bridge handler that aims the track and position deliberately
  and then restores your selection and cursor. *(Diagnosed by @fadelabs, whose fork added an
  `InsertAudioFile` handler under that same name six weeks before this one.)*
- **`get_project_name` always returned an empty string.** The bridge read the name out of the
  second return value, but the underlying call writes into a buffer and returns the name as the
  first, so both the `ret` and `name` fields were empty for every caller since the tool existed.
  The `get_project_path` handler two doors down had always done this correctly.
- **`get_track` never returned the `volume_db` and `pan` it has documented since 1.0.** They
  were simply absent from the payload, and nothing else exposed single-track volume or pan
  either: the only way to read them was `get_project_summary`, for the whole project at once.
  Both are now returned, along with `volume` in linear form.
- **`add_fx_envelope_point` returned a boolean in a field called `point_index`.** Feeding that
  into `delete_fx_envelope_point` coerced `true` to `1`, so you deleted envelope point 1 rather
  than the point you had just added. It now resolves and returns the real index, and reports
  failure instead of claiming success.
- **A small number could silently shorten a call.** The bridge's JSON decoder rejected
  scientific notation, so `1.2e-05` (which is what a -100 dB gain becomes) decoded to nothing,
  punched a hole in the argument array, and Lua's length operator stopped at the hole. The
  call arrived with arguments missing rather than failing.
- **A comma inside a name split one argument into two.** The array scanner was not
  string-aware, so a track called `Gtr, DI` shifted every argument after it.
- **A request the bridge could not parse produced silence.** No response was written at all,
  so the server sat out its full timeout and then reported the wrong cause. Malformed requests
  now get an immediate, named error.
- **The bridge stole focus from the arrange view on every call.** `ShowConsoleMsg` raises the
  console window. Per-call logging is now off by default; errors and the startup banner still
  print. Set `REAPER_MCP_DEBUG=1` to get it back.

### Known, not fixed
- The bridge still probes 1000 files per timer tick while idle, roughly 30,000 failed file
  opens per second on REAPER's UI thread. A directory-enumeration fix was written and then
  reverted during live testing: it makes the per-tick cost scale with the number of files in
  the bridge directory, and orphaned `response_N.json` files accumulate there (a timed-out
  call leaves its response behind until that slot recycles), so round-trip time degraded from
  0.07s to 0.53s with only 60 stale files present and got worse from there. Fixing this
  properly means bounding that directory or changing the request-file protocol, and a protocol
  change has to ship on both halves at once.

### Added
- `twelvetake-reaper-mcp --install-bridge [DIR]` copies the bridge script into REAPER's
  Scripts folder, backing up any existing copy. Explicit and opt-in: the server never writes
  into your REAPER installation on its own. `--version` and `--help` also added.
- A bridge version handshake. The server probes the deployed script once per session and
  refuses to run against one older than it needs, naming the fix, rather than failing later
  with a confusing per-tool error. REAPER being closed is not mistaken for a stale bridge.
- Timeout errors now include the resolved bridge directory, which turns "it just times out"
  into a one-look diagnosis.
- The server refuses to start against a bridge directory that cannot work, and logs the
  directory it resolved to stderr at startup.

### Changed
- `requires-python` is now `>=3.10`, and the 3.8/3.9 classifiers are gone. CI has only ever
  tested 3.10 and up; the old claim gave 3.8 users a clean install and a broken runtime.
- Platform path resolution and the packaging declaration are both covered by tests that run in
  CI, so a `%APPDATA%`-class regression, or a wheel that quietly stops shipping the bridge
  script, fails a test rather than waiting for a user to hit it. A macOS and Windows runner
  matrix is planned but not yet enabled.
- The bridge's JSON decoder, the FX list response shape, and the tools/list payload size are
  now covered by tests that run without REAPER.

### Removed
- `create_project`'s `name` parameter. See the breaking note above.

## [1.6.0] - 2026-07-17

MIDI Utilities: 13 tools for editing notes that already exist. **The bridge changed — reinstall
`reaper_mcp_bridge.lua` in REAPER.**

Every new tool takes the same optional filter — a pitch range, an onset window in beats from the
item start, and a channel — so you can target a phrase without selecting anything by hand. Timing
is in beats, pitch in semitones, and each tool is a single undo step.

### Added
- `transpose_midi_notes` — shift pitch. A note pushed outside 0-127 is left where it is and
  reported in `skipped`; it is never wrapped to another octave or dropped.
- `snap_midi_notes_to_scale` — snap off-key notes onto a scale. 14 named scales (plus `ionian` /
  `aeolian` / `natural_minor` aliases) or a custom list of intervals. `nearest` breaks a tie
  toward the middle of the selection, so a line does not drift; `up`/`down` skip rather than
  fall back to the other direction.
- `quantize_midi_notes` — snap onsets to the **project** bar/beat grid, so notes land where the
  ruler says a 16th is. `strength` tightens partway; `swing` pushes the off-beats late.
- `nudge_midi_notes` — shift notes in time; lengths preserved.
- `stretch_midi_notes` — scale timing about a fixed pivot (half-time, double-time, any ratio);
  the phrase keeps its rhythm while changing speed.
- `legato_midi_notes` — run each note's end to the next onset, or set every note to one length.
  Never shortens in `connect` mode, and leaves gaps wider than `max_gap_beats` as rests.
- `humanize_midi_notes` — seeded gaussian timing + velocity jitter. The RNG runs on the server,
  not in REAPER, so the same take with the same seed is byte-identical every time.
- `strum_midi_notes` — roll a chord out into a strum; invents no notes.
- `ramp_midi_note_velocities` — linear velocity ramp across a phrase; notes sharing an onset get
  one velocity, so a chord stays a chord.
- `scale_midi_note_velocities` — multiply, set, or compress velocities toward a pivot.
- `set_midi_note` — edit one note's pitch, velocity, timing or channel.
- `get_selected_midi_notes` — read the notes selected in REAPER's editor.
- `remove_overlapping_midi_notes` — trim or delete overlapping same-pitch notes. The only tool
  here that removes notes, and the only one flagged `destructive`. Chords, the same pitch on
  another channel, and notes that merely touch are never treated as overlaps.

### Changed
- Every MIDI note returned by the server now carries **`start_beat` / `end_beat`** — the note's
  position in beats from its item's start — alongside the existing `start_time` / `end_time`
  seconds. These feed the new tools' beat filters exactly, so a position you read back can be
  passed straight into a filter. Added to `get_midi_notes` too; no existing field was removed.
- Timing throughout is computed in quarter-notes rather than seconds, so the tools behave
  correctly on tempo-mapped projects.

### Removed
- Five dead MIDI handlers that no tool could reach (`QuantizeItem`, `TransposeMIDINotes`,
  `QuantizeMIDINotes`, `HumanizeMIDITiming`, `AnalyzeMIDIPattern`). They were unreachable from
  every public entry point, so no shipped behavior changes. Among them: a "quantize" that
  returned `ok` without touching a note, and a humanize with a hardcoded PPQ that silently
  restretched notes.

## [1.5.1] - 2026-07-05

Documentation release. No changes to the server, tools, or bridge — you do **not** need to
reinstall `reaper_mcp_bridge.lua`.

### Changed
- README: removed a non-technical credential sentence from the introduction, and fixed the
  tools badge link (`TwelveTake` → `TwelveTake-Studios`).

## [1.5.0] - 2026-06-22

Wire-contract fix. **The bridge changed; reinstall `reaper_mcp_bridge.lua` in REAPER** so empty
list responses serialize correctly. Shipped as a minor (not a patch) because it changes the JSON
shape of responses.

### Fixed
- Empty list fields serialized as `{}` (a JSON object) instead of `[]`. The bridge JSON encoder
  inferred array-ness from `#v > 0`, which is false for an empty table, so any empty list response
  came back as an object — affecting `fx_names`, `tracks`, `items`, `markers`, `regions`, `takes`,
  MIDI `notes`, envelope `points`, MIDI `distribution`, and the empty results of `get_markers` /
  `get_regions` / `get_selected_tracks` / `get_selected_items`. Strict consumers that type-check or
  compare `== []` broke on the wrong shape. Fixed with an array-marker metatable (`as_array`) so
  tagged tables always encode as arrays even when empty; all 20 array-construction sites that can
  reach the client empty are tagged. The change is additive — unmarked empty tables still encode as
  `{}`, so genuine objects are unaffected. Covered by a new headless encoder regression test.

## [1.4.2] - 2026-06-19

Bug-fix release. **The bridge changed; reinstall `reaper_mcp_bridge.lua` in REAPER for the
`get_track_items` fix.**

### Fixed
- `get_track_items` / `get_selected_items` crashed (bridge error: `GetTakeName` "MediaItem_Take
  expected") on any item with no active take — they passed the *item* to `GetTakeName`, which only
  accepts a take. Now guarded: empty-take items return a blank name instead of erroring. Found by
  exercising `explode_takes` against a real multi-take project.
- `run_action_by_name` did not resolve named commands: it passed the name straight to
  `Main_OnCommandEx` (which expects a numeric id), so named commands (`_RS...`, SWS `_SWS_...`)
  silently did nothing. Now resolves via `NamedCommandLookup` first and returns a clean "not found"
  error if unknown; numeric command-id strings run directly.

## [1.4.1] - 2026-06-19

Bug-fix release: four pre-existing tool bugs surfaced by a new live-REAPER regression suite,
including a `delete_track` data-loss bug. **The bridge changed — reinstall
`reaper_mcp_bridge.lua` in REAPER to pick up the `track_fx_get_name` and
`set_midi_note_velocity` fixes.**

### Fixed
- **`delete_track` deleted the wrong track (data loss).** It sent a spurious leading `0` to the
  bridge `DeleteTrack` handler, which reads its first argument as the track index — so it always
  deleted **track 0**, ignoring the index passed. Now sends the index directly. Found by the
  live-REAPER test suite.
- `insert_track`'s `name` argument silently did nothing (the same leading-`0` mistake in its
  `GetSetMediaTrackInfo_String` call named track 0 with a bogus field). Now names the inserted
  track correctly.
- `track_fx_get_name` returned an error instead of the FX name. Its bridge handler required 4
  arguments while the tool sends 3 (the 4th, buffer size, is optional and defaults to 256); the
  handler now requires 2 (track + fx index), matching its own error message and the take-FX
  equivalent. Found by the new live-REAPER test suite.
- `set_midi_note_velocity` never worked: it sent raw indices through `MIDI_SetNote` (which the
  bridge passed straight to an API expecting a take pointer) and its five `None` placeholder
  arguments collapsed below the handler's arg-count guard. Now routes through a new
  `SetMIDINoteVelocity` bridge handler that resolves the MIDI take and sets only the velocity.

## [1.4.0] - 2026-06-16

### Added — ReaEQ band control (5 tools)
Dedicated ReaEQ control: `find_eq`, `get_eq_bands`, `set_eq_band`, `get_eq_band_enabled`,
`set_eq_band_enabled`. Read and set EQ bands in real units — frequency in Hz, gain in dB, Q —
with REAPER-formatted values returned for readability.

Band API and tool design from [@nuxero](https://github.com/nuxero)'s
[PR #6](https://github.com/TwelveTake-Studios/reaper-mcp/pull/6). The bridge had no EQ
handlers, so those were added (`TrackFX_GetEQParam`, `TrackFX_SetEQParam`, `TrackFX_GetEQ`,
`TrackFX_GetEQBandEnabled`, `TrackFX_SetEQBandEnabled`, `TrackFX_GetFormattedParamValue`), and
the gain dB↔normalized mapping was extended against live REAPER 7.x to span ReaEQ's full
boost/cut range. Live-verified end to end.

### Added — Nix flake dev shell
A flake-based development shell (`nix develop`, or auto-activated via direnv) that pins
Python 3.12 and manages a virtualenv. From [@nuxero](https://github.com/nuxero)'s
[PR #7](https://github.com/TwelveTake-Studios/reaper-mcp/pull/7), broadened to all four default
systems with the venv tooling aligned to Python 3.12. Verified on **x86_64-linux** (the shell
builds; Python 3.12, pip, virtualenv, and the venv hook all work). The macOS (**Darwin**) shells
evaluate but have **not** been tested — no macOS host was available.

## [1.3.2] - 2026-06-12

Bug-fix release completing the generic-fallback sweep started in v1.3.1: a systematic audit
of every tool's bridge call path found 16 more silently broken tools (calling nonexistent
API names, or pointer-requiring APIs the generic fallback cannot service). 158 tools.

### Fixed
- **Bridge JSON decoder corrupted Windows paths.** Escape sequences were unescaped with
  sequential replacements and no `\\` handling, so any path segment starting with
  `r`, `n`, `t`, `b`, or `f` after a backslash was mangled (e.g. `...\Temp\reaper.wav`
  rendered to `...\Temp\_eaper.wav` via a stray carriage return). Now a single-pass
  decoder that consumes `\\` atomically. Affected every string argument crossing the
  bridge on Windows.
- **MIDI:** `delete_midi_note`, `clear_midi_item`, `get_midi_item`.
- **Item editing:** `split_item` (returns the new right-half item index),
  `duplicate_item` (via action 41295).
- **Envelopes:** `add_envelope_point` (its handler only accepted a raw envelope pointer,
  which the server never sends — it never worked), `get_envelope_point_count`,
  `get_envelope_points`, `delete_envelope_point`, `clear_envelope`,
  `arm_track_envelope` (ARM via state chunk — REAPER has no direct API).
- **Project:** `get_undo_state` (via `Undo_CanUndo2`/`Undo_CanRedo2`),
  `set_time_signature` (tempo/time-sig marker at project start),
  `render_project` (sets render file/bounds/format, renders dialog-free via action 42230;
  `.wav` extension selects WAV output). New explicit `overwrite` parameter: an existing
  target file returns a clean error unless `overwrite=True` — REAPER's own behavior on
  existing files (prompt vs auto-increment) is a user preference, and its overwrite
  prompt blocks unattended rendering.
- `get_fx_presets` now returns the preset count + current preset (REAPER's API cannot
  enumerate preset names — documented in the response).

### Changed
- `save_fx_preset` and `render_region` now return **clear documented errors** instead of
  silent failures: REAPER's API cannot save named FX presets (workaround suggested), and
  region rendering is deferred to the v1.9 render suite (workaround: `render_project`
  with explicit bounds).

## [1.3.1] - 2026-06-10

Bug-fix release — **with thanks to Héctor Zelaya ([@nuxero](https://github.com/nuxero)),
whose [PR #1](https://github.com/TwelveTake-Studios/reaper-mcp/pull/1) diagnosed the broken
call paths and contributed several of the fixes and tools ported here, and to
[@freke70](https://github.com/freke70), whose
[issue #3](https://github.com/TwelveTake-Studios/reaper-mcp/issues/3) independently diagnosed
the same MIDI call-path bugs and the startup `__name__` override.** 158 tools total.

### Fixed
- `create_midi_item`, `add_midi_note`, `add_midi_notes_batch`, `get_midi_notes`,
  `get_item_info`, all six `set_item_*` tools, and `get_track_peak` were silently broken:
  they called raw REAPER API names that fell through to the bridge's generic fallback,
  which cannot resolve track/item/take pointers from indices. All now route through
  explicit bridge handlers. *(Diagnosis and several fixes from @nuxero's PR #1; the MIDI
  call-path bugs were also reported independently by @freke70 in issue #3.)*
- `add_midi_note` / `add_midi_notes_batch` now use **musical timing in beats**
  (`start_beat`, `length_beats`) instead of the former PPQ arguments — clearer for AI use
  and matching the bridge's actual time-based semantics. (Signature change is treated as a
  fix: the previous tools never worked.)
- Removed the module-level `__name__` override that prevented
  `python reaper_mcp_server.py` from starting (the `if __name__ == "__main__"` guard could
  never fire; only the pip console script worked). *(Independently reported by @freke70 in
  issue #3.)*

### Added *(from PR #1, @nuxero)*
- `track_fx_add_by_name` optional `position` argument (insert anywhere in the chain).
- `track_fx_move` — reorder FX within a track's chain.
- `get_track_peak_hold` / `clear_all_peak_indicators` — peak-hold metering for gain staging.
- `get_track_master_send` / `set_track_master_send` — control the master/parent send.

## [1.3.0] - 2026-06-10

**Takes & Take FX** — 18 new tools (135 → 153), fully backward compatible. The multi-take
release: per-take FX control and take management/comping. All tools live-verified against
REAPER 7.74.

### Added — Takes & comping (Phase B, 7 tools)
- `get_takes`, `get_active_take`, `set_active_take` — list and switch takes by
  `(track_index, item_index, take_index)`.
- `explode_takes` (action 40642, in place), `crop_to_active_take` (40131),
  `delete_take` (40129) — action IDs verified against live REAPER 7.74.
- `select_comp_lane` — REAPER 7 fixed-lane comping via the `C_LANEPLAYS` track attribute
  (no mouse-dependent actions); errors clearly if the track is not in fixed-lane mode.

### Added — Take FX (Phase A, 11 tools)
- Per-take (per-item) FX control mirroring the `track_fx_*` tools, using REAPER's `TakeFX_*`
  API. Every take is addressed by `(track_index, item_index, take_index)`:
  `take_fx_get_count`, `take_fx_get_list`, `take_fx_add_by_name`, `take_fx_delete`,
  `take_fx_get_name`, `take_fx_get_enabled`, `take_fx_set_enabled`, `take_fx_get_num_params`,
  `take_fx_get_param_name`, `take_fx_get_param`, `take_fx_set_param`.
- New conventions for new tools (from v1.3.0 onward): tool annotations
  (read-only / destructive / idempotent hints) and input validation on index arguments.

### Changed
- `pyproject.toml`: bumped `mcp` floor to `>=1.2.0` (guarantees the `ToolAnnotations` API).

## [1.2.1] - 2026-06-09

Infrastructure release — no tool contract changes.

### Added
- Mocked pytest suite (`tests/`) that exercises tools without REAPER running.
- GitHub Actions CI (ruff + pytest on Python 3.10–3.13).
- `dev` optional-dependency group and `ruff` configuration in `pyproject.toml`.

### Changed
- Rewrote `test_connection.py` to test the **file bridge** (the supported path) instead
  of the deprecated HTTP server. Now pure standard library — no `httpx` needed to smoke-test.
- Documented the file-based Lua bridge as the only supported communication path.

### Deprecated
- HTTP bridges (`reaper_web_server.lua` / `reaper_web_server.py`). Kept for existing users
  but no longer maintained; they will not receive new tools and may be removed in v2.0.

## [1.2.0] - 2026-06-09

### Added
- FX parameter automation tools (5): `get_fx_envelope`, `get_fx_envelope_points`,
  `add_fx_envelope_point`, `delete_fx_envelope_point`, `clear_fx_envelope` — read and write
  automation envelopes for individual FX parameters.
- `.github/PULL_REQUEST_TEMPLATE.md` for contributors.

### Changed
- Updated `reaper_mcp_bridge.lua` with handlers for the new FX envelope tools.
- Hardened `.gitignore` (ignores `.claude/` and local tooling artifacts).

Total tools: **135**.

## [1.1.0] - 2025-12-14

### Added
- `get_project_summary()` — one-call overview of project state (tracks, tempo, markers, length).
- GitHub sponsorship links (Buy Me a Coffee, Ko-fi).
- README "highlights" section.

Total tools: **130**.

## [1.0.0] - 2025-12

### Added
- Initial public release: **129 MCP tools** for controlling REAPER DAW.
- Track operations, FX control, routing/sidechain, transport, project management,
  MIDI composition, audio item editing, markers/regions, automation, selection/editing,
  and mixing/mastering helpers.
- File-based communication bridge (default) plus optional HTTP mode
  (Lua and Python in-REAPER servers).

[1.6.3]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.6.3
[1.6.2]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.6.2
[1.6.1]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.6.1
[1.6.0]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.6.0
[1.5.1]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.5.1
[1.5.0]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.5.0
[1.4.2]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.4.2
[1.4.1]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.4.1
[1.4.0]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.4.0
[1.3.2]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.3.2
[1.3.1]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.3.1
[1.3.0]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.3.0
[1.2.1]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.2.1
[1.2.0]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.2.0
[1.1.0]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.1.0
[1.0.0]: https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.0.0

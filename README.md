# REAPER MCP

By [TwelveTake Studios LLC](https://twelvetake.com)

**Mixing, editing and mastering in REAPER, with your AI assistant.**

REAPER MCP brings your AI assistant into the project you have open in REAPER. Tell it what you want
to hear, and it makes the changes in your project: levels and effects, parts and edits, and the
finished master.

![A song in REAPER with its sections marked, and the rhythm guitars automated by section](https://raw.githubusercontent.com/TwelveTake-Studios/reaper-mcp/main/images/hero.png)

*The rhythm guitars sit 3 dB back in each verse and come up 2 dB in each chorus, automated from the
song's section markers.*

Free and open source. Windows, macOS and Linux. Works with Claude Desktop, Claude Code, the ChatGPT
desktop app, Codex, Gemini CLI, GitHub Copilot, Cursor and other AI apps that support MCP servers.
[twelvetake.com/tools/reaper-mcp](https://twelvetake.com/tools/reaper-mcp/)

**Version:** 1.18.0

## What It Does

### Mixing

Tell your assistant what you hear, in your own words. It measures the level and tone of the tracks
involved, makes the changes, and tells you what it changed, so you can ask for more, less or something different. You never have to name a plugin or
a setting.

- "The vocal gets lost in the chorus."
- "The kick and the bass are fighting. Clean up the low end."
- "Spread the backing vocals out wide and tuck them behind the lead."
- "Use the vocal effects from my last song on this vocal."

![REAPER's mixer with the drums on one fader, the bass making room for the kick, and a reverb for the vocal](https://raw.githubusercontent.com/TwelveTake-Studios/reaper-mcp/main/images/mixing.png)

*The drums share one fader, the bass dips each time the kick hits so the two stay clear, and the
lead vocal has its own reverb.*

### Parts and MIDI

Your assistant writes MIDI parts on request: a bass line that follows your chords, a drum pattern,
a chord progression. It also reworks what you played. It tightens the timing and keeps the groove,
moves a part to another key, puts stray notes back in key, makes a part build from soft to loud,
and adds sustain pedal, pitch bends and swells.

- "Write a bass line for the verse that follows the piano part."
- "Tighten the drums, but keep the swing."
- "Make the piano build through the last chorus."

![A keyboard part in REAPER's MIDI editor, played harder chord by chord, with a swell underneath](https://raw.githubusercontent.com/TwelveTake-Studios/reaper-mcp/main/images/midi.png)

*A keyboard part that builds through the chorus: each chord is played harder than the last, with a
swell in volume underneath.*

### Recording

Your assistant sets up a session for you to play into. It names and arms the tracks, sets their
inputs and monitoring, and adds a click that follows the song's tempo changes.

- "Set up four tracks for drums and a click, armed and ready to record."
- "Add a second guitar track with the same input, and turn monitoring on."

![Four drum tracks in REAPER, armed for recording on inputs 1 to 4, above a click track](https://raw.githubusercontent.com/TwelveTake-Studios/reaper-mcp/main/images/recording.png)

*Four drum tracks armed on inputs 1 to 4 with monitoring on, and a click that follows the song's
tempo, ready to record.*

### Editing

Your assistant edits the recordings in your project. It cuts, moves, trims and fades clips, finds
the silences in a recording, and plays the take you pick for each part of the song.

- "Use the second take for the first verse and the third take for the chorus."
- "Remove the silence between phrases on the vocal track, with a short fade on each clip."

![Three vocal takes stacked in REAPER, with the second take chosen to play](https://raw.githubusercontent.com/TwelveTake-Studios/reaper-mcp/main/images/editing.png)

*Three vocal takes stacked in REAPER, with the second one chosen to play.*

### Mastering and Delivery

Your assistant measures your mix the way streaming services and mastering engineers do: how loud it
is overall, how high its loudest peaks reach, how much it moves between quiet and loud passages,
and how it balances lows against highs and left against right. It tells you what it found, makes
the changes you agree to and renders the finished files.

- "Is this master ready for Spotify? Fix anything that falls short."
- "Export every song on the album as its own file."

![REAPER's loudness report for a finished master, with the song's sections above the graph](https://raw.githubusercontent.com/TwelveTake-Studios/reaper-mcp/main/images/measurement.png)

*How loud the finished master plays in each section of the song, and how much its loudness moves
from verse to chorus.*

### Song Sections

Mark the sections of your song with markers or regions, and name them Verse, Chorus, Bridge or
Solo. Your assistant uses those names to mix and master by section. You can ask it to raise the
guitars in each chorus, add reverb to the vocals in the bridge, or compare the loudness of the first
and last chorus.

In REAPER, Shift+M adds a marker at the edit cursor and asks for its name. Your assistant can also
add the markers for you.

## Control and Privacy

- Your assistant works in the project open in REAPER, and you see each change as it makes it.
- Each change your assistant makes is its own named step in REAPER's undo history, so Ctrl+Z
  (Cmd+Z on a Mac) takes back one change at a time.
- You can keep your assistant to the project folders you choose. See
  [Limiting What Your Assistant Can Reach](#limiting-what-your-assistant-can-reach).
- REAPER MCP never sends your recordings to your assistant. It sends information about your
  project, such as track names, settings, MIDI notes and measurements.
- REAPER MCP makes no internet connections. What your assistant learns about your project goes only
  to the AI service you use.

## Testing

Every release is tested inside REAPER before it ships. Version 1.17.1 passed 496 checks in
REAPER 7.86. Its loudness readings are checked against the reference recordings broadcasters use to
test loudness meters, and they match within the published limits.

## Getting Started

You need REAPER and an AI app that supports MCP servers. If your AI app can run commands on your
computer, copy this request into it:

```
Set up the TwelveTake Studios REAPER MCP server for me.
1. Install uv if it is not installed, so the uvx command is available.
2. Add an MCP server named "reaper" to your settings that runs:
   uvx twelvetake-reaper-mcp
3. Install the REAPER bridge and have REAPER start it at launch:
   uvx twelvetake-reaper-mcp --install-bridge --autostart
4. Tell me to restart REAPER and this app, then to ask you how many
   tracks are in my project.
```

Your assistant installs REAPER MCP, connects it to REAPER and has REAPER start it each time REAPER
opens. When your assistant answers with the number of tracks in your project, everything is
connected.

If your AI app cannot run commands, follow [Manual Installation](#manual-installation).

### Updating

Ask your assistant to update REAPER MCP, then restart your AI app. REAPER picks up the new version
without a restart. If you installed with ReaPack, choose **Extensions > ReaPack > Synchronize
packages**, then restart your AI app.

## Manual Installation

REAPER MCP has two parts: the server, which your AI app runs, and the bridge, a script that runs
inside REAPER. The bridge comes with the TwelveTake MCP Analyzer, the plugin your assistant measures
with.

### Connecting Your AI App

Add REAPER MCP in your AI app's MCP settings, or in its configuration file (for example
`.mcp.json`):

```json
{
  "mcpServers": {
    "reaper": {
      "command": "uvx",
      "args": ["twelvetake-reaper-mcp"]
    }
  }
}
```

VS Code uses a top-level `servers` key with `"type": "stdio"` in place of `mcpServers`. The app
starts the server itself through [uv](https://docs.astral.sh/uv/), so there is nothing else to
install.

### Installing the Bridge with ReaPack

If you use [ReaPack](https://reapack.com/), open **Extensions > ReaPack > Import repositories**:

![REAPER's Extensions menu with ReaPack's Import repositories highlighted](https://raw.githubusercontent.com/TwelveTake-Studios/reaper-mcp/main/images/reapack-menu.png)

and paste this address:

```
https://github.com/TwelveTake-Studios/reaper-mcp/raw/main/index.xml
```

![ReaPack's Import repositories dialog with the address pasted in](https://raw.githubusercontent.com/TwelveTake-Studios/reaper-mcp/main/images/reapack-import.png)

Then open **Extensions > ReaPack > Browse packages**, find **TwelveTake REAPER MCP bridge**,
right-click it, choose **Install**, and click **OK**:

![ReaPack's package browser with Install highlighted for the bridge](https://raw.githubusercontent.com/TwelveTake-Studios/reaper-mcp/main/images/reapack-install.png)

ReaPack adds the bridge to REAPER's action list and installs the analyzer. Run it as described in
[Running the Bridge](#running-the-bridge).

### Installing the Bridge by Hand

1. Copy `reaper_mcp_bridge.lua` to your REAPER Scripts folder:
   - Windows: `%APPDATA%\REAPER\Scripts\`
   - macOS: `~/Library/Application Support/REAPER/Scripts/`
   - Linux: `~/.config/REAPER/Scripts/`
2. Copy `twelvetake_mcp_analyzer.jsfx` to `Effects/TwelveTake/`, next to that Scripts folder. Your
   assistant's measurements need it; nothing else does.
3. Load and run the bridge as described below.

### Running the Bridge

Open **Actions > Show action list**:

![REAPER's Actions menu with Show action list highlighted](https://raw.githubusercontent.com/TwelveTake-Studios/reaper-mcp/main/images/bridge-actions-menu.png)

Click **New action > Load ReaScript**:

![The action list with the New action menu open and Load ReaScript highlighted](https://raw.githubusercontent.com/TwelveTake-Studios/reaper-mcp/main/images/bridge-load-reascript.png)

Select `reaper_mcp_bridge.lua` in the Scripts folder and click **Open**:

![The Load Script dialog in REAPER's Scripts folder with reaper_mcp_bridge.lua selected](https://raw.githubusercontent.com/TwelveTake-Studios/reaper-mcp/main/images/bridge-load-dialog.png)

The bridge is now in the action list. Select it and click **Run**:

![The action list filtered to the bridge script, ready to run](https://raw.githubusercontent.com/TwelveTake-Studios/reaper-mcp/main/images/bridge-run.png)

The bridge runs in the background, without a window, until you close REAPER. Next time, type
`mcp bridge` in the action list's filter box to find it. To have REAPER start it every time it
opens, ask your assistant to run `uvx twelvetake-reaper-mcp --autostart`, or
`uvx twelvetake-reaper-mcp --install-bridge --autostart` if you did not install with ReaPack. It
adds a marked block to `__startup.lua` in REAPER's Scripts folder, backs the file up first and
leaves the rest of it alone. `--remove-autostart` takes the block out again.

Then ask your assistant how many tracks are in your project. A number back means everything is
connected.

### Updating by Hand

Run `uvx twelvetake-reaper-mcp@latest --install-bridge`, then restart your AI app. The bridge
running in REAPER loads the new script by itself and the command reports it, for example
`The running bridge reloaded itself: 1.14.2 -> 1.14.3.` Your AI app starts the newest server the
next time it launches. After a ReaPack sync, the server asks the running bridge to reload when the
bridge is older than the server; `uvx twelvetake-reaper-mcp --reload-bridge` does it at once.

## Limiting What Your Assistant Can Reach

By default your assistant can work in any project REAPER opens, and can open, import and render
files anywhere your user account can. To keep it to the folders you choose, ask your assistant to
limit REAPER MCP to them, or set `REAPER_MCP_ALLOWED_PATHS` yourself in your AI app's settings for
this server. Separate folders with `;` on Windows and `:` on macOS and Linux:

```json
"env": {
  "REAPER_MCP_ALLOWED_PATHS": "/Users/studio/Music/Approved Projects"
}
```

With it set:

- Every tool is refused unless the project open in REAPER is saved inside one of the folders.
  `open_project` still works, so your assistant can open an approved project.
- The file paths given to `open_project`, `insert_audio_file`, `render_project`, `render_region`,
  `render_stems`, `render_regions`, `get_project_file_fx` and `import_fx_from_project` must be full
  paths inside one of the folders.
  Symbolic links are followed.
- `run_action` and `run_action_by_name` are refused, because a REAPER action can open, save or
  render any file. Set `REAPER_MCP_ALLOW_ACTIONS=1` to allow them.
- A project that has never been saved can still be worked on. Set `REAPER_MCP_ALLOW_UNSAVED=0` to
  refuse it, and `create_project` with it.

To take tools away from your assistant, set `REAPER_MCP_DISABLED_TOOLS` to their names, separated
by commas. It works with or without folder limits.

Some AI apps accept only a limited number of tools. To offer fewer, set `REAPER_MCP_TOOL_GROUPS` to
the groups you use, separated by commas: `tracks`, `mixing` (FX, sends and presets), `midi`,
`editing` (items, takes and selection), `markers` (markers, regions, tempo and the metronome),
`automation` and `delivery` (rendering and measuring). The project, transport and undo tools are
always offered.

When the server starts, it prints the limits in force, and most AI apps keep that in their server
log. `twelvetake-reaper-mcp --show-access` prints the same lines. A setting the server cannot read, such
as a folder that is not a full path, stops it from starting.

These limits govern what your assistant can ask for through REAPER MCP. They are not an operating
system sandbox: REAPER itself, and anything else on the computer, can still reach every file your
user account can. For a hard boundary, also run REAPER under a user account that can see only the
approved folders.

## Settings

| Setting | Default | What it does |
|---------|---------|--------------|
| `REAPER_FILE_TIMEOUT` | `5.0` | Seconds to wait for REAPER to answer a call, except for rendering and measuring. REAPER answers only after the work finishes, so a slow operation such as freezing a track or opening a project can report a timeout while REAPER completes it normally. A higher value also delays the report when the bridge is not running. |
| `REAPER_RENDER_TIMEOUT` | `600` | Seconds to wait for a render or a measurement (`render_project`, `render_stems`, `render_regions` and the measuring tools), which run at roughly real time. Stems through the master and region files wait this long for each file. Raise it for renders longer than ten minutes. |
| `REAPER_BUSY_TIMEOUT` | `90` | Extra seconds to wait when REAPER is running but held up, for example while it saves a large project. |
| `REAPER_MP3_KBPS` | `320` | Bit rate of an MP3 made with `render_project` or `render_region`, in kbps. A project already set to render MP3 keeps its own MP3 settings. |
| `REAPER_FX_LOAD_TIMEOUT` | `60` | Seconds to wait for a plugin to load or unload when one is added, copied or removed, when an undo brings one back, when an FX chain or track template is loaded, and for each plugin `import_fx_from_project` loads. Raise it for instruments with large sample libraries. |
| `REAPER_MEASURE_AUDIBLE_DB` | `-60` | Level in dBFS above which `measure_loudness` and `measure_spectrum` count a track as playing, for `audible_seconds`. |
| `REAPER_MCP_ALLOWED_PATHS` | unset (no limit) | Folders your assistant may work in. See [Limiting What Your Assistant Can Reach](#limiting-what-your-assistant-can-reach). |
| `REAPER_MCP_ALLOW_UNSAVED` | `1` | With folder limits on, `0` refuses work on a project that has never been saved. |
| `REAPER_MCP_ALLOW_ACTIONS` | `0` | With folder limits on, `1` allows `run_action` and `run_action_by_name`. |
| `REAPER_MCP_DISABLED_TOOLS` | unset (none) | Comma-separated tool names the server does not offer. |
| `REAPER_MCP_TOOL_GROUPS` | unset (every group) | Comma-separated groups of tools to offer: `tracks`, `mixing`, `midi`, `editing`, `markers`, `automation`, `delivery`. The project, transport and undo tools are always offered. |
| `REAPER_BRIDGE_DIR` | REAPER's `Scripts/mcp_bridge_data` | The folder the server and the bridge exchange requests through. Set it for a portable REAPER. |
| `REAPER_MCP_DEBUG` | unset | Set to `1` before launching REAPER to see the bridge's start message and a console line for every call. |

## Troubleshooting

### Your assistant cannot reach REAPER

1. Make sure REAPER is open.
2. Make sure the bridge is running: type `mcp bridge` in REAPER's action list filter box and run it,
   or have REAPER start it each time it opens (see [Running the Bridge](#running-the-bridge)).
3. The error your assistant receives names the folder the server is waiting on. If REAPER is
   portable, set `REAPER_BRIDGE_DIR` to the `Scripts/mcp_bridge_data` folder inside it.

### The bridge will not load

Install it with `uvx twelvetake-reaper-mcp --install-bridge`, then load and run it from REAPER's
action list. REAPER runs the installed copy in its Scripts folder, not one in a download or a clone.

### A long operation reports a timeout

REAPER may still be finishing it. Raise `REAPER_FILE_TIMEOUT`, or `REAPER_RENDER_TIMEOUT` for long
renders and measurements.

## Support

For help with REAPER MCP, send a request through the
[TwelveTake Studios helpdesk](https://help.twelvetake.com/new?product=reaper-mcp). Include:

- Your REAPER version, from **Help > About REAPER** (on a Mac, **REAPER > About REAPER**).
- Your REAPER MCP version. Ask your assistant to run `uvx twelvetake-reaper-mcp --version`.
- How you installed REAPER MCP: through your assistant, with ReaPack, or by hand.
- Your AI app and its version.
- Your computer's operating system and its version.
- What you asked your assistant, and its reply, word for word, including any error message.
- Whether the same thing happens in a new, empty project.

To report a problem in the code or to contribute, use
[GitHub issues](https://github.com/TwelveTake-Studios/reaper-mcp/issues).

## Tool Reference

Your assistant chooses these tools itself. This list is for AI assistants and developers.

### Track Operations (30 tools)

| Tool | Description |
|------|-------------|
| `get_track_count()` | Get total number of tracks (excluding master) |
| `get_track(index)` | Get track info (name, volume, pan, mute, solo, where it is hidden) |
| `get_all_tracks()` | Get info for all tracks |
| `get_master_track()` | Get master track info |
| `insert_track(index, name)` | Create a new track |
| `create_click_track(start, end, name)` | Add a click track that follows the tempo map |
| `delete_track(index)` | Delete a track |
| `set_track_name(index, name)` | Rename a track |
| `set_track_volume(index, db)` | Set volume in dB |
| `set_track_pan(index, pan)` | Set pan (-1 to 1) |
| `set_track_mute(index, mute)` | Mute/unmute track |
| `set_track_solo(index, solo)` | Solo/unsolo track |
| `set_track_phase(index, invert)` | Invert phase |
| `set_track_width(index, width)` | Set stereo width (0-2) |
| `set_track_channels(index, channels)` | Set how many channels a track carries, such as 32 for a drum plugin's separate outputs |
| `set_track_color(index, r, g, b)` | Set track color |
| `get_track_peak(index, channel)` | Get current peak level (dB) |
| `get_track_peak_hold(index, channel)` | Get held peak since last reset (dB) |
| `clear_all_peak_indicators()` | Reset peak hold on all tracks |
| `get_track_master_send(index)` | Get master/parent send state |
| `set_track_master_send(index, enabled)` | Enable/disable master send |
| `set_track_as_folder(index, depth)` | Set as folder parent/child |
| `move_tracks(indices, before_index, into_folder?)` | Move tracks above another track or to the end (a folder takes its children); `into_folder` makes them children of the track above |
| `set_track_display(indices, show_in_arrange?, show_in_mixer?, height?)` | Show or hide tracks in the arrange view and mixer; set track height |
| `arm_track(index, arm)` | Arm for recording |
| `set_track_input(index, input)` | Set record input |
| `set_track_monitor(index, mode)` | Set monitor mode |
| `save_track_template(track_indices, name, include_items?, overwrite?)` | Save tracks, a folder's children included, as a REAPER track template |
| `apply_track_template(name, after_track_index?)` | Add a saved track template's tracks where you want them |
| `list_track_templates(name_contains?)` | List saved track templates |

### FX Operations (27 tools)

| Tool | Description |
|------|-------------|
| `track_fx_get_count(index)` | Count FX on track |
| `track_fx_get_list(index)` | List all FX with details |
| `track_fx_add_by_name(index, name, position?)` | Add FX plugin (optionally at position) |
| `track_fx_move(index, fx_index, new_position)` | Reorder FX in the chain |
| `track_fx_copy_to_track(src_index, fx_index, dest_index, position?, move?)` | Copy or move FX with its settings to another track |
| `get_project_file_fx(rpp_path)` | List each track's FX in another saved project |
| `import_fx_from_project(rpp_path, src_index, fx_index, dest_index, position?)` | Copy FX (or the whole chain) with its settings and oversampling from another project |
| `track_fx_delete(index, fx_index)` | Remove FX |
| `track_fx_get_name(index, fx_index)` | Get FX name |
| `track_fx_get_enabled(index, fx_index)` | Check if enabled |
| `track_fx_set_enabled(index, fx_index, enabled)` | Enable/bypass FX, or with `fx_index` -1 the track's whole FX chain |
| `track_fx_set_offline(index, fx_index, offline?)` | Take a plugin offline, which keeps its settings and frees its memory, or bring it back |
| `track_fx_set_oversampling(index, fx_index, level)` | Set an FX plugin's oversampling, from off to about 768 kHz |
| `track_fx_get_num_params(index, fx_index)` | Count parameters |
| `track_fx_get_param_name(index, fx_index, param)` | Get parameter name |
| `track_fx_get_param(index, fx_index, param)` | Get parameter value |
| `track_fx_set_param(index, fx_index, param, value)` | Set parameter value |
| `get_fx_params(index, fx_index, item?, take?, name_contains?)` | Read any plugin's controls with the values the plugin shows, on a track or an item |
| `set_fx_param(index, fx_index, param, value, item?, take?)` | Set a control by its name and the value it should show ("-6 dB", "4:1", "On"), then read it back |
| `list_installed_fx(name_contains?, kind?)` | List the plugins installed in REAPER |
| `get_fx_presets(index, fx_index)` | List available presets |
| `get_fx_preset(index, fx_index)` | Get current preset |
| `set_fx_preset(index, fx_index, name)` | Load preset |
| `save_fx_preset(index, fx_index, name)` | Not supported: always returns an error, because REAPER's API cannot save a named FX preset |
| `save_fx_chain(track_index, name, fx_indices?, item_index?, take_index?, overwrite?)` | Save a track's or take's FX with their settings as an FX chain |
| `load_fx_chain(track_index, name, position?, item_index?, take_index?)` | Add a saved FX chain to a track or take, at the end or at a position |
| `list_fx_chains(name_contains?)` | List saved FX chains |

### ReaEQ Operations (6 tools)

Dedicated ReaEQ band control using REAPER's EQ-specific API, which handles ReaEQ's
non-linear parameter curves (dB gain, log frequency, log Q) correctly.

| Tool | Description |
|------|-------------|
| `find_eq(track, instantiate?)` | Find ReaEQ on a track (optionally add it) |
| `get_eq_bands(track, fx)` | Read all ReaEQ bands with human-readable values, each band's type and whether it is on |
| `set_eq_band(track, fx, bandtype, bandidx, paramtype, value, is_normalized?)` | Set a band parameter (Hz, dB, or Q) |
| `get_eq_band_enabled(track, fx, bandtype, bandidx?)` | Check whether a band is enabled |
| `set_eq_band_enabled(track, fx, bandtype, bandidx?, enabled?)` | Enable/disable a band |
| `set_eq_band_type(track, fx, band, band_type, enabled?)` | Change a band's type (High Pass, Low Pass, Notch and the rest) and switch it on or off |

### Take FX Operations (11 tools)

Per-take (per-item) FX, mirroring the track FX tools. Every take is addressed by
`(track_index, item_index, take_index)`.

| Tool | Description |
|------|-------------|
| `take_fx_get_count(track, item, take)` | Count FX on a take |
| `take_fx_get_list(track, item, take)` | List all take FX with details |
| `take_fx_add_by_name(track, item, take, name)` | Add FX plugin to a take |
| `take_fx_delete(track, item, take, fx)` | Remove FX from a take |
| `take_fx_get_name(track, item, take, fx)` | Get take FX name |
| `take_fx_get_enabled(track, item, take, fx)` | Check if enabled |
| `take_fx_set_enabled(track, item, take, fx, enabled)` | Enable/bypass take FX |
| `take_fx_get_num_params(track, item, take, fx)` | Count parameters |
| `take_fx_get_param_name(track, item, take, fx, param)` | Get parameter name |
| `take_fx_get_param(track, item, take, fx, param)` | Get parameter value |
| `take_fx_set_param(track, item, take, fx, param, value)` | Set parameter value |

### Take Management & Comping (8 tools)

Multi-take workflows: list/switch/delete takes, explode/crop, REAPER 7 fixed-lane comping.

| Tool | Description |
|------|-------------|
| `get_takes(track, item)` | List all takes (name + active flag) |
| `get_active_take(track, item)` | Get the active take index |
| `set_active_take(track, item, take)` | Switch which take plays |
| `set_take_name(track, item, name, take?)` | Rename a take, the active one by default (an item shows its active take's name) |
| `explode_takes(track, item)` | Explode takes to overlapping items (in place) |
| `crop_to_active_take(track, item)` | Keep only the active take |
| `delete_take(track, item, take)` | Delete a specific take |
| `select_comp_lane(track, lane)` | Play one fixed lane exclusively (lane comping) |

### Routing (12 tools)

| Tool | Description |
|------|-------------|
| `create_send(src, dest)` | Create send between tracks |
| `delete_send(index, send_index)` | Remove a send |
| `set_send_volume(index, send_index, db)` | Set send level |
| `get_track_num_sends(index)` | Count sends from track |
| `get_track_sends(index)` | Every send, receive and hardware output with destination, level, pan, mute and mode |
| `set_send(index, send_index, volume_db?, pan?, mute?, mode?, phase_inverted?, mono?)` | Change a send's settings |
| `set_send_dest_channels(index, send_index, chan)` | Route to specific channels |
| `set_send_source_channels(index, send_index, chan)` | Set source channels |
| `split_instrument_outputs(track_index, outputs?, bus_name?, fx_index?, measure?, drop_silent?, start_time?, end_time?)` | Put a multi-output instrument's outputs, such as a drum plugin's kick, snare and toms, on their own tracks in a bus folder, with each output's level |
| `setup_sidechain_send(src, dest, db)` | Create sidechain send |
| `configure_reacomp_sidechain(index, fx_index, use)` | Configure ReaComp sidechain |
| `setup_sidechain_compression(trigger, target, fx, db)` | Complete sidechain setup |

### Transport (12 tools)

| Tool | Description |
|------|-------------|
| `play()` | Start playback |
| `stop()` | Stop playback |
| `pause()` | Pause playback |
| `record()` | Start recording |
| `get_play_state()` | Get current state (playing/paused/recording) |
| `get_cursor_position()` | Get edit cursor position (seconds) |
| `set_cursor_position(seconds)` | Move edit cursor |
| `get_play_position()` | Get playback position (seconds) |
| `toggle_repeat()` | Toggle loop mode |
| `get_repeat_state()` | Check if looping |
| `get_play_rate()` | Get the project playback rate |
| `set_play_rate(rate)` | Set the project playback rate (0.25 to 4) |

### Project (17 tools)

| Tool | Description |
|------|-------------|
| `get_project_summary()` | Get comprehensive project state in one call |
| `save_project()` | Save current project |
| `create_project()` | Create new project (REAPER cannot name an unsaved project) |
| `open_project(path)` | Open project file |
| `list_open_projects()` | List the projects open in REAPER's tabs, with length, tempo, track count and unsaved changes |
| `switch_project(project, hold?)` | Bring an open project to the front by name or index, and keep edits from landing in another tab |
| `save_project_set(path, overwrite?)` | Save the list of open projects, such as an album's songs, to one file |
| `open_project_set(path)` | Open every project in a saved list, each in its own tab |
| `get_project_path()` | Get project directory |
| `get_project_name()` | Get project filename |
| `get_project_length()` | Get project length (seconds) |
| `get_tempo()` | Tempo at project start (BPM), plus every tempo marker with its bar, and the time signature where it changes |
| `set_tempo(bpm)` | Set project tempo |
| `get_time_signature()` | Get time signature |
| `set_time_signature(num, denom)` | Set time signature |
| `zoom_to_selection()` | Zoom to time selection |
| `zoom_to_project()` | Zoom to show entire project |

### Tempo & Timing (5 tools)

| Tool | Description |
|------|-------------|
| `add_tempo_marker(bpm?, bar?, position?, numerator?, denominator?, ramp?, keep_audio_in_place?, ramp_to_bpm?, ramp_to_bar?)` | Add a tempo or time signature change at a bar or a time, or a gradual change that reaches a tempo at a later bar; lists every item that moved or changed length or speed |
| `set_tempo_marker(marker_index, bpm?, bar?, position?, numerator?, denominator?, ramp?, keep_audio_in_place?)` | Change a tempo marker's tempo, time signature, ramp or place |
| `delete_tempo_marker(marker_index, keep_audio_in_place?)` | Delete a tempo marker |
| `convert_position(seconds?, bar?, beat?)` | Convert between seconds and bars through every tempo change |
| `set_metronome(enabled?)` | Turn the metronome on or off, or report whether it is on |

### Delivery (6 tools)

| Tool | Description |
|------|-------------|
| `render_project(path, start, end, tail, skip_postprocessing, delay_seconds, sound_threshold_db)` | Render to an audio file, WAV or MP3 by its name; lists the project's normalization, fades and other processing, or skips them; waits for plugins to load first; reports the file's peak level, whether it is silent, and when its sound starts |
| `render_region(index, path, ...)` | Render the master mix over a region to an audio file, with `render_project`'s other options |
| `render_stems(output_folder, track_indices?, through_master?, start_time?, end_time?, region_index?, name_pattern?, overwrite?, skip_postprocessing?)` | Render one WAV file per track, with or without the master's processing; each file checked for silence |
| `render_regions(output_folder, region_indices?, name_pattern?, tail_seconds?, overwrite?, skip_postprocessing?)` | Render the master mix of each region to its own WAV file, named after the region; each file checked for silence |
| `get_render_metadata()` | Show the title, artist and other details set to be written into rendered files |
| `set_render_metadata(title?, artist?, album?, year?, genre?, track_number?, isrc?, comment?)` | Set the details REAPER writes into the WAV, MP3 and FLAC files it renders |

### MIDI Operations (9 tools)

| Tool | Description |
|------|-------------|
| `create_midi_item(track, pos, length)` | Create empty MIDI item |
| `get_midi_item(track, item)` | Get MIDI item info |
| `add_midi_note(track, item, pitch, vel, start_beat, length_beats, chan)` | Add single note (beats) |
| `add_midi_notes_batch(track, item, notes)` | Add multiple notes |
| `get_midi_notes(track, item)` | Get all notes |
| `delete_midi_note(track, item, note)` | Delete a note |
| `clear_midi_item(track, item)` | Delete all notes |
| `set_midi_note_velocity(track, item, note, vel)` | Change note velocity |
| `summarize_midi_by_bar(track, item?, start_bar?, end_bar?, drum_names?)` | A MIDI part bar by bar: notes played, range, velocity, and the bars where the pattern changes |

### MIDI Utilities (14 tools)

Editing tools for notes that already exist. Every one takes the same optional filter (a pitch
range, an onset window in beats from the item start, and a channel), so you can target a phrase
without selecting anything by hand. Timing is in beats, pitch in semitones. Each is one undo step.

| Tool | Description |
|------|-------------|
| `transpose_midi_notes(track, item, semitones, ...)` | Shift pitch; notes pushed outside 0-127 are left alone, never wrapped |
| `snap_midi_notes_to_scale(track, item, root, mode, ...)` | Snap off-key notes onto a scale (named or a custom interval list) |
| `quantize_midi_notes(track, item, grid, strength, swing, ...)` | Snap onsets to the project grid, with strength and swing |
| `nudge_midi_notes(track, item, amount_beats, ...)` | Shift notes in time; lengths preserved |
| `stretch_midi_notes(track, item, factor, pivot_beat, ...)` | Scale timing about a pivot (half-time / double-time) |
| `legato_midi_notes(track, item, mode, voice, ...)` | Close the gaps in a line, or set every note to one length |
| `humanize_midi_notes(track, item, timing, velocity, seed, ...)` | Seeded, reproducible timing + velocity jitter |
| `strum_midi_notes(track, item, spread_beats, direction, ...)` | Roll a chord out into a strum |
| `ramp_midi_note_velocities(track, item, start_vel, end_vel, ...)` | Linear velocity ramp across a phrase (crescendo) |
| `scale_midi_note_velocities(track, item, mode, ratio, ...)` | Multiply / set / compress velocities |
| `set_midi_note(track, item, note, ...)` | Edit one note's pitch, velocity, timing, channel |
| `get_selected_midi_notes(track, item)` | Read the notes selected in REAPER's editor |
| `select_midi_notes(track, item, ...)` | Select the notes matching a pitch/beat/channel filter |
| `remove_overlapping_midi_notes(track, item, mode, ...)` | Trim or delete overlapping same-pitch notes |

`remove_overlapping_midi_notes` is the only one here that can remove notes; the rest only move
what is already there. It is flagged `destructive` so a client can prompt first.

### MIDI Controllers (10 tools)

These tools add, list, change and delete the CC, pitch bend, program change and aftertouch events in
a MIDI item. Beats count from the item start. A ramp is two events joined by a REAPER curve, so you
can drag either end in the MIDI editor.

By default, a new event replaces an existing one of the same type, channel and beat; for a CC, the
controller number must match too. A ramp replaces all matching events between its start and end, and a
program change also replaces the bank select at its beat. Pass `replace=False` to keep the existing
events.

| Tool | Description |
|------|-------------|
| `add_midi_cc(track, item, cc, value, beat, channel, shape, replace)` | Add one CC event, such as a sustain pedal press |
| `add_midi_cc_ramp(track, item, cc, start_value, end_value, start_beat, end_beat, ...)` | Add a smooth ramp between two CC values |
| `add_pitch_bend(track, item, semitones, beat, bend_range, ...)` | Add one pitch bend, which holds until the next one |
| `add_pitch_bend_ramp(track, item, start_semitones, end_semitones, start_beat, end_beat, bend_range, ...)` | Add a smooth bend between two pitches |
| `add_program_change(track, item, program, beat, bank_msb, bank_lsb, ...)` | Add a program change, with an optional bank select (CC 0 and CC 32) |
| `add_aftertouch(track, item, pressure, beat, pitch, ...)` | Add channel pressure, or poly aftertouch for one note |
| `add_midi_events_batch(track, item, events, bend_range, replace)` | Add many events of any of these types in one call |
| `get_midi_events(track, item, type, cc, channel, start_beat, end_beat, ...)` | List the events, filtered by type, CC number, channel or beat range |
| `set_midi_event(track, item, event_index, value, beat, channel, shape, ...)` | Change one event's value, beat, channel or curve |
| `delete_midi_events(track, item, type, cc, channel, start_beat, end_beat)` | Delete events by type, CC number, channel or beat range; `type="all"` covers every type. Notes are not affected |

`bend_range` is the instrument's pitch bend range in semitones (default 2). Set it to match the
instrument, or bends land on the wrong pitch.

### Audio Items (23 tools)

| Tool | Description |
|------|-------------|
| `insert_audio_file(track, path, pos)` | Import audio file |
| `get_track_items(track)` | List all items on track |
| `get_item_info(track, item)` | Get item details |
| `set_item_position(track, item, pos)` | Move item |
| `set_item_length(track, item, length)` | Change item length |
| `delete_item(track, item)` | Delete item |
| `duplicate_item(track, item)` | Duplicate item |
| `split_item(track, item, pos or positions)` | Split item at one position or at several |
| `set_item_mute(track, item, mute)` | Mute/unmute item |
| `set_item_volume(track, item, db)` | Set item volume |
| `set_item_fade_in(track, item, length?, shape?, curve?)` | Set fade-in length and shape |
| `set_item_fade_out(track, item, length?, shape?, curve?)` | Set fade-out length and shape |
| `glue_items(track, items)` | Glue items into one new item |
| `reverse_items(track, items, reversed)` | Play items backwards, or forwards again |
| `normalize_items(track, items, target, level_db, together, dry_run)` | Bring items to a peak, RMS or loudness (LUFS) level, with a preview |
| `set_item_rate(track, item, rate?, pitch_semitones?, preserve_pitch?)` | Change speed and pitch |
| `render_item_fx(track, items, include_track_fx)` | Print FX into a new take, keeping the original |
| `remove_silence(track, item?, threshold_db, min_length_s, padding_s, fade_s, ripple)` | Cut quiet stretches, optionally closing the gaps |
| `select_all_items()` | Select all items |
| `unselect_all_items()` | Deselect all items |
| `get_selected_items()` | Get selected items |
| `copy_selected_items()` | Copy to clipboard |
| `paste_items()` | Paste from clipboard |

### Markers & Regions (11 tools)

| Tool | Description |
|------|-------------|
| `add_marker(position?, name, color, bar?)` | Add marker at a position or at the start of a bar |
| `add_region(start?, end?, name, color, start_bar?, end_bar?)` | Add region by seconds or by bars |
| `get_markers()` | Get all markers |
| `get_regions()` | Get all regions |
| `delete_marker(index)` | Delete marker |
| `delete_region(index)` | Delete region |
| `rename_marker(index, name)` | Rename a marker, keeping its position and color |
| `rename_region(index, name)` | Rename a region, keeping its bounds and color |
| `go_to_marker(index)` | Jump to marker |
| `go_to_region(index)` | Jump to region start |
| `add_regions(regions)` | Add many regions in one step, by seconds or by bars |

### Automation (8 tools)

| Tool | Description |
|------|-------------|
| `get_track_envelope(track, name)` | Get envelope by name |
| `get_envelope_point_count(track, name)` | Count envelope points |
| `add_envelope_point(track, name, time, value, shape, value_db)` | Add automation point, creating the envelope if the track has none (`value_db`: a volume level in dB) |
| `get_envelope_points(track, name)` | Get all points |
| `delete_envelope_point(track, name, index)` | Delete point |
| `clear_envelope(track, name)` | Clear all points |
| `set_track_automation_mode(track, mode)` | Set automation mode |
| `arm_track_envelope(track, name, arm)` | Arm envelope for recording |

### FX Parameter Automation (5 tools)

| Tool | Description |
|------|-------------|
| `get_fx_envelope(track, fx, param)` | Get/create envelope for any FX parameter |
| `add_fx_envelope_point(track, fx, param, time, value, shape)` | Add automation point to FX parameter |
| `get_fx_envelope_points(track, fx, param)` | Get all points from FX envelope |
| `delete_fx_envelope_point(track, fx, param, point)` | Delete point from FX envelope |
| `clear_fx_envelope(track, fx, param)` | Clear all points from FX envelope |

### Selection & Editing (12 tools)

| Tool | Description |
|------|-------------|
| `undo()` | Undo last action |
| `redo()` | Redo last undone action |
| `get_undo_state()` | Get undo/redo state |
| `select_track(index, exclusive)` | Select a track |
| `select_all_tracks()` | Select all tracks |
| `unselect_all_tracks()` | Deselect all tracks |
| `get_selected_tracks()` | Get selected track indices |
| `set_time_selection(start, end)` | Set time selection |
| `get_time_selection()` | Get time selection |
| `clear_time_selection()` | Clear time selection |
| `delete_selected_items()` | Delete selected items |
| `set_ripple_editing(mode?)` | Set ripple editing to off, one track or all tracks, or report the mode |

### Measurement (6 tools)

| Tool | Description |
|------|-------------|
| `measure_loudness(track, item, start, end)` | Integrated, short-term max and momentary max LUFS, loudness range, sample peak, true peak |
| `measure_spectrum(track, item, start, end)` | Octave-band levels, spectral centroid, tilt, stereo correlation, side-to-mid, balance |
| `find_silence(track, item, threshold_db, min_length_s)` | Quiet stretches of an item, or of every audio item on a track, in project seconds with edges measured to the sample |
| `measure_tracks(track_indices?, start_time?, end_time?, spectrum?)` | `measure_loudness` for many tracks in one pass (-1 for the master), and `measure_spectrum` with `spectrum` |
| `measure_projects(projects?, bands?)` | Measure the master mix of every open project the same way, to compare the songs of an album |
| `match_projects(target_lufs?, basis?, max_true_peak_db?, projects?, apply?)` | Work out, and with `apply` make, the master fader change that brings the open projects to like levels |

`measure_loudness` and `measure_spectrum` measure the master mix unless you give them a track or an item. The loudness figures come
from REAPER's own loudness measurement. True peak, the spectrum and the stereo figures come from the
TwelveTake MCP Analyzer, which `--install-bridge` installs and the ReaPack package includes.

The release tests check these measurements against the EBU's test signals: Tech 3341 cases 1 to 5 for integrated
loudness and 15 to 19 for true peak, and Tech 3342 cases 1 to 4 for loudness range, within the
published tolerances.

### Mixing Helpers (7 tools)

| Tool | Description |
|------|-------------|
| `add_mastering_chain()` | Add ReaEQ, ReaComp, ReaEQ and ReaLimit to master |
| `add_parallel_compression(track, db)` | Set up NY compression |
| `add_reverse_reverb(track, words, ...)` | A reverse reverb swell that builds into the first word of each line and fades under the voice, fitted to the song's tempo, with REAPER's own plugins |
| `create_bus(name, tracks, keep_direct?)` | Route tracks through a new submix bus; `keep_direct` makes it a parallel bus |
| `add_eq(track)` | Add ReaEQ |
| `add_compressor(track)` | Add ReaComp |
| `add_limiter(track)` | Add ReaLimit |

### Advanced (4 tools)

| Tool | Description |
|------|-------------|
| `run_action(action_id)` | Run REAPER action by ID |
| `run_action_by_name(name)` | Run action by name |
| `get_track_fx_chunk(track, fx)` | Get raw FX state data |
| `cut_selected_items()` | Cut items to clipboard |

## Track Indexing

- **Regular tracks:** 0-based index (first track = 0)
- **Master track:** Use index `-1`

```
"Set the master track volume to -3dB"  -> track_index = -1
"Mute track 1"                          -> track_index = 1 (second track)
```

## Stock Plugin Names

Use these names with `track_fx_add_by_name()`:

| Plugin | Name |
|--------|------|
| EQ | `ReaEQ` |
| Compressor | `ReaComp` |
| Limiter | `ReaLimit` |
| Gate | `ReaGate` |
| Delay | `ReaDelay` |
| Reverb | `ReaVerbate` or `ReaVerb` |

Third-party plugins use their full name as shown in REAPER's FX browser.

## Development

### How It Works

The server and the bridge exchange JSON files in a folder that the bridge checks from inside REAPER.
There is no network configuration and no port to open. The server reads and writes only that
folder, and everything else happens inside REAPER, with REAPER's own permissions.

```
MCP Server                    REAPER Bridge
    |                              |
    |-- writes request_N.json ---->|
    |                              |-- processes request
    |<-- reads response_N.json ----|
```

The folder is REAPER's own `Scripts/mcp_bridge_data`:

| Platform | Path |
|----------|------|
| Windows | `%APPDATA%\REAPER\Scripts\mcp_bridge_data` |
| macOS | `~/Library/Application Support/REAPER/Scripts/mcp_bridge_data` |
| Linux | `~/.config/REAPER/Scripts/mcp_bridge_data` (or `~/.reaper/...` for older installs) |

The server prints the folder it uses when it starts, and includes it in any timeout error.

### Running from Source

To work on the server itself, run it from a clone. Install the dependencies (Python 3.10 or later):

```bash
pip install -r requirements.txt
```

Point your MCP client at the local script:

```json
{
  "mcpServers": {
    "reaper": {
      "command": "python",
      "args": ["path/to/reaper_mcp_server.py"]
    }
  }
}
```

Then check the connection with `python test_connection.py`.

The repo also has a Nix flake with a development shell that provides Python 3.12 and a virtual
environment: run `nix develop`, or `direnv allow` to enter it on `cd`. The `x86_64-linux` shell is
tested. The macOS shells are provided but untested.

### Contributing

See [CONTRIBUTING.md](https://github.com/TwelveTake-Studios/reaper-mcp/blob/main/CONTRIBUTING.md)
before you write a patch. This repository is published from a private development repository, so
pull requests are ported by hand rather than merged, and contributors are credited on the published
commit. A well-diagnosed issue helps as much as a patch.

People outside TwelveTake Studios whose work is in REAPER MCP are listed in
[CONTRIBUTORS.md](https://github.com/TwelveTake-Studios/reaper-mcp/blob/main/CONTRIBUTORS.md).

### MCP Registry

REAPER MCP is listed in the [MCP Registry](https://registry.modelcontextprotocol.io/) as
mcp-name: com.twelvetake/reaper-mcp

## License

REAPER MCP is free and open source under the
[MIT License](https://github.com/TwelveTake-Studios/reaper-mcp/blob/main/LICENSE). You can support
its development through [Buy Me a Coffee](https://buymeacoffee.com/twelvetake) or
[Ko-fi](https://ko-fi.com/twelvetake).

REAPER is a trademark of Cockos Incorporated. REAPER MCP is a product of TwelveTake Studios LLC and
is not affiliated with or endorsed by Cockos Incorporated.

---

**TwelveTake Studios LLC**
[twelvetake.com](https://twelvetake.com) | contact@twelvetake.com

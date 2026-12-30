-- REAPER MCP Bridge
-- This single bridge supports ALL profiles and includes:
-- - All ReaScript API functions (600+)
-- - All DSL (Domain Specific Language) functions for natural language control
-- Profile selection is handled by the Python MCP server, not this bridge

local BRIDGE_VERSION = "1.18.0"
local BRIDGE_SOURCE = debug and debug.getinfo and debug.getinfo(1, "S").source or ""
local BRIDGE_PATH = BRIDGE_SOURCE:sub(1, 1) == "@" and BRIDGE_SOURCE:sub(2) or ""
local INSTANCE_SECTION = "TwelveTake_REAPER_MCP"

local last_beat = tonumber(reaper.GetExtState(INSTANCE_SECTION, "heartbeat"))
if last_beat and reaper.time_precise() - last_beat < 2 then
    reaper.ShowConsoleMsg("REAPER MCP Bridge " .. BRIDGE_VERSION .. " not started: another copy is already running.\n")
    return
end

local bridge_dir = reaper.GetResourcePath() .. '/Scripts/mcp_bridge_data/'

-- Create bridge directory if it doesn't exist
local function ensure_dir()
    reaper.RecursiveCreateDirectory(bridge_dir, 0)
end

local DEBUG = (os.getenv and os.getenv("REAPER_MCP_DEBUG") == "1") or false
local function log(msg)
    if DEBUG then reaper.ShowConsoleMsg(msg) end
end

-- Array marker: a table tagged via as_array() always serializes as a JSON array,
-- even when empty, so an empty list encodes as [] instead of {}. Declared BEFORE
-- encode_json so the encoder sees ARRAY_MARKER as an upvalue -- a marker defined
-- after the encoder would resolve to a nil global and silently disable the tag.
local ARRAY_MARKER = {}
local function as_array(t)
    return setmetatable(t or {}, ARRAY_MARKER)
end

-- Simple JSON encoding (minimal implementation)
local CONTROL_ESCAPES = { ['\n'] = '\\n', ['\r'] = '\\r', ['\t'] = '\\t',
                          ['\b'] = '\\b', ['\f'] = '\\f' }

local function escape_control(c)
    return CONTROL_ESCAPES[c] or string.format('\\u%04X', string.byte(c))
end

local function encode_json(v)
    if type(v) == "nil" then
        return "null"
    elseif type(v) == "boolean" then
        return tostring(v)
    elseif type(v) == "number" then
        if v ~= v or v == math.huge or v == -math.huge then
            return "null"
        end
        return tostring(v)
    elseif type(v) == "string" then
        local escaped = v:gsub('\\', '\\\\'):gsub('"', '\\"')
        return '"' .. escaped:gsub("[\0-\31]", escape_control) .. '"'
    elseif type(v) == "table" then
        local parts = {}
        local is_array = getmetatable(v) == ARRAY_MARKER or #v > 0
        if is_array then
            for i, item in ipairs(v) do
                table.insert(parts, encode_json(item))
            end
            return "[" .. table.concat(parts, ",") .. "]"
        else
            for k, item in pairs(v) do
                table.insert(parts, string.format('"%s":%s', k, encode_json(item)))
            end
            return "{" .. table.concat(parts, ",") .. "}"
        end
    elseif type(v) == "userdata" then
        -- Handle userdata (pointers) by converting to a handle ID
        return encode_json({__ptr = tostring(v)})
    else
        return "null"
    end
end

-- Better JSON decoding that handles arrays properly
local JSON_ESCAPES = { n = '\n', r = '\r', t = '\t', b = '\b', f = '\f',
                       ['"'] = '"', ['\\'] = '\\', ['/'] = '/' }

local function utf8_from_codepoint(cp)
    if cp < 0x80 then
        return string.char(cp)
    elseif cp < 0x800 then
        return string.char(0xC0 + math.floor(cp / 0x40),
                           0x80 + cp % 0x40)
    elseif cp < 0x10000 then
        return string.char(0xE0 + math.floor(cp / 0x1000),
                           0x80 + math.floor(cp / 0x40) % 0x40,
                           0x80 + cp % 0x40)
    else
        return string.char(0xF0 + math.floor(cp / 0x40000),
                           0x80 + math.floor(cp / 0x1000) % 0x40,
                           0x80 + math.floor(cp / 0x40) % 0x40,
                           0x80 + cp % 0x40)
    end
end

local function unescape_string(s)
    if not s:find('\\', 1, true) then return s end
    if not s:find('\\u', 1, true) then
        return (s:gsub('\\(.)', function(c) return JSON_ESCAPES[c] or c end))
    end
    local out, i, n = {}, 1, #s
    while i <= n do
        local c = s:sub(i, i)
        if c ~= '\\' then
            out[#out + 1] = c
            i = i + 1
        else
            local hex = s:sub(i + 1, i + 1) == 'u'
                        and s:sub(i + 2, i + 5):match('^%x%x%x%x$')
            if hex then
                local cp = tonumber(hex, 16)
                i = i + 6
                if cp >= 0xD800 and cp <= 0xDBFF then
                    local tail = s:sub(i, i + 1) == '\\u'
                                 and s:sub(i + 2, i + 5):match('^%x%x%x%x$')
                    local low = tail and tonumber(tail, 16)
                    if low and low >= 0xDC00 and low <= 0xDFFF then
                        cp = 0x10000 + (cp - 0xD800) * 0x400 + (low - 0xDC00)
                        i = i + 6
                    else
                        cp = 0xFFFD
                    end
                elseif cp >= 0xDC00 and cp <= 0xDFFF then
                    cp = 0xFFFD
                end
                out[#out + 1] = utf8_from_codepoint(cp)
            else
                local esc = s:sub(i + 1, i + 1)
                out[#out + 1] = JSON_ESCAPES[esc] or esc
                i = i + 2
            end
        end
    end
    return table.concat(out)
end

local function decode_json(str)
    if not str or str == "" then return nil end
    
    -- Remove whitespace
    str = str:gsub("^%s*(.-)%s*$", "%1")
    
    -- Very basic JSON decoder
    if str == "null" then return nil
    elseif str == "true" then return true
    elseif str == "false" then return false
    -- Numbers, including scientific notation. The exponent form is not academic:
    -- db_to_linear(-100) is 1e-05, so any tool sending a small gain hits this branch.
    -- Without the second pattern such a value decoded to nil, which punched a hole in
    -- the surrounding args array and silently shortened the call (see decode_array).
    elseif str:match("^%-?%d+%.?%d*$") or str:match("^%-?%d+%.?%d*[eE][-+]?%d+$") then
        return tonumber(str)
    elseif str:match('^"(.*)"$') then
        return unescape_string(str:match('^"(.*)"$'))
    elseif str:match("^%[.*%]$") then
        -- Array. The scanner is string-aware: a comma or a bracket inside a quoted
        -- string must not split the element. A track named 'Gtr, DI' used to break
        -- one argument into two and shift every argument after it.
        local arr = {}
        local content = str:sub(2, -2)
        if content ~= "" then
            local i = 1
            local pos = 1
            local depth = 0
            local start = 1
            local in_string = false
            local escape = false
            local malformed = false

            -- Decode one element. A nil result for anything but a literal `null`
            -- means the element did not parse. Storing it would leave a hole, and
            -- Lua's `#` stops at the first hole, silently shortening the argument
            -- list. A short arg list is exactly how a bad value turns into a wrong
            -- REAPER call, so the whole parse fails instead and the caller gets a
            -- real error rather than a quiet mis-edit.
            local function take(raw)
                local text = raw:match("^%s*(.-)%s*$")
                local value = decode_json(text)
                if value == nil and text ~= "null" then
                    malformed = true
                    return
                end
                arr[i] = value
                i = i + 1
            end

            while pos <= #content do
                local char = content:sub(pos, pos)
                if escape then
                    escape = false
                elseif char == '\\' then
                    escape = true
                elseif char == '"' then
                    in_string = not in_string
                elseif not in_string then
                    if char == '[' or char == '{' then
                        depth = depth + 1
                    elseif char == ']' or char == '}' then
                        depth = depth - 1
                    elseif char == ',' and depth == 0 then
                        take(content:sub(start, pos - 1))
                        start = pos + 1
                    end
                end
                pos = pos + 1
            end

            if start <= #content then
                take(content:sub(start))
            end

            if malformed then return nil end
        end
        return arr
    elseif str:match("^{.*}$") then
        -- Object - improved parsing
        local obj = {}
        local content = str:sub(2, -2)
        
        -- Better object parsing that handles nested values
        local pos = 1
        while pos <= #content do
            -- Find key
            local key_start = content:find('"', pos)
            if not key_start then break end
            local key_end = content:find('"', key_start + 1)
            if not key_end then break end
            local key = content:sub(key_start + 1, key_end - 1)
            
            -- Find colon
            local colon = content:find(':', key_end + 1)
            if not colon then break end
            
            -- Find value (handle nested structures)
            local value_start = colon + 1
            while value_start <= #content and content:sub(value_start, value_start):match("%s") do
                value_start = value_start + 1
            end
            
            local value_end = value_start
            local depth = 0
            local in_string = false
            local escape = false
            
            while value_end <= #content do
                local char = content:sub(value_end, value_end)
                
                if escape then
                    escape = false
                elseif char == '\\' then
                    escape = true
                elseif char == '"' and not escape then
                    in_string = not in_string
                elseif not in_string then
                    if char == '[' or char == '{' then
                        depth = depth + 1
                    elseif char == ']' or char == '}' then
                        depth = depth - 1
                    elseif (char == ',' or char == '}') and depth == 0 then
                        break
                    end
                end
                
                value_end = value_end + 1
            end
            
            local value = content:sub(value_start, value_end - 1)
            obj[key] = decode_json(value:match("^%s*(.-)%s*$"))
            
            pos = value_end + 1
        end
        
        return obj
    end
    return nil
end

-- Read file contents
local function read_file(filepath)
    local file = io.open(filepath, "r")
    if not file then return nil end
    local content = file:read("*all")
    file:close()
    return content
end

-- Write file contents
local function write_file(filepath, content)
    local file = io.open(filepath, "w")
    if not file then return false end
    file:write(content)
    file:close()
    return true
end

-- Check if file exists. The native call is ~1.26x cheaper than an io.open probe
-- (#13, measured on 7.78) and behaves the same for directories (false, verified on
-- 7.77). Hoisted with an io.open fallback because some callers sit outside any
-- pcall, so a nil-index throw here would stop the bridge permanently.
local reaper_file_exists = reaper.file_exists
local function file_exists(filepath)
    if reaper_file_exists then
        return reaper_file_exists(filepath)
    end
    local file = io.open(filepath, "r")
    if file then
        file:close()
        return true
    end
    return false
end

-- Delete file
local function delete_file(filepath)
    os.remove(filepath)
end


-- ============================================================================
-- DSL HELPER FUNCTIONS
-- ============================================================================

-- ============================================================================
-- DSL HELPER FUNCTIONS
-- ============================================================================

local function hidden_in_of(track, is_master)
    local in_arrange, in_mixer
    if is_master then
        local flags = reaper.GetMasterTrackVisibility()
        in_arrange, in_mixer = flags & 1 ~= 0, flags & 2 == 0
    else
        in_arrange = reaper.GetMediaTrackInfo_Value(track, "B_SHOWINTCP") ~= 0
        in_mixer = reaper.GetMediaTrackInfo_Value(track, "B_SHOWINMIXER") ~= 0
    end
    if in_arrange and in_mixer then return nil end
    local where = as_array({})
    if not in_arrange then where[#where + 1] = "arrange" end
    if not in_mixer then where[#where + 1] = "mixer" end
    return where
end

-- Get detailed track information including MIDI/audio content and FX
local function GetTrackInfo(track_index)
    local track = nil
    if track_index == -1 then
        track = reaper.GetMasterTrack(0)
    else
        track = reaper.GetTrack(0, track_index)
    end
    
    if not track then
        return {ok = false, error = "Track not found"}
    end
    
    -- Get track info
    local retval, name = reaper.GetTrackName(track)
    local retval, guid = reaper.GetSetMediaTrackInfo_String(track, "GUID", "", false)
    
    -- Check for MIDI and audio items
    local has_midi = false
    local has_audio = false
    local item_count = reaper.CountTrackMediaItems(track)
    
    for i = 0, item_count - 1 do
        local item = reaper.GetTrackMediaItem(track, i)
        if item then
            local take = reaper.GetActiveTake(item)
            if take then
                if reaper.TakeIsMIDI(take) then
                    has_midi = true
                else
                    has_audio = true
                end
            end
        end
    end
    
    -- Get FX names
    local fx_names = as_array({})
    local fx_count = reaper.TrackFX_GetCount(track)
    for i = 0, fx_count - 1 do
        local retval, fx_name = reaper.TrackFX_GetFXName(track, i, "")
        if retval then
            table.insert(fx_names, fx_name)
        end
    end
    
    -- Check for role in track notes
    local retval, notes = reaper.GetSetMediaTrackInfo_String(track, "P_EXT:role", "", false)
    local role = nil
    if notes and notes ~= "" then
        role = notes
    end
    
    -- volume_db and pan were documented by get_track since 1.0 and never actually
    -- returned. No tool exposed single-track volume or pan at all: the only way to read
    -- them was get_project_summary, for the whole project. Same dB conversion the
    -- summary uses. math.log(x)/math.log(10) rather than math.log(x,10) or math.log10,
    -- both of which are version-dependent across the Lua REAPER ships.
    local volume = reaper.GetMediaTrackInfo_Value(track, "D_VOL")
    local volume_db = -150
    if volume and volume > 0 then
        volume_db = 20 * math.log(volume) / math.log(10)
    end

    return {
        ok = true,
        info = {
            guid = guid,
            name = name,
            has_midi = has_midi,
            has_audio = has_audio,
            fx_names = fx_names,
            role = role,
            volume = volume,
            volume_db = volume_db,
            pan = reaper.GetMediaTrackInfo_Value(track, "D_PAN"),
            muted = reaper.GetMediaTrackInfo_Value(track, "B_MUTE") == 1,
            soloed = reaper.GetMediaTrackInfo_Value(track, "I_SOLO") > 0,
            channels = math.floor(reaper.GetMediaTrackInfo_Value(track, "I_NCHAN")),
            folder_depth = track_index == -1 and 0 or reaper.GetTrackDepth(track),
            is_folder = track_index ~= -1 and reaper.GetMediaTrackInfo_Value(track, "I_FOLDERDEPTH") == 1,
            parent_index = track_index ~= -1 and reaper.GetParentTrack(track)
                and math.floor(reaper.GetMediaTrackInfo_Value(reaper.GetParentTrack(track), "IP_TRACKNUMBER")) - 1 or nil,
            hidden_in = hidden_in_of(track, track_index == -1)
        }
    }
end

local function InsertAudioFile(track_index, file_path, position)
    if type(file_path) ~= "string" or file_path == "" then
        return {ok = false, error = "file_path is required"}
    end
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return {ok = false, error = "Track not found"}
    end
    position = position or 0

    local saved_cursor = reaper.GetCursorPosition()
    local saved_touched = reaper.GetLastTouchedTrack()
    local master = reaper.GetMasterTrack(0)
    local saved_master = reaper.IsTrackSelected(master)
    local total = reaper.CountTracks(0)
    local saved_selection = {}
    for i = 0, total - 1 do
        saved_selection[i] = reaper.IsTrackSelected(reaper.GetTrack(0, i))
    end

    reaper.PreventUIRefresh(1)
    reaper.SetTrackSelected(master, false)
    for i = 0, total - 1 do
        reaper.SetTrackSelected(reaper.GetTrack(0, i), false)
    end
    reaper.SetTrackSelected(track, true)
    reaper.Main_OnCommand(40914, 0)
    reaper.SetEditCurPos(position, false, false)

    local before = reaper.CountTrackMediaItems(track)
    local project_before = reaper.CountMediaItems(0)
    reaper.InsertMedia(file_path, 0)
    local after = reaper.CountTrackMediaItems(track)
    local project_after = reaper.CountMediaItems(0)

    reaper.SetTrackSelected(track, false)
    if saved_touched then
        reaper.SetTrackSelected(saved_touched, true)
        reaper.Main_OnCommand(40914, 0)
        reaper.SetTrackSelected(saved_touched, false)
    end
    for i = 0, total - 1 do
        reaper.SetTrackSelected(reaper.GetTrack(0, i), saved_selection[i] and true or false)
    end
    reaper.SetTrackSelected(master, saved_master and true or false)
    reaper.SetEditCurPos(saved_cursor, false, false)
    reaper.PreventUIRefresh(-1)
    reaper.UpdateArrange()

    if after <= before and project_after > project_before then
        return {
            ok = false,
            error = "REAPER placed the item on a different track than requested",
            file_path = file_path
        }
    end
    if after <= before then
        return {
            ok = false,
            error = "No item was created (file missing, or a format REAPER cannot import?)",
            file_path = file_path
        }
    end

    -- Identify the item we just made: the one starting nearest the requested position.
    local item_index = nil
    local best = nil
    for i = 0, after - 1 do
        local item = reaper.GetTrackMediaItem(track, i)
        if item then
            local pos = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
            local distance = math.abs(pos - position)
            if best == nil or distance < best then
                best = distance
                item_index = i
            end
        end
    end

    return {
        ok = true,
        track_index = track_index,
        item_index = item_index,
        position = position,
        items_added = after - before
    }
end

-- Click track
local INSERT_CLICK_SOURCE = 40013

local function CreateClickTrack(start_pos, end_pos, name)
    start_pos = math.max(tonumber(start_pos) or 0, 0)
    end_pos = tonumber(end_pos) or -1
    if end_pos < 0 then end_pos = reaper.GetProjectLength(0) end
    if end_pos <= start_pos then
        if end_pos == 0 then
            return {ok = false, error = "The project is empty, so there is no song to cover; pass end"}
        end
        return {ok = false, error = "end must be after start"}
    end
    if type(name) ~= "string" or name == "" then name = "Click" end

    local index = reaper.CountTracks(0)
    local saved_cursor = reaper.GetCursorPosition()
    local saved_touched = reaper.GetLastTouchedTrack()
    local master = reaper.GetMasterTrack(0)
    local saved_master = reaper.IsTrackSelected(master)
    local saved_tracks = {}
    for i = 0, index - 1 do
        saved_tracks[i] = reaper.IsTrackSelected(reaper.GetTrack(0, i))
    end
    local saved_items = {}
    for i = 0, reaper.CountMediaItems(0) - 1 do
        local item = reaper.GetMediaItem(0, i)
        saved_items[#saved_items + 1] = {item = item, selected = reaper.IsMediaItemSelected(item)}
    end

    reaper.PreventUIRefresh(1)
    reaper.InsertTrackAtIndex(index, true)
    local track = reaper.GetTrack(0, index)
    reaper.GetSetMediaTrackInfo_String(track, "P_NAME", name, true)
    reaper.SetTrackSelected(master, false)
    for i = 0, index - 1 do
        reaper.SetTrackSelected(reaper.GetTrack(0, i), false)
    end
    reaper.SetTrackSelected(track, true)
    reaper.Main_OnCommand(40914, 0)
    reaper.SetEditCurPos(start_pos, false, false)
    reaper.Main_OnCommand(INSERT_CLICK_SOURCE, 0)

    local item = reaper.CountTrackMediaItems(track) == 1 and reaper.GetTrackMediaItem(track, 0)
    local take = item and reaper.GetActiveTake(item)
    local source = take and reaper.GetMediaItemTake_Source(take)
    local is_click = source and reaper.GetMediaSourceType(source, "") == "CLICK" or false
    if is_click then
        reaper.SetMediaItemInfo_Value(item, "D_POSITION", start_pos)
        reaper.SetMediaItemInfo_Value(item, "D_LENGTH", end_pos - start_pos)
        reaper.SetMediaItemSelected(item, false)
    end

    for _, saved in ipairs(saved_items) do
        reaper.SetMediaItemSelected(saved.item, saved.selected)
    end
    reaper.SetTrackSelected(track, false)
    if saved_touched then
        reaper.SetTrackSelected(saved_touched, true)
        reaper.Main_OnCommand(40914, 0)
        reaper.SetTrackSelected(saved_touched, false)
    end
    for i = 0, index - 1 do
        reaper.SetTrackSelected(reaper.GetTrack(0, i), saved_tracks[i] and true or false)
    end
    reaper.SetTrackSelected(master, saved_master and true or false)
    reaper.SetEditCurPos(saved_cursor, false, false)
    if not is_click then reaper.DeleteTrack(track) end
    reaper.PreventUIRefresh(-1)
    reaper.UpdateArrange()

    if not is_click then
        return {ok = false, error = "REAPER did not create a click source"}
    end
    return {ok = true, track_index = index, item_index = 0, name = name,
            start = start_pos, ["end"] = end_pos}
end

-- FX oversampling

local fx_oversampling, SetFXOversampling
do
    local FX_OVERSAMPLING = "instance_oversample_shift"

    function fx_oversampling(track, fx_index)
        local found, level = reaper.TrackFX_GetNamedConfigParm(track, fx_index, FX_OVERSAMPLING)
        level = found and math.floor(tonumber(level) or 0) or 0
        return level > 0 and level or nil
    end

    function SetFXOversampling(track_index, fx_index, level)
        local track = track_index == -1 and reaper.GetMasterTrack(0) or reaper.GetTrack(0, track_index)
        if not track then
            return {ok = false, error = "Track not found"}
        end
        if not reaper.TrackFX_SetNamedConfigParm(track, fx_index, FX_OVERSAMPLING, tostring(math.floor(level))) then
            if reaper.TrackFX_GetFXName(track, fx_index, "") then
                return {ok = false, error = "REAPER did not accept the oversampling level. This version may be too old for FX oversampling."}
            end
            return {ok = false, error = "No FX with index " .. tostring(fx_index) .. " on track " .. tostring(track_index)}
        end
        return {ok = true, oversampling = fx_oversampling(track, fx_index) or 0}
    end
end

-- Get the FX chain on a track: index, name, bypass and offline state per FX.
--
-- GetTrackInfo carries only fx_names, a flat array of strings with no index and no
-- enabled state, which cannot satisfy track_fx_get_list's documented contract.
-- Diagnosed by @SNChicago in PR #9.
--
-- The row is emitted even when TrackFX_GetFXName returns false. GetTrackInfo SKIPS
-- such an FX, which silently shifts every later name down a slot with nothing in the
-- payload to detect it; here `index` always matches the real chain position.
--
-- Covers the normal FX chain only, not input/record FX or master monitoring FX.
local function GetTrackFXList(track_index)
    local track = nil
    if track_index == -1 then
        track = reaper.GetMasterTrack(0)
    else
        track = reaper.GetTrack(0, track_index)
    end

    if not track then
        return {ok = false, error = "Track not found"}
    end

    local fx = as_array({})
    local fx_count = reaper.TrackFX_GetCount(track)
    for i = 0, fx_count - 1 do
        local retval, fx_name = reaper.TrackFX_GetFXName(track, i, "")
        table.insert(fx, {
            index = i,
            name = retval and fx_name or "",
            enabled = reaper.TrackFX_GetEnabled(track, i),
            offline = reaper.TrackFX_GetOffline(track, i),
            oversampling = fx_oversampling(track, i)
        })
    end

    return {ok = true, fx = fx, fx_count = fx_count, ret = fx_count,
            chain_bypassed = reaper.GetMediaTrackInfo_Value(track, "I_FXEN") == 0 or nil}
end

-- Get all tracks with detailed info
local function GetAllTracksInfo()
    local tracks = as_array({})
    local count = reaper.CountTracks(0)
    
    for i = 0, count - 1 do
        local result = GetTrackInfo(i)
        if result.ok then
            local info = result.info
            info.index = i
            table.insert(tracks, info)
        end
    end
    
    return {ok = true, tracks = tracks}
end

-- Get selected tracks
local function GetSelectedTracks()
    local selected = as_array({})
    local count = reaper.CountTracks(0)
    for i = 0, count - 1 do
        local track = reaper.GetTrack(0, i)
        if reaper.IsTrackSelected(track) then
            table.insert(selected, i)
        end
    end
    return {ok = true, tracks = selected}
end

-- Get/Set track notes (used for storing role)
local function SetTrackNotes(track_index, notes)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return {ok = false, error = "Track not found"}
    end
    
    -- Store in extended state
    reaper.GetSetMediaTrackInfo_String(track, "P_EXT:role", notes, true)
    return {ok = true}
end

-- Get current cursor position
local function GetCursorPosition()
    local pos = reaper.GetCursorPosition()
    return {ok = true, ret = pos}
end

-- Get time selection
local function GetTimeSelection()
    local start_time, end_time = reaper.GetSet_LoopTimeRange(false, false, 0, 0, false)
    return {ok = true, start = start_time, ["end"] = end_time}
end

-- Set time selection
local function SetTimeSelection(start_time, end_time)
    reaper.GetSet_LoopTimeRange(true, false, start_time, end_time, false)
    return {ok = true}
end

-- Get loop time range
local function GetLoopTimeRange()
    local start_time, end_time = reaper.GetSet_LoopTimeRange(false, true, 0, 0, false)
    return {ok = true, start = start_time, ["end"] = end_time}
end

-- Convert bars to time duration
local function BarsToTime(bars, start_pos)
    -- Get tempo at position
    local tempo = reaper.Master_GetTempo()
    local retval, num, denom = reaper.TimeMap_GetTimeSigAtTime(0, start_pos or 0)
    
    -- Calculate duration
    local beats_per_bar = num
    local total_beats = bars * beats_per_bar
    local duration = (total_beats / tempo) * 60
    
    return {ok = true, ret = duration}
end

-- Find region by name
local function FindRegion(name)
    local retval, num_markers, num_regions = reaper.CountProjectMarkers(0)
    
    for i = 0, num_markers + num_regions - 1 do
        local retval, isrgn, pos, rgnend, rgn_name, markrgnindexnumber = reaper.EnumProjectMarkers(i)
        if isrgn and rgn_name == name then
            return {ok = true, found = true, start = pos, ["end"] = rgnend}
        end
    end
    
    return {ok = true, found = false}
end

-- Find marker by name
local function FindMarker(name)
    local retval, num_markers, num_regions = reaper.CountProjectMarkers(0)
    
    for i = 0, num_markers + num_regions - 1 do
        local retval, isrgn, pos, rgnend, marker_name, markrgnindexnumber = reaper.EnumProjectMarkers(i)
        if not isrgn and marker_name == name then
            return {ok = true, found = true, position = pos}
        end
    end
    
    return {ok = true, found = false}
end

-- Offline media

local SET_ALL_MEDIA_ONLINE = 40101
local MISSING_MEDIA_LIMIT = 20
local FACTORY_PRESET = -2

local function media_file(take)
    if not take or reaper.TakeIsMIDI(take) then return nil end
    local source = reaper.GetMediaItemTake_Source(take)
    if not source then return nil end
    local parent = reaper.GetMediaSourceParent and reaper.GetMediaSourceParent(source)
    while parent do
        source = parent
        parent = reaper.GetMediaSourceParent(source)
    end
    local file = reaper.GetMediaSourceFileName(source, "")
    if not file or file == "" then return nil end
    return file, reaper.GetMediaSourceSampleRate(source) <= 0
end

local function missing_file(take)
    local file = media_file(take)
    local full_path = file and (file:find("^[/\\]") or file:find("^%a:[/\\]"))
    if full_path and not reaper.file_exists(file) then return file end
end

local function bring_media_online()
    for i = 0, reaper.CountMediaItems(0) - 1 do
        local item = reaper.GetMediaItem(0, i)
        for k = 0, reaper.CountTakes(item) - 1 do
            local _, offline = media_file(reaper.GetTake(item, k))
            if offline then
                reaper.Main_OnCommand(SET_ALL_MEDIA_ONLINE, 0)
                return
            end
        end
    end
end

local function missing_media()
    local files, seen = {}, {}
    for i = 0, reaper.CountMediaItems(0) - 1 do
        local take = reaper.GetActiveTake(reaper.GetMediaItem(0, i))
        local file = media_file(take)
        if file and not seen[file] then
            seen[file] = true
            if missing_file(take) then files[#files + 1] = file end
            if #files == MISSING_MEDIA_LIMIT then break end
        end
    end
    return #files > 0 and files or nil
end

-- Actions

local GetActionInfo, run_action
do
    local MEDIA_STATE_ACTIONS = {
        [40100] = true, [SET_ALL_MEDIA_ONLINE] = true, [40439] = true, [40440] = true, [42356] = true, [42357] = true,
    }
    local RENDER_ACTION_RANGES = {
        {40108, 40108}, {40209, 40209}, {40254, 40254}, {40257, 40257}, {40361, 40362}, {40405, 40405}, {40436, 40436},
        {40537, 40537}, {40601, 40601}, {40606, 40606}, {40788, 40789}, {40877, 40877}, {40892, 40893}, {40901, 40901},
        {40936, 40937}, {41207, 41207}, {41223, 41223}, {41588, 41588}, {41716, 41721}, {41824, 41824}, {41993, 41993},
        {41996, 41996}, {41999, 41999}, {42008, 42009}, {42230, 42230}, {42332, 42332}, {42413, 42418}, {42432, 42434},
        {42437, 42441}, {42447, 42448}, {42461, 42464}, {42468, 42468}, {42589, 42594}, {42685, 42688}, {43344, 43344},
        {43349, 43349}, {43810, 43811},
    }
    local RENDER_ACTION_WORDS = {"render", "glue", "freeze", "bounce", "normalize", "loudness", "apply track", "apply take"}

    local function action_name(command)
        return reaper.kbd_getTextFromCmd and reaper.kbd_getTextFromCmd(command, 0) or ""
    end

    local function action_renders(command)
        for _, range in ipairs(RENDER_ACTION_RANGES) do
            if command >= range[1] and command <= range[2] then return true end
        end
        local name = action_name(command):lower()
        if name:find("...", 1, true) then return false end
        for _, word in ipairs(RENDER_ACTION_WORDS) do
            if name:find(word, 1, true) then return true end
        end
        return false
    end

    function GetActionInfo(command)
        local name = action_name(command)
        local lower = name:lower()
        return {ok = true, name = name, renders = action_renders(command),
            closes_project = lower:find("close", 1, true) ~= nil and lower:find("project", 1, true) ~= nil}
    end

    function run_action(command)
        local missing_files
        if not MEDIA_STATE_ACTIONS[command] and not action_name(command):lower():find("offline", 1, true) then
            bring_media_online()
            if action_renders(command) then missing_files = missing_media() end
        end
        reaper.Main_OnCommand(command, 0)
        return {ok = true, missing_files = missing_files}
    end
end

-- Audio take source

local LOOP_TOLERANCE_S = 1e-6

local function add_take_source(entry, take)
    if not take or reaper.TakeIsMIDI(take) then
        return entry
    end
    local source = reaper.GetMediaItemTake_Source(take)
    if not source then
        return entry
    end
    local base, direction = 0, 1
    local offset_known = true
    local root = source
    local parent = reaper.GetMediaSourceParent and reaper.GetMediaSourceParent(root)
    while parent do
        if reaper.PCM_Source_GetSectionInfo then
            local ok, section_offset, section_length, rev = reaper.PCM_Source_GetSectionInfo(root)
            if ok then
                section_offset = section_offset or 0
                if rev then
                    if not section_length or section_length <= 0 then
                        section_length = reaper.GetMediaSourceLength(parent) - section_offset
                    end
                    if section_length <= 0 then offset_known = false end
                    base = section_offset + section_length - base
                    direction = -direction
                else
                    base = section_offset + base
                end
            end
        end
        root = parent
        parent = reaper.GetMediaSourceParent(root)
    end
    local file = reaper.GetMediaSourceFileName(root, "")
    if not file or file == "" then
        return entry
    end
    entry.source_file = file
    if reaper.GetMediaSourceSampleRate(root) <= 0 then
        entry.source_offline = true
    end
    local offset = reaper.GetMediaItemTakeInfo_Value(take, "D_STARTOFFS")
    local rate = reaper.GetMediaItemTakeInfo_Value(take, "D_PLAYRATE")
    local item = reaper.GetMediaItemTake_Item(take)
    local source_length = reaper.GetMediaSourceLength(source)
    if offset_known and source_length > 0 and reaper.GetMediaItemInfo_Value(item, "B_LOOPSRC") == 1 then
        if offset >= source_length then offset = offset % source_length end
        local played = offset + reaper.GetMediaItemInfo_Value(item, "D_LENGTH") * rate
        if played > source_length + LOOP_TOLERANCE_S then
            local far = base + direction * source_length
            entry.loop_start = math.min(base, far)
            entry.loop_end = math.max(base, far)
        end
    end
    if offset_known then
        entry.source_offset = base + direction * offset
    end
    entry.playrate = rate
    entry.pitch = reaper.GetMediaItemTakeInfo_Value(take, "D_PITCH")
    entry.reversed = direction < 0
    entry.stretch_markers = reaper.GetTakeNumStretchMarkers(take)
    return entry
end

-- Get selected items
local function GetSelectedItems()
    local items = as_array({})
    local count = reaper.CountSelectedMediaItems(0)
    
    for i = 0, count - 1 do
        local item = reaper.GetSelectedMediaItem(0, i)
        if item then
            local track = reaper.GetMediaItem_Track(item)
            local track_index = -1
            
            -- Find track index
            for j = 0, reaper.CountTracks(0) - 1 do
                if reaper.GetTrack(0, j) == track then
                    track_index = j
                    break
                end
            end
            
            local take = reaper.GetActiveTake(item)
            local is_midi = (take and reaper.TakeIsMIDI(take)) or false
            -- Guard: GetTakeName requires a take; an item with no active take (empty item,
            -- or one left by explode_takes) would crash on GetTakeName(item).
            local name = ""
            if take then
                name = reaper.GetTakeName(take) or ""
            end
            
            table.insert(items, add_take_source({
                index = i,
                track_index = track_index,
                position = reaper.GetMediaItemInfo_Value(item, "D_POSITION"),
                length = reaper.GetMediaItemInfo_Value(item, "D_LENGTH"),
                name = name,
                is_midi = is_midi
            }, take))
        end
    end
    
    return {ok = true, items = items}
end

-- Get all items
local function GetAllItems()
    local items = as_array({})
    local track_count = reaper.CountTracks(0)
    
    for t = 0, track_count - 1 do
        local track = reaper.GetTrack(0, t)
        local item_count = reaper.CountTrackMediaItems(track)
        
        for i = 0, item_count - 1 do
            local item = reaper.GetTrackMediaItem(track, i)
            if item then
                local take = reaper.GetActiveTake(item)
                local is_midi = (take and reaper.TakeIsMIDI(take)) or false
                -- Guard: GetTakeName needs a take; an item with no active take would crash.
                local name = ""
                if take then
                    name = reaper.GetTakeName(take) or ""
                end
                
                table.insert(items, add_take_source({
                    index = i,
                    track_index = t,
                    position = reaper.GetMediaItemInfo_Value(item, "D_POSITION"),
                    length = reaper.GetMediaItemInfo_Value(item, "D_LENGTH"),
                    name = name,
                    is_midi = is_midi
                }, take))
            end
        end
    end
    
    return {ok = true, items = items}
end

-- Get items on specific track
local function GetTrackItems(track_index)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return {ok = false, error = "Track not found"}
    end
    
    local items = as_array({})
    local item_count = reaper.CountTrackMediaItems(track)
    
    for i = 0, item_count - 1 do
        local item = reaper.GetTrackMediaItem(track, i)
        if item then
            local take = reaper.GetActiveTake(item)
            local is_midi = (take and reaper.TakeIsMIDI(take)) or false
            -- Guard: GetTakeName requires a take; an item with no active take (empty item,
            -- or one left by explode_takes) would crash on GetTakeName(item).
            local name = ""
            if take then
                name = reaper.GetTakeName(take) or ""
            end
            
            table.insert(items, add_take_source({
                index = i,
                track_index = track_index,
                position = reaper.GetMediaItemInfo_Value(item, "D_POSITION"),
                length = reaper.GetMediaItemInfo_Value(item, "D_LENGTH"),
                name = name,
                is_midi = is_midi
            }, take))
        end
    end
    
    return {ok = true, items = items}
end

-- Create MIDI item
local function CreateMIDIItem(track_index, start_pos, end_pos)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return {ok = false, error = "Track not found"}
    end
    
    local item = reaper.CreateNewMIDIItemInProj(track, start_pos, end_pos, false)
    if not item then
        return {ok = false, error = "Failed to create MIDI item"}
    end
    reaper.MarkTrackItemsDirty(track, item)

    -- Find item index on track
    local item_index = -1
    for i = 0, reaper.CountTrackMediaItems(track) - 1 do
        if reaper.GetTrackMediaItem(track, i) == item then
            item_index = i
            break
        end
    end
    
    return {ok = true, item_index = item_index}
end

-- Create audio item (empty)
local function CreateAudioItem(track_index, start_pos, end_pos)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return {ok = false, error = "Track not found"}
    end
    
    -- Create empty item
    local item = reaper.AddMediaItemToTrack(track)
    if not item then
        return {ok = false, error = "Failed to create audio item"}
    end
    
    -- Set position and length
    reaper.SetMediaItemInfo_Value(item, "D_POSITION", start_pos)
    reaper.SetMediaItemInfo_Value(item, "D_LENGTH", end_pos - start_pos)
    
    -- Find item index on track
    local item_index = -1
    for i = 0, reaper.CountTrackMediaItems(track) - 1 do
        if reaper.GetTrackMediaItem(track, i) == item then
            item_index = i
            break
        end
    end
    
    return {ok = true, item_index = item_index}
end

-- Set item loop source
local function SetItemLoopSource(track_index, item_index, loop_source)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return {ok = false, error = "Track not found"}
    end
    
    local item = reaper.GetTrackMediaItem(track, item_index)
    if not item then
        return {ok = false, error = "Item not found"}
    end
    
    reaper.SetMediaItemInfo_Value(item, "B_LOOPSRC", loop_source and 1 or 0)
    return {ok = true}
end

-- Insert MIDI note
local function InsertMIDINote(track_index, item_index, pitch, start_ppq, length_ppq, velocity, channel)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return {ok = false, error = "Track not found"}
    end
    
    local item = reaper.GetTrackMediaItem(track, item_index)
    if not item then
        return {ok = false, error = "Item not found"}
    end
    
    local take = reaper.GetActiveTake(item)
    if not take or not reaper.TakeIsMIDI(take) then
        return {ok = false, error = "Not a MIDI take"}
    end
    
    -- Convert time to PPQ
    local item_pos = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
    local ppq_start = reaper.MIDI_GetPPQPosFromProjTime(take, item_pos + start_ppq)
    local ppq_end = reaper.MIDI_GetPPQPosFromProjTime(take, item_pos + start_ppq + length_ppq)
    
    reaper.MIDI_InsertNote(take, false, false, ppq_start, ppq_end, channel or 0, pitch, velocity or 100, false)
    reaper.MIDI_Sort(take)
    
    return {ok = true}
end

-- Track operations
local function GetTrackVolume(track_index)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return {ok = false, error = "Track not found"}
    end
    
    local vol = reaper.GetMediaTrackInfo_Value(track, "D_VOL")
    return {ok = true, ret = vol}
end

local function SetTrackVolume(track_index, volume)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return {ok = false, error = "Track not found"}
    end
    
    reaper.SetMediaTrackInfo_Value(track, "D_VOL", volume)
    return {ok = true}
end

local function GetTrackPan(track_index)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return {ok = false, error = "Track not found"}
    end
    
    local pan = reaper.GetMediaTrackInfo_Value(track, "D_PAN")
    return {ok = true, ret = pan}
end

local function SetTrackPan(track_index, pan)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return {ok = false, error = "Track not found"}
    end
    
    reaper.SetMediaTrackInfo_Value(track, "D_PAN", pan)
    return {ok = true}
end

local function SetTrackMute(track_index, mute)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return {ok = false, error = "Track not found"}
    end
    
    reaper.SetMediaTrackInfo_Value(track, "B_MUTE", mute and 1 or 0)
    return {ok = true}
end

local function SetTrackSolo(track_index, solo)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return {ok = false, error = "Track not found"}
    end
    
    reaper.SetMediaTrackInfo_Value(track, "I_SOLO", solo and 1 or 0)
    return {ok = true}
end

-- Transport operations
local function Play()
    reaper.Main_OnCommand(1007, 0) -- Transport: Play
    return {ok = true}
end

local function Stop()
    reaper.Main_OnCommand(1016, 0) -- Transport: Stop
    return {ok = true}
end

local function GetTempo()
    local tempo = reaper.Master_GetTempo()
    return {ok = true, ret = tempo}
end

local function SetTempo(bpm)
    reaper.SetTempoTimeSigMarker(0, -1, -1, -1, -1, bpm, 0, 0, false)
    return {ok = true}
end

local function GetTimeSignature()
    local numerator, denominator, tempo = reaper.TimeMap_GetTimeSigAtTime(0, 0)
    return {ok = true, numerator = numerator, denominator = denominator, tempo = tempo}
end

-- Get or create an FX parameter envelope
local function GetFXEnvelope(track_index, fx_index, param_index)
    local track
    if track_index == -1 then
        track = reaper.GetMasterTrack(0)
    else
        track = reaper.GetTrack(0, track_index)
    end

    if not track then
        return {ok = false, error = "Track not found"}
    end

    -- GetFXEnvelope creates the envelope if it doesn't exist
    local envelope = reaper.GetFXEnvelope(track, fx_index, param_index, true)
    if not envelope then
        return {ok = false, error = "Could not get/create FX envelope"}
    end

    -- Get envelope info
    local retval, env_name = reaper.GetEnvelopeName(envelope)
    local point_count = reaper.CountEnvelopePoints(envelope)

    -- Get the parameter name for context
    local param_retval, param_name = reaper.TrackFX_GetParamName(track, fx_index, param_index, "")

    return {
        ok = true,
        envelope_name = env_name,
        param_name = param_name,
        point_count = point_count,
        track_index = track_index,
        fx_index = fx_index,
        param_index = param_index
    }
end

-- Add a point to an FX parameter envelope
local function AddFXEnvelopePoint(track_index, fx_index, param_index, time, value, shape)
    local track
    if track_index == -1 then
        track = reaper.GetMasterTrack(0)
    else
        track = reaper.GetTrack(0, track_index)
    end

    if not track then
        return {ok = false, error = "Track not found"}
    end

    -- Get or create the envelope
    local envelope = reaper.GetFXEnvelope(track, fx_index, param_index, true)
    if not envelope then
        return {ok = false, error = "Could not get/create FX envelope"}
    end

    -- Add the point (shape: 0=linear, 1=square, 2=slow start/end, 3=fast start, 4=fast end, 5=bezier)
    --
    -- InsertEnvelopePoint returns a BOOLEAN, not an index. Assigning it straight to
    -- point_index meant a caller chaining this into delete_fx_envelope_point handed it
    -- `true`, which coerces to 1, and deleted point 1 instead of the one just added.
    -- Resolve the real index AFTER sorting, since sorting is what fixes the position.
    local inserted = reaper.InsertEnvelopePoint(envelope, time, value, shape or 0, 0, false, true)
    reaper.Envelope_SortPoints(envelope)

    if not inserted then
        return {ok = false, error = "InsertEnvelopePoint failed", time = time, value = value}
    end

    return {
        ok = true,
        point_index = reaper.GetEnvelopePointByTime(envelope, time),
        time = time,
        value = value,
        shown = reaper.Envelope_FormatValue(envelope, value),
        shape = shape or 0
    }
end

-- Get all points from an FX parameter envelope
local function GetFXEnvelopePoints(track_index, fx_index, param_index)
    local track
    if track_index == -1 then
        track = reaper.GetMasterTrack(0)
    else
        track = reaper.GetTrack(0, track_index)
    end

    if not track then
        return {ok = false, error = "Track not found"}
    end

    local envelope = reaper.GetFXEnvelope(track, fx_index, param_index, false)
    if not envelope then
        return {ok = false, error = "FX envelope not found (not created yet)"}
    end

    local points = as_array({})
    local count = reaper.CountEnvelopePoints(envelope)

    for i = 0, count - 1 do
        local retval, time, value, shape, tension, selected = reaper.GetEnvelopePoint(envelope, i)
        if retval then
            table.insert(points, {
                index = i,
                time = time,
                value = value,
                shown = reaper.Envelope_FormatValue(envelope, value),
                shape = shape,
                tension = tension,
                selected = selected
            })
        end
    end

    return {ok = true, points = points, count = count}
end

-- Delete a point from an FX parameter envelope
local function DeleteFXEnvelopePoint(track_index, fx_index, param_index, point_index)
    local track
    if track_index == -1 then
        track = reaper.GetMasterTrack(0)
    else
        track = reaper.GetTrack(0, track_index)
    end

    if not track then
        return {ok = false, error = "Track not found"}
    end

    local envelope = reaper.GetFXEnvelope(track, fx_index, param_index, false)
    if not envelope then
        return {ok = false, error = "FX envelope not found"}
    end

    local retval = reaper.DeleteEnvelopePointEx(envelope, -1, point_index)
    return {ok = retval}
end

-- Clear all points from an FX parameter envelope
local function ClearFXEnvelope(track_index, fx_index, param_index)
    local track
    if track_index == -1 then
        track = reaper.GetMasterTrack(0)
    else
        track = reaper.GetTrack(0, track_index)
    end

    if not track then
        return {ok = false, error = "Track not found"}
    end

    local envelope = reaper.GetFXEnvelope(track, fx_index, param_index, false)
    if not envelope then
        return {ok = false, error = "FX envelope not found"}
    end

    -- Delete all points
    local count = reaper.CountEnvelopePoints(envelope)
    for i = count - 1, 0, -1 do
        reaper.DeleteEnvelopePointEx(envelope, -1, i)
    end

    return {ok = true, deleted_count = count}
end

-- Get comprehensive project summary for Claude context
local function GetProjectSummary()
    -- Helper to convert linear volume to dB
    local function linear_to_db(vol)
        if vol <= 0 then return -150 end
        return 20 * math.log(vol) / math.log(10)
    end

    -- Get project name and path
    local retval, project_path = reaper.EnumProjects(-1, "")
    local project_name = ""
    if project_path and project_path ~= "" then
        project_name = project_path:match("([^/\\]+)%.rpp$") or project_path:match("([^/\\]+)$") or ""
    end

    -- Get tempo and time signature
    local bpm, bpi = reaper.GetProjectTimeSignature2(0)

    -- Get project length
    local project_length = reaper.GetProjectLength(0)

    -- Get track count
    local track_count = reaper.CountTracks(0)

    -- Get all tracks info
    local tracks = as_array({})
    for i = 0, track_count - 1 do
        local track = reaper.GetTrack(0, i)
        if track then
            local retval, name = reaper.GetTrackName(track)
            local vol = reaper.GetMediaTrackInfo_Value(track, "D_VOL")
            local pan = reaper.GetMediaTrackInfo_Value(track, "D_PAN")
            local mute = reaper.GetMediaTrackInfo_Value(track, "B_MUTE") == 1
            local solo = reaper.GetMediaTrackInfo_Value(track, "I_SOLO") > 0

            -- Get FX info
            local fx_count = reaper.TrackFX_GetCount(track)
            local fx_names = as_array({})
            for j = 0, fx_count - 1 do
                local retval, fx_name = reaper.TrackFX_GetFXName(track, j, "")
                if retval then
                    table.insert(fx_names, fx_name)
                end
            end

            table.insert(tracks, {
                index = i,
                name = name,
                volume_db = linear_to_db(vol),
                pan = pan,
                mute = mute,
                solo = solo,
                fx_count = fx_count,
                fx_names = fx_names,
                chain_bypassed = fx_count > 0 and reaper.GetMediaTrackInfo_Value(track, "I_FXEN") == 0 or nil,
                folder_depth = reaper.GetTrackDepth(track) > 0 and reaper.GetTrackDepth(track) or nil,
                is_folder = reaper.GetMediaTrackInfo_Value(track, "I_FOLDERDEPTH") == 1 or nil,
                parent_index = reaper.GetParentTrack(track)
                    and math.floor(reaper.GetMediaTrackInfo_Value(reaper.GetParentTrack(track), "IP_TRACKNUMBER")) - 1 or nil,
                hidden_in = hidden_in_of(track, false)
            })
        end
    end

    -- Get master track info
    local master = reaper.GetMasterTrack(0)
    local master_vol = reaper.GetMediaTrackInfo_Value(master, "D_VOL")
    local master_fx_count = reaper.TrackFX_GetCount(master)
    local master_fx_names = as_array({})
    for j = 0, master_fx_count - 1 do
        local retval, fx_name = reaper.TrackFX_GetFXName(master, j, "")
        if retval then
            table.insert(master_fx_names, fx_name)
        end
    end

    local master_info = {
        volume_db = linear_to_db(master_vol),
        fx_count = master_fx_count,
        fx_names = master_fx_names,
        chain_bypassed = master_fx_count > 0 and reaper.GetMediaTrackInfo_Value(master, "I_FXEN") == 0 or nil,
        hidden_in = hidden_in_of(master, true)
    }

    -- Get markers and regions
    local markers = as_array({})
    local regions = as_array({})
    local ret, num_markers, num_regions = reaper.CountProjectMarkers(0)
    for i = 0, num_markers + num_regions - 1 do
        local retval, isrgn, pos, rgnend, name, markrgnindexnumber = reaper.EnumProjectMarkers(i)
        if retval then
            if isrgn then
                table.insert(regions, {
                    index = markrgnindexnumber,
                    start = pos,
                    ["end"] = rgnend,
                    name = name
                })
            else
                table.insert(markers, {
                    index = markrgnindexnumber,
                    position = pos,
                    name = name
                })
            end
        end
    end

    return {
        ok = true,
        project_name = project_name,
        project_path = project_path,
        tempo = bpm,
        time_signature = {numerator = bpi, denominator = 4},
        project_length = project_length,
        track_count = track_count,
        tracks = tracks,
        master = master_info,
        markers = markers,
        regions = regions
    }
end

local function track_fx_block(chunk, fx_index)
    local depth, chain_depth, current = 0, nil, -1
    local want_block, capture, capture_depth = false, nil, nil
    local found_chain = false
    for line in (chunk .. "\n"):gmatch("(.-)\r?\n") do
        local trimmed = line:match("^%s*(.-)%s*$")
        local opens = trimmed:sub(1, 1) == "<"
        local closes = trimmed == ">"
        if capture then
            capture[#capture + 1] = line
            if opens then
                depth = depth + 1
            elseif closes then
                depth = depth - 1
                if depth == capture_depth then
                    return table.concat(capture, "\n")
                end
            end
        else
            if chain_depth and depth == chain_depth then
                if trimmed:match("^BYPASS%s") or trimmed == "BYPASS" then
                    current = current + 1
                    want_block = true
                elseif opens and want_block then
                    want_block = false
                    if current == fx_index then
                        capture, capture_depth = {trimmed}, depth
                    end
                elseif closes then
                    chain_depth = nil
                end
            end
            if opens then
                local tag = trimmed:match("^<(%S+)")
                depth = depth + 1
                if tag == "FXCHAIN" and depth == 2 and not found_chain then
                    chain_depth, found_chain = depth, true
                end
            elseif closes then
                depth = depth - 1
            end
        end
    end
    if not found_chain then
        return nil, "No FX chain found on track"
    end
    return nil, "FX not found at index " .. tostring(fx_index)
end

local function InsertFXFromChunk(track_index, position, fx_block, oversampling)
    if type(fx_block) ~= "string" or not fx_block:find("^%s*BYPASS") then
        return {ok = false, error = "fx_block must be an FX chain entry starting with BYPASS"}
    end
    local dest = track_index == -1 and reaper.GetMasterTrack(0) or reaper.GetTrack(0, track_index)
    if not dest then
        return {ok = false, error = "Track not found"}
    end
    local count = reaper.TrackFX_GetCount(dest)
    if type(position) ~= "number" or position < 0 or position > count then
        position = count
    end

    reaper.PreventUIRefresh(1)
    local temp_index = reaper.CountTracks(0)
    reaper.InsertTrackAtIndex(temp_index, false)
    local temp = reaper.GetTrack(0, temp_index)
    local loaded = false
    local ok, chunk = reaper.GetTrackStateChunk(temp, "", false)
    if ok and not chunk:find("<FXCHAIN", 1, true) then
        local body = fx_block:gsub("%s*$", "")
        local fxchain = "<FXCHAIN\nSHOW 0\nLASTSEL 0\nDOCKED 0\n" .. body .. "\n>\n"
        local replaced, n = chunk:gsub(">%s*$", function() return fxchain .. ">" end)
        if n == 1 and reaper.SetTrackStateChunk(temp, replaced, false)
                and reaper.TrackFX_GetCount(temp) == 1 then
            reaper.TrackFX_CopyToTrack(temp, 0, dest, position, true)
            loaded = true
        end
    end
    reaper.DeleteTrack(temp)
    reaper.PreventUIRefresh(-1)

    if not loaded then
        return {ok = false, error = "REAPER could not load the FX from its chunk"}
    end
    local _, name = reaper.TrackFX_GetFXName(dest, position, "")
    local result = {ok = true, dest_fx_index = position, name = name}
    if type(oversampling) == "number" and oversampling > 0 then
        local set = SetFXOversampling(track_index, position, oversampling)
        result.oversampling = set.ok and set.oversampling or 0
        if result.oversampling ~= oversampling then
            result.note = "This FX was oversampled (level " .. math.floor(oversampling) .. ") in the other project and REAPER did not take that setting here."
        end
    end
    return result
end

-- Report the deployed bridge's version so the server can detect a stale script.
-- REAPER runs whatever copy lives in its Scripts folder and that copy is deployed by
-- hand, so the two halves drift apart silently. A bridge older than this answers
-- "Unknown function: GetBridgeVersion", which the server reads as "too old to
-- identify itself" and turns into an actionable redeploy message.
local function GetBridgeVersion()
    return {ok = true, version = BRIDGE_VERSION, can_reload = BRIDGE_PATH ~= "", path = BRIDGE_PATH}
end

local pending_reload = nil

local function ReloadBridge()
    if BRIDGE_PATH == "" then
        return {ok = false, error = "The bridge cannot tell which file it was loaded from, so it cannot reload itself. Re-run it in REAPER."}
    end
    local chunk, err = loadfile(BRIDGE_PATH)
    if not chunk then
        return {ok = false, error = "Could not load " .. BRIDGE_PATH .. ": " .. tostring(err)}
    end
    pending_reload = chunk
    return {ok = true, reloading = true, from_version = BRIDGE_VERSION, path = BRIDGE_PATH}
end

-- Export function table for DSL
DSL_FUNCTIONS = {
    -- Bridge metadata
    GetBridgeVersion = GetBridgeVersion,
    GetActionInfo = GetActionInfo,
    RunAction = run_action,
    InsertFXFromChunk = InsertFXFromChunk,
    SetFXOversampling = SetFXOversampling,
    ReloadBridge = ReloadBridge,

    -- Track info
    GetTrackInfo = GetTrackInfo,
    GetTrackFXList = GetTrackFXList,
    InsertAudioFile = InsertAudioFile,
    CreateClickTrack = CreateClickTrack,
    GetAllTracksInfo = GetAllTracksInfo,
    GetSelectedTracks = GetSelectedTracks,
    SetTrackNotes = SetTrackNotes,
    
    -- Time operations
    GetCursorPosition = GetCursorPosition,
    GetTimeSelection = GetTimeSelection,
    SetTimeSelection = SetTimeSelection,
    GetLoopTimeRange = GetLoopTimeRange,
    BarsToTime = BarsToTime,
    FindRegion = FindRegion,
    FindMarker = FindMarker,
    
    -- Item operations
    GetSelectedItems = GetSelectedItems,
    GetAllItems = GetAllItems,
    GetTrackItems = GetTrackItems,
    CreateMIDIItem = CreateMIDIItem,
    CreateAudioItem = CreateAudioItem,
    SetItemLoopSource = SetItemLoopSource,
    InsertMIDINote = InsertMIDINote,
    
    -- Track operations
    GetTrackVolume = GetTrackVolume,
    SetTrackVolume = SetTrackVolume,
    GetTrackPan = GetTrackPan,
    SetTrackPan = SetTrackPan,
    SetTrackMute = SetTrackMute,
    SetTrackSolo = SetTrackSolo,
    
    -- Transport
    Play = Play,
    Stop = Stop,
    GetTempo = GetTempo,
    SetTempo = SetTempo,
    GetTimeSignature = GetTimeSignature,

    -- Project summary
    GetProjectSummary = GetProjectSummary,

    -- FX parameter automation
    GetFXEnvelope = GetFXEnvelope,
    AddFXEnvelopePoint = AddFXEnvelopePoint,
    GetFXEnvelopePoints = GetFXEnvelopePoints,
    DeleteFXEnvelopePoint = DeleteFXEnvelopePoint,
    ClearFXEnvelope = ClearFXEnvelope
}

-- ReaEQ bands

do
    local function read_band(track, fx_index, band)
        local found, kind = reaper.TrackFX_GetNamedConfigParm(track, fx_index, "BANDTYPE" .. band)
        if not found or tonumber(kind) == nil then
            return nil
        end
        local _, enabled = reaper.TrackFX_GetNamedConfigParm(track, fx_index, "BANDENABLED" .. band)
        local _, bandtype, bandidx = reaper.TrackFX_GetEQParam(track, fx_index, band * 3)
        return {band = band, type = math.floor(tonumber(kind)), enabled = tonumber(enabled) ~= 0,
                bandtype = bandtype, bandidx = bandidx}
    end

    local function find_eq(track_index, fx_index)
        local track = track_index == -1 and reaper.GetMasterTrack(0) or reaper.GetTrack(0, track_index)
        if not track then
            return nil, {ok = false, error = "Track not found"}
        end
        if not reaper.TrackFX_GetFXName(track, fx_index, "") then
            return nil, {ok = false, error = "No FX with index " .. tostring(fx_index) .. " on track " .. tostring(track_index)}
        end
        if not read_band(track, fx_index, 0) then
            return nil, {ok = false, error = "FX " .. tostring(fx_index) .. " on track " .. tostring(track_index) .. " is not a ReaEQ"}
        end
        return track
    end

    local function all_bands(track, fx_index)
        local bands = {}
        for band = 0, math.floor(reaper.TrackFX_GetNumParams(track, fx_index) / 3) do
            local state = read_band(track, fx_index, band)
            if not state then
                break
            end
            bands[#bands + 1] = state
        end
        return bands
    end

    function DSL_FUNCTIONS.GetEQBandStates(track_index, fx_index)
        local track, err = find_eq(track_index, fx_index)
        if not track then
            return err
        end
        return {ok = true, bands = all_bands(track, fx_index)}
    end

    function DSL_FUNCTIONS.SetEQBandType(track_index, fx_index, band, kind, enabled)
        local track, err = find_eq(track_index, fx_index)
        if not track then
            return err
        end
        if not read_band(track, fx_index, band) then
            return {ok = false, error = "This ReaEQ has " .. #all_bands(track, fx_index) .. " bands, so there is no band " .. tostring(band)}
        end
        reaper.TrackFX_SetNamedConfigParm(track, fx_index, "BANDTYPE" .. band, tostring(kind))
        if enabled ~= nil then
            reaper.TrackFX_SetNamedConfigParm(track, fx_index, "BANDENABLED" .. band, enabled and "1" or "0")
        end
        reaper.TrackFX_SetParam(track, fx_index, band * 3, (reaper.TrackFX_GetParam(track, fx_index, band * 3)))
        local state = read_band(track, fx_index, band)
        if state.type ~= kind or (enabled ~= nil and state.enabled ~= enabled) then
            return {ok = false, error = "REAPER did not take the change", now = state}
        end
        state.ok = true
        return state
    end
end

-- Resolve a take from (track_index, item_index, take_index).
-- Returns take, nil on success, or nil, errmsg on any out-of-range index.
-- Used by the Take FX handlers (TakeFX_* needs a MediaItem_Take*, not indices).
local function resolve_take(track_index, item_index, take_index)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return nil, "Track not found at index " .. tostring(track_index)
    end
    local item = reaper.GetTrackMediaItem(track, item_index)
    if not item then
        return nil, "Media item not found at index " .. tostring(item_index)
            .. " on track " .. tostring(track_index)
    end
    local take = reaper.GetTake(item, take_index)
    if not take then
        return nil, "Take not found at index " .. tostring(take_index)
    end
    return take, nil
end

-- Run a Main_OnCommand action against exactly one item: save the current item selection,
-- select only the target, fire the action, then restore whatever saved items still exist
-- (destructive actions like explode can invalidate item pointers; ValidatePtr2 guards that).
local function run_item_action(track_index, item_index, cmd_id)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return false, "Track not found at index " .. tostring(track_index)
    end
    local item = reaper.GetTrackMediaItem(track, item_index)
    if not item then
        return false, "Media item not found at index " .. tostring(item_index)
            .. " on track " .. tostring(track_index)
    end
    local saved_cursor = reaper.GetCursorPosition()
    local saved = {}
    for i = 0, reaper.CountSelectedMediaItems(0) - 1 do
        saved[#saved + 1] = reaper.GetSelectedMediaItem(0, i)
    end
    reaper.SelectAllMediaItems(0, false)
    reaper.SetMediaItemSelected(item, true)
    reaper.Main_OnCommand(cmd_id, 0)
    reaper.SetEditCurPos(saved_cursor, false, false)
    reaper.SelectAllMediaItems(0, false)
    for _, it in ipairs(saved) do
        if reaper.ValidatePtr2(0, it, "MediaItem*") then
            reaper.SetMediaItemSelected(it, true)
        end
    end
    reaper.UpdateArrange()
    return true, nil
end

local TRACK_ENVELOPE_ACTIONS = {
    ["Volume"] = 40406, ["Pan"] = 40407, ["Volume (Pre-FX)"] = 40408, ["Pan (Pre-FX)"] = 40409,
    ["Mute"] = 40867, ["Trim Volume"] = 42020, ["Width"] = 41870, ["Width (Pre-FX)"] = 41869,
}
local VOLUME_ENVELOPE_NAMES = {["Volume"] = true, ["Volume (Pre-FX)"] = true, ["Trim Volume"] = true}

-- Resolve a track envelope by name from (track_index, env_name). -1 = master track.
local function resolve_envelope(track_index, env_name)
    local track
    if track_index == -1 then
        track = reaper.GetMasterTrack(0)
    else
        track = reaper.GetTrack(0, track_index)
    end
    if not track then
        return nil, "Track not found at index " .. tostring(track_index)
    end
    local env = reaper.GetTrackEnvelopeByName(track, env_name)
    if not env then
        local how = TRACK_ENVELOPE_ACTIONS[env_name] and "add_envelope_point creates it"
            or "create/show it in REAPER first"
        return nil, "Envelope '" .. tostring(env_name) .. "' not found on track "
            .. tostring(track_index) .. " (" .. how .. ")", track
    end
    return env, nil, track
end

local track_control, describe_moved_control
do
    local TRACK_CONTROLS = {["Volume"] = "D_VOL", ["Pan"] = "D_PAN", ["Width"] = "D_WIDTH"}

    function track_control(track, env_name)
        local key = TRACK_CONTROLS[env_name]
        return key and reaper.GetMediaTrackInfo_Value(track, key)
    end

    function describe_moved_control(track, env, env_name, before, replaced)
        local after = track_control(track, env_name)
        if not before or math.abs(after - before) < 0.000001 then return nil end
        local _, _, start = reaper.GetEnvelopePoint(env, 0)
        local control = env_name:lower()
        local level = reaper.Envelope_FormatValue(env, start)
        local note = "REAPER moved the track's " .. control .. " (" .. level .. ") into the new envelope and reset the track control. "
        if replaced then
            note = note .. "The new point replaced it at 0:00, so " .. level .. " no longer applies."
        else
            note = note .. "The envelope's point at 0:00 now holds it; a point added there overrides it."
        end
        return {control = control, value = level}, note
    end
end

local TOUCH_FIRST_SELECTED_TRACK = 40914
local LAST_TOUCHED_TRACK_ENVELOPES = {["Width"] = true, ["Width (Pre-FX)"] = true}

local function create_track_envelope(track, env_name)
    local action = TRACK_ENVELOPE_ACTIONS[env_name]
    if not action then return nil end
    local selected = {}
    for i = 0, reaper.CountSelectedTracks2(0, true) - 1 do
        selected[#selected + 1] = reaper.GetSelectedTrack2(0, i, true)
    end
    for _, t in ipairs(selected) do reaper.SetTrackSelected(t, false) end
    local function touch(t)
        reaper.SetTrackSelected(t, true)
        reaper.Main_OnCommand(TOUCH_FIRST_SELECTED_TRACK, 0)
        reaper.SetTrackSelected(t, false)
    end
    local touched = LAST_TOUCHED_TRACK_ENVELOPES[env_name] and reaper.GetLastTouchedTrack()
    if LAST_TOUCHED_TRACK_ENVELOPES[env_name] then touch(track) end
    reaper.SetTrackSelected(track, true)
    reaper.Main_OnCommand(action, 0)
    reaper.SetTrackSelected(track, false)
    if touched then touch(touched) end
    for _, t in ipairs(selected) do
        if reaper.ValidatePtr2(0, t, "MediaTrack*") then reaper.SetTrackSelected(t, true) end
    end
    return reaper.GetTrackEnvelopeByName(track, env_name)
end

-- Envelope values
local VOLUME_ENVELOPE_CHUNKS = {"<VOLENV", "<VOLENV2", "<VOLENV3"}
local ENVELOPE_SILENCE_DB = -150

local function is_volume_envelope(track, env)
    for _, chunk_name in ipairs(VOLUME_ENVELOPE_CHUNKS) do
        if reaper.GetTrackEnvelopeByChunkName(track, chunk_name) == env then return true end
    end
    return false
end

local function envelope_scaling(env)
    return reaper.GetEnvelopeScalingMode(env) == 1 and "fader" or "amplitude"
end

local function envelope_db_to_value(env, db)
    local gain = db > ENVELOPE_SILENCE_DB and 10 ^ (db / 20) or 0
    return reaper.ScaleToEnvelopeMode(reaper.GetEnvelopeScalingMode(env), gain)
end

local function envelope_value_to_db(env, value)
    local gain = reaper.ScaleFromEnvelopeMode(reaper.GetEnvelopeScalingMode(env), value)
    if not gain or gain <= 0 then return ENVELOPE_SILENCE_DB end
    local db = 20 * math.log(gain, 10)
    if db <= ENVELOPE_SILENCE_DB then return ENVELOPE_SILENCE_DB end
    return math.floor(db * 100 + 0.5) / 100
end

local function describe_envelope_point(env, volume, point)
    point.shown = reaper.Envelope_FormatValue(env, point.value)
    if volume then point.value_db = envelope_value_to_db(env, point.value) end
    return point
end

local function refuse_envelope_value(volume, value, value_db)
    if value_db ~= nil then
        if not volume then
            return "value_db applies only to Volume, Volume (Pre-FX) and Trim Volume; pass value"
        end
    elseif value == nil then
        return "Pass value or value_db"
    elseif volume and value < 0 then
        return "A volume envelope value below 0 is silence; pass the level in dB as value_db"
    end
    return nil
end

local function insert_track_envelope_point(track, env, time, value, value_db, shape, tension, selected)
    local volume = is_volume_envelope(track, env)
    local refusal = refuse_envelope_value(volume, value, value_db)
    if refusal then
        return {ok = false, error = refusal}
    end
    if value_db ~= nil then
        value = envelope_db_to_value(env, value_db)
    end
    local inserted = reaper.InsertEnvelopePoint(env, time, value, shape or 0, tension or 0,
        selected and true or false, false)
    reaper.Envelope_SortPoints(env)
    reaper.UpdateArrange()
    if not inserted then
        return {ok = false, ret = false, error = "InsertEnvelopePoint failed"}
    end
    local index = reaper.GetEnvelopePointByTime(env, time)
    local _, at, stored = reaper.GetEnvelopePoint(env, index)
    local result = describe_envelope_point(env, volume,
        {ok = true, ret = true, point_index = index, time = at, value = stored})
    if volume then result.scaling = envelope_scaling(env) end
    return result
end

-- Resolve the active MIDI take of (track_index, item_index).
local function resolve_midi_take(track_index, item_index)
    local track = reaper.GetTrack(0, track_index)
    if not track then
        return nil, "Track not found at index " .. tostring(track_index)
    end
    local item = reaper.GetTrackMediaItem(track, item_index)
    if not item then
        return nil, "Media item not found at index " .. tostring(item_index)
            .. " on track " .. tostring(track_index)
    end
    local take = reaper.GetActiveTake(item)
    if not take or not reaper.TakeIsMIDI(take) then
        return nil, "Active take of item " .. tostring(item_index) .. " is not MIDI"
    end
    return take, nil
end

-- === v1.6.0 MIDI utilities — shared helpers ==============================
-- Pure transform seams (no reaper.*), sliced out for headless golden tests.
-- === MIDI_PURE_BEGIN (sliceable: no reaper.* — headless-testable) ===
-- note fields used here: {index, startppq, endppq, chan, pitch, vel, selected, muted}.
-- ctx = {item_start_ppq, ppq_per_qn}. A beat bound b maps to PPQ item_start_ppq + b*ppq_per_qn.
local function note_in_filter(note, filt, ctx)
    if note.pitch < (filt.pitch_low or 0) then return false end
    if note.pitch > (filt.pitch_high or 127) then return false end
    if filt.channel ~= nil and filt.channel ~= -1 and note.chan ~= filt.channel then return false end
    if filt.start_beat ~= nil and note.startppq < ctx.item_start_ppq + filt.start_beat * ctx.ppq_per_qn then
        return false
    end
    if filt.end_beat ~= nil and note.startppq > ctx.item_start_ppq + filt.end_beat * ctx.ppq_per_qn then
        return false
    end
    return true
end

-- transpose: pitch-only, count-preserving. Out-of-range result pitch -> skip (D3).
local function transpose_notes_pure(notes, semitones, filt, ctx)
    local changes = {}
    local notes_changed, skipped = 0, 0
    for _, n in ipairs(notes) do
        if note_in_filter(n, filt, ctx) then
            local np = n.pitch + semitones
            if np < 0 or np > 127 then
                skipped = skipped + 1
            elseif np ~= n.pitch then
                changes[#changes + 1] = {index = n.index, new_pitch = np}
                notes_changed = notes_changed + 1
            end
        end
    end
    return {changes = changes, notes_changed = notes_changed, skipped = skipped}
end

-- nudge: shift matched notes' start AND end by the same tick delta (length preserved).
-- Notes moved before item start / past item end are ALLOWED and counted (D10), never clamped.
local function nudge_notes_pure(notes, delta_ppq, filt, ctx)
    local changes = {}
    local notes_changed, out_of_bounds = 0, 0
    if delta_ppq ~= 0 then
        for _, n in ipairs(notes) do
            if note_in_filter(n, filt, ctx) then
                local len = n.endppq - n.startppq
                local ns = n.startppq + delta_ppq
                local oob = false
                -- REAPER refuses MIDI notes before the item/source start; clamp to it and flag [D10].
                if ns < ctx.item_start_ppq then
                    ns = ctx.item_start_ppq
                    oob = true
                end
                local ne = ns + len                             -- length preserved
                if ne > ctx.item_end_ppq then oob = true end    -- past item end: REAPER allows, just flag
                if ns ~= n.startppq then                        -- only write notes that actually move
                    changes[#changes + 1] = {index = n.index, new_start = ns, new_end = ne}
                    notes_changed = notes_changed + 1
                end
                if oob then out_of_bounds = out_of_bounds + 1 end
            end
        end
    end
    return {changes = changes, notes_changed = notes_changed, out_of_bounds = out_of_bounds}
end

-- filter to the notes flagged selected in REAPER (order/fields/absolute index preserved).
local function filter_selected(notes)
    local out = {}
    for _, n in ipairs(notes) do
        if n.selected then out[#out + 1] = n end
    end
    return out
end

-- set_midi_note seams (single-note edit) ----------------------------------
local function beats_to_take_ppq(beat, item_start_ppq, ppq_per_qn)
    return item_start_ppq + beat * ppq_per_qn
end
local function len_beats_to_ppq(len_beats, ppq_per_qn)
    return len_beats * ppq_per_qn
end
-- move (start only) preserves length; resize (length only) keeps start; both sets both; neither untouched.
local function compute_note_span(old_start, old_end, new_start_ppq, new_len_ppq)
    if new_start_ppq and new_len_ppq then
        return new_start_ppq, new_start_ppq + new_len_ppq
    elseif new_start_ppq then
        return new_start_ppq, new_start_ppq + (old_end - old_start)
    elseif new_len_ppq then
        return old_start, old_start + new_len_ppq
    else
        return old_start, old_end
    end
end
local function note_out_of_bounds(startppq, endppq, item_start_ppq, item_end_ppq)
    return startppq < item_start_ppq or endppq > item_end_ppq
end
local function valid_pitch(p) return type(p) == "number" and p == math.floor(p) and p >= 0 and p <= 127 end
local function valid_channel(c) return type(c) == "number" and c == math.floor(c) and c >= 0 and c <= 15 end
local function valid_length(l) return type(l) == "number" and l > 0 end

-- linear velocity ramp keyed on onset: earliest filtered note -> start_vel, latest -> end_vel.
-- Notes sharing an onset get the same t (chord = one velocity). Result clamped to 1-127 (D3).
local function midi_ramp_velocities(notes, filt, ctx, start_vel, end_vel)
    local matched, min_ppq, max_ppq = {}, nil, nil
    for _, n in ipairs(notes) do
        if note_in_filter(n, filt, ctx) then
            matched[#matched + 1] = n
            if not min_ppq or n.startppq < min_ppq then min_ppq = n.startppq end
            if not max_ppq or n.startppq > max_ppq then max_ppq = n.startppq end
        end
    end
    local changes, notes_changed, clamped = {}, 0, 0
    local span = (max_ppq and max_ppq - min_ppq) or 0
    for _, n in ipairs(matched) do
        local t = (span > 0) and (n.startppq - min_ppq) / span or 0
        local nv = math.floor(start_vel + t * (end_vel - start_vel) + 0.5)
        if nv < 1 then nv = 1; clamped = clamped + 1
        elseif nv > 127 then nv = 127; clamped = clamped + 1 end
        if nv ~= n.vel then
            changes[#changes + 1] = {index = n.index, new_vel = nv}
            notes_changed = notes_changed + 1
        end
    end
    return {changes = changes, notes_changed = notes_changed, clamped = clamped}
end

-- scale velocities: multiply / set / compress(-toward-pivot). compress ratio in [0,1] is a
-- convex blend (never clamps); set is validated (never clamps); only multiply can clamp [1,127].
-- pivot -1 (compress) = rounded mean of the filtered originals (once, order-independent).
local function compute_scaled_velocities(notes, opts, filt, ctx)
    local matched = {}
    for _, n in ipairs(notes) do
        if note_in_filter(n, filt, ctx) then matched[#matched + 1] = n end
    end
    local pivot_used = opts.pivot
    if opts.mode == "compress" and opts.pivot == -1 then
        if #matched == 0 then
            pivot_used = -1
        else
            local sum = 0
            for _, n in ipairs(matched) do sum = sum + n.vel end
            pivot_used = math.floor(sum / #matched + 0.5)
        end
    end
    local out, notes_changed, clamped = {}, 0, 0
    for _, n in ipairs(matched) do
        local raw
        if opts.mode == "multiply" then
            raw = n.vel * opts.ratio
        elseif opts.mode == "set" then
            raw = opts.value
        else
            raw = pivot_used + (n.vel - pivot_used) * opts.ratio
        end
        local rounded = math.floor(raw + 0.5)
        local final = math.max(1, math.min(127, rounded))
        if final ~= rounded then clamped = clamped + 1 end
        local changed = final ~= n.vel
        if changed then notes_changed = notes_changed + 1 end
        out[#out + 1] = {index = n.index, new_vel = final, changed = changed}
    end
    return out, {notes_changed = notes_changed, clamped = clamped, pivot_used = pivot_used}
end

-- strum: group eligible notes into chords by onset (within chord_window_ppq), then stagger each
-- chord's onsets over spread_ppq (up = lowest first, down = highest first). Whole-note shift; length
-- preserved. D9 (invents no pitches). Only delays -> past-item-end counted (never before-start).
local function strum_notes_pure(notes, opts, filt, ctx)
    local elig = {}
    for _, n in ipairs(notes) do
        if note_in_filter(n, filt, ctx) then elig[#elig + 1] = n end
    end
    table.sort(elig, function(a, b)
        if a.startppq ~= b.startppq then return a.startppq < b.startppq end
        return a.index < b.index
    end)
    local changes, notes_changed, out_of_bounds = {}, 0, 0
    local i = 1
    while i <= #elig do
        local anchor = elig[i].startppq
        local group, j = {}, i
        while j <= #elig and (elig[j].startppq - anchor) <= opts.chord_window_ppq do
            group[#group + 1] = elig[j]; j = j + 1
        end
        if #group >= 2 and opts.spread_ppq > 0 then
            table.sort(group, function(a, b)
                if a.pitch ~= b.pitch then return a.pitch < b.pitch end
                if a.chan ~= b.chan then return a.chan < b.chan end
                return a.index < b.index
            end)
            if opts.direction == "down" then
                local rev = {}
                for k = #group, 1, -1 do rev[#rev + 1] = group[k] end
                group = rev
            end
            local step = opts.spread_ppq / (#group - 1)
            for k, n in ipairs(group) do
                local ns = math.floor(anchor + (k - 1) * step + 0.5)
                local ne = ns + (n.endppq - n.startppq)
                if ns ~= n.startppq then
                    changes[#changes + 1] = {index = n.index, new_start = ns, new_end = ne}
                    notes_changed = notes_changed + 1
                end
                if ns < ctx.item_start_ppq or ne > ctx.item_end_ppq then
                    out_of_bounds = out_of_bounds + 1
                end
            end
        end
        i = j
    end
    return {changes = changes, notes_changed = notes_changed, out_of_bounds = out_of_bounds}
end

-- snap-to-scale seams -----------------------------------------------------
-- Named scales as intervals-from-root in semitones. A custom interval list arrives in this
-- same shape, so named and custom modes take one identical code path.
local MODE_INTERVALS = {
    major            = {0, 2, 4, 5, 7, 9, 11},
    minor            = {0, 2, 3, 5, 7, 8, 10},
    harmonic_minor   = {0, 2, 3, 5, 7, 8, 11},
    melodic_minor    = {0, 2, 3, 5, 7, 9, 11},
    dorian           = {0, 2, 3, 5, 7, 9, 10},
    phrygian         = {0, 1, 3, 5, 7, 8, 10},
    lydian           = {0, 2, 4, 6, 7, 9, 11},
    mixolydian       = {0, 2, 4, 5, 7, 9, 10},
    locrian          = {0, 1, 3, 5, 6, 8, 10},
    major_pentatonic = {0, 2, 4, 7, 9},
    minor_pentatonic = {0, 3, 5, 7, 10},
    blues            = {0, 3, 5, 6, 7, 10},
    whole_tone       = {0, 2, 4, 6, 8, 10},
    chromatic        = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11},
}
MODE_INTERVALS.ionian = MODE_INTERVALS.major
MODE_INTERVALS.aeolian = MODE_INTERVALS.minor
MODE_INTERVALS.natural_minor = MODE_INTERVALS.minor

-- The scale as a pitch-class set (semantically REAPER's (root, 12-bit mask), held as a plain
-- set so the seam stays Lua-version-agnostic — no bitwise ops, which the golden-test runtime
-- may not have). Nothing is sent to MIDI_SetScale: snap has no highlight side effect.
local function scale_pitch_classes(root, intervals)
    local pcs = {}
    for _, i in ipairs(intervals) do pcs[(root + i) % 12] = true end
    return pcs
end

-- mode arg -> interval list. A custom list rides through as-is; a name resolves via
-- MODE_INTERVALS (case-insensitive). nil = unknown name; the handler turns that into an error.
local function resolve_mode_intervals(mode)
    if type(mode) == "table" then return mode end
    return MODE_INTERVALS[tostring(mode):lower()]
end

-- Nearest in-scale pitch from p searching in dir (1 = up, -1 = down), or nil when the closest
-- in-scale pitch class lands outside MIDI 0-127 — every candidate beyond it is further out, so
-- there is no legal target this way (D3 skip; no cross-direction fallback). A non-empty scale
-- always has a member within 11 semitones of an off-scale pitch, so the bounded loop suffices.
local function nearest_in_scale(p, scale_pcs, dir)
    for d = 1, 11 do
        local t = p + dir * d
        if scale_pcs[t % 12] then
            if t >= 0 and t <= 127 then return t end
            return nil
        end
    end
    return nil
end

-- snap: pitch-only, count-preserving. Each off-scale filtered note moves to the nearest
-- in-scale pitch (up / down / nearest). `nearest` breaks a tie TOWARD the filtered mean (D4:
-- above the mean -> down, below -> up, exactly on it -> down). No legal target -> skip (D3).
-- In-scale notes are untouched; same-pitch collisions are left to remove_overlapping (D6).
local function snap_notes_to_scale_pure(notes, filt, ctx, scale_pcs, direction)
    local matched = {}
    for _, n in ipairs(notes) do
        if note_in_filter(n, filt, ctx) then matched[#matched + 1] = n end
    end
    -- mean of the ORIGINAL pitches of the WHOLE filtered subset, once (order-independent)
    local mean = 0
    if #matched > 0 then
        local sum = 0
        for _, n in ipairs(matched) do sum = sum + n.pitch end
        mean = sum / #matched
    end
    local changes, notes_changed, skipped = {}, 0, 0
    for _, n in ipairs(matched) do
        if not scale_pcs[n.pitch % 12] then
            local up_t = nearest_in_scale(n.pitch, scale_pcs, 1)
            local down_t = nearest_in_scale(n.pitch, scale_pcs, -1)
            local target
            if direction == "up" then
                target = up_t
            elseif direction == "down" then
                target = down_t
            elseif up_t and down_t then
                local du, dd = up_t - n.pitch, n.pitch - down_t
                if du < dd then
                    target = up_t
                elseif dd < du then
                    target = down_t
                else
                    target = (n.pitch < mean) and up_t or down_t   -- tie -> toward the mean [D4]
                end
            else
                target = up_t or down_t                            -- nearest, only one legal side
            end
            if target then                                         -- always differs from n.pitch
                changes[#changes + 1] = {index = n.index, new_pitch = target}
                notes_changed = notes_changed + 1
            else
                skipped = skipped + 1
            end
        end
    end
    return {changes = changes, notes_changed = notes_changed, skipped = skipped}
end

-- quantize: snap targeted onsets to the PROJECT bar/beat grid [D11] — origin project QN 0,
-- spacing `grid` QN. Deliberately NOT item-relative: a producer's onsets land on project bars,
-- while the value filter and the returned beats stay item-anchored. All math is in QN, so it is
-- tempo-safe (no seconds, no hardcoded PPQ); the handler hands each note its project `qn` and
-- `len_qn`, membership still runs on PPQ via note_in_filter.
-- Swing [D5] delays ODD grid cells only (cell parity from the STRAIGHT grid, MPC-style).
-- [D10] a note snapped before the item start is clamped to it (REAPER refuses anything earlier)
-- and counted; a note pushed past the item end is allowed as-is and counted. Length preserved.
local function quantize_notes(notes, grid, strength, swing, filt, ctx)
    local changes, notes_changed, out_of_bounds = {}, 0, 0
    for _, n in ipairs(notes) do
        if note_in_filter(n, filt, ctx) then
            local k = math.floor(n.qn / grid + 0.5)          -- nearest straight cell (k<0 before QN 0)
            local swing_delay = (k % 2 == 1) and (swing * grid / 3) or 0
            local target = k * grid + swing_delay
            local new_qn = n.qn + strength * (target - n.qn)  -- strength blend, in QN
            local oob, at_item_start = false, false
            if new_qn < ctx.item_start_qn then
                new_qn = ctx.item_start_qn
                oob, at_item_start = true, true
            end
            local new_end_qn = new_qn + n.len_qn              -- length preserved in QN
            local moved = new_qn ~= n.qn
            if moved and new_end_qn > ctx.item_end_qn then oob = true end
            if moved then
                changes[#changes + 1] = {index = n.index, new_qn = new_qn,
                                         new_end_qn = new_end_qn, at_item_start = at_item_start}
                notes_changed = notes_changed + 1
            end
            if oob then out_of_bounds = out_of_bounds + 1 end
        end
    end
    return {changes = changes, notes_changed = notes_changed, out_of_bounds = out_of_bounds}
end

-- stretch: scale each targeted note as a rigid unit about ONE fixed pivot — onset-offset AND
-- length scale by `factor`. Pivot is `pivot_ppq` when given, else the earliest onset among the
-- TARGETED notes (fixed once, so the group scales coherently). Pure PPQ, so tempo-independent;
-- only the caller's beat->PPQ conversion of pivot/window touches ppq_per_qn.
-- [D10] past item end: allowed as-is + counted. Before item start: REAPER refuses it, so the
-- start clamps to item_start_ppq while the scaled end STAYS PUT — the note comes out shorter
-- (every end stays faithful to the scaling). Order is
-- clamp-then-floor: a clamp can shorten a note toward zero, and a note whose whole scaled span
-- lands before the item start would otherwise end up with new_end < new_start, so the 1-tick
-- min length runs last and turns that into a legal 1-tick note at the item start.
-- out_of_bounds counts the RAW scaled position — where the scaling put the note, not where it
-- was legalized to.
local function stretch_notes(notes, factor, pivot_ppq, filt, ctx)
    local targeted = {}
    for _, n in ipairs(notes) do
        if note_in_filter(n, filt, ctx) then targeted[#targeted + 1] = n end
    end
    local pivot = pivot_ppq
    if not pivot then
        for _, n in ipairs(targeted) do
            if not pivot or n.startppq < pivot then pivot = n.startppq end
        end
    end
    local changes, notes_changed, out_of_bounds = {}, 0, 0
    if pivot then
        for _, n in ipairs(targeted) do
            local raw_s = math.floor(pivot + (n.startppq - pivot) * factor + 0.5)
            local raw_e = math.floor(pivot + (n.endppq - pivot) * factor + 0.5)
            if raw_s < ctx.item_start_ppq or raw_e > ctx.item_end_ppq then   -- judged on RAW
                out_of_bounds = out_of_bounds + 1
            end
            local ns = raw_s
            if ns < ctx.item_start_ppq then ns = ctx.item_start_ppq end      -- clamp first...
            local ne = raw_e                                                 -- scaled end stays put
            if ne < ns + 1 then ne = ns + 1 end                              -- ...then floor length
            if ns ~= n.startppq or ne ~= n.endppq then
                changes[#changes + 1] = {index = n.index, new_start = ns, new_end = ne}
                notes_changed = notes_changed + 1
            end
        end
    end
    return {changes = changes, notes_changed = notes_changed, out_of_bounds = out_of_bounds}
end

-- legato: close the gaps in a line. ONLY ends move, never starts — so unlike the other timing
-- transforms there is no before-item-start case to clamp; only past-item-end, which D10 allows.
--   connect (extend-only): each targeted note's end runs forward to the next relevant onset.
--     `chordal` takes the next DISTINCT onset among the targeted set (so a chord's notes all
--     extend to the next chord together); `per_pitch` takes the next onset of the same
--     (channel, pitch), which keeps interleaved voices independent.
--     A note that already reaches or overruns its next onset (gap <= 0) is left ALONE — legato
--     never trims, and the overlap is remove_overlapping's job (D6). A gap wider than
--     max_gap_ppq is a rest the player meant: left alone and counted in gaps_preserved.
--     The last note (no next onset) is left alone.
--   fixed: every targeted note's length is set to length_ppq, last one included; voice,
--     max_gap and the extend-only rule do not apply.
-- Anchors come from the TARGETED set only, so a targeted note may extend straight through an
-- untargeted one.
local function legato_pure(notes, opts, filt, ctx)
    local targeted = {}
    for _, n in ipairs(notes) do
        if note_in_filter(n, filt, ctx) then targeted[#targeted + 1] = n end
    end
    local changes, notes_changed, gaps_preserved, out_of_bounds = {}, 0, 0, 0
    for _, n in ipairs(targeted) do
        local new_end
        if opts.mode == "fixed" then
            new_end = n.startppq + opts.length_ppq
        else
            local nxt
            for _, m in ipairs(targeted) do
                -- strictly later onsets only, so chord-mates never anchor each other
                if m.startppq > n.startppq
                   and (opts.voice ~= "per_pitch" or (m.pitch == n.pitch and m.chan == n.chan))
                   and (not nxt or m.startppq < nxt) then
                    nxt = m.startppq
                end
            end
            if nxt then
                local gap = nxt - n.endppq
                if gap > 0 then                          -- gap <= 0: already reaches -> never trim
                    if gap <= opts.max_gap_ppq then      -- inclusive: a gap exactly at the ceiling closes
                        new_end = nxt
                    else
                        gaps_preserved = gaps_preserved + 1
                    end
                end
            end
        end
        if new_end and new_end ~= n.endppq then
            changes[#changes + 1] = {index = n.index, new_end = new_end}
            notes_changed = notes_changed + 1
            if new_end > ctx.item_end_ppq then out_of_bounds = out_of_bounds + 1 end
        end
    end
    return {changes = changes, notes_changed = notes_changed,
            gaps_preserved = gaps_preserved, out_of_bounds = out_of_bounds}
end

-- humanize: apply PRE-DRAWN per-note offsets. The bridge rolls no dice (D8) — Python owns the
-- seeded RNG, so a run is reproducible. Offsets are keyed by ABSOLUTE note index (0-based here,
-- so 1-based in the Lua arrays), which is why filtered-out notes still consume a draw upstream:
-- the seed -> note mapping must not shift when the filter changes.
-- Start AND end move by the same delta, so length is preserved. That is precisely the bug in
-- the orphan Step 0 deleted: it clamped the start and left the end, silently restretching notes.
-- [D10] past item end: allowed as-is + counted. Before item start: REAPER refuses it, so clamp
-- to item_start_ppq (length still preserved) + count. Clamping is counted even when the note
-- ends up where it began (a note already at the item start with a negative draw), because the
-- transform did try to put it outside. A past-end note is only counted if this run moved it.
-- Velocity clamps to [1,127] — floor 1, never 0 (a humanized note must not go silent).
local function humanize_midi_notes_pure(notes, filt, ctx, toff_ppq, voff)
    local out, notes_changed, clamped, out_of_bounds = {}, 0, 0, 0
    for _, n in ipairs(notes) do
        if note_in_filter(n, filt, ctx) then
            local dt = toff_ppq[n.index + 1] or 0
            local vo = voff[n.index + 1] or 0
            local oob = false
            local ns = n.startppq + dt
            if ns < ctx.item_start_ppq then
                ns = ctx.item_start_ppq
                oob = true
            end
            local ne = ns + (n.endppq - n.startppq)            -- length preserved
            if dt ~= 0 and ne > ctx.item_end_ppq then oob = true end
            local timing_changed = ns ~= n.startppq
            local raw_vel = math.floor(n.vel + vo + 0.5)
            local nv = math.max(1, math.min(127, raw_vel))
            if nv ~= raw_vel then clamped = clamped + 1 end
            local vel_changed = nv ~= n.vel
            if timing_changed or vel_changed then
                notes_changed = notes_changed + 1
                out[#out + 1] = {index = n.index, timing_changed = timing_changed,
                                 vel_changed = vel_changed,
                                 new_start = ns, new_end = ne, new_vel = nv}
            end
            if oob then out_of_bounds = out_of_bounds + 1 end
        end
    end
    return out, {notes_changed = notes_changed, clamped = clamped,
                 skipped = 0, out_of_bounds = out_of_bounds}
end

-- remove_overlapping: the family's only COUNT-CHANGING tool — the only one that can destroy
-- musical content rather than move it, so the rules are deliberately conservative.
-- Two notes overlap only if they share a pitch AND a channel AND their spans strictly
-- intersect. Half-open: A.end == B.start is ABUTTING, not overlapping, which is what makes a
-- trim run idempotent. A chord (same onset, different pitch) is never an overlap; neither is
-- the same pitch on two channels.
-- `notes` here is ALREADY scoped by the caller's filter: an out-of-scope note is invisible —
-- never edited, never deleted, and never a partner that could cause someone else's deletion.
--   dedupe (both modes): notes sharing an onset collapse to one — highest velocity, tie to the
--     longest, tie to the lowest index. Runs first because trimming to a same-onset neighbor
--     would otherwise produce a zero-length note.
--   trim: each note's end pulls back to the next onset (one pass, off ORIGINAL onsets). If that
--     would leave it shorter than min_length_ppq it is removed instead — counted as deduped,
--     not trimmed, since nothing was left to trim.
--   delete: a greedy sweep drops the loser of each overlap (lower velocity, tie to the shorter,
--     tie to the higher index); the survivor's timing is never touched.
-- Returns edits sorted by index and removals sorted DESCENDING: MIDI_DeleteNote shifts every
-- higher index down, so deleting ascending would silently delete the wrong notes.
local function remove_overlaps_pure(notes, opts)
    local groups, order = {}, {}
    for _, n in ipairs(notes) do
        local key = n.pitch .. ":" .. n.chan
        if not groups[key] then groups[key] = {}; order[#order + 1] = key end
        local g = groups[key]
        g[#g + 1] = n
    end
    table.sort(order)                      -- pairs() order is undefined; keep output stable
    local edits, removals = {}, {}
    local trimmed, deduped, deleted = 0, 0, 0
    -- true when `a` should survive against `b`: higher velocity, then longer, then lower index
    local function beats(a, b)
        if a.vel ~= b.vel then return a.vel > b.vel end
        local la, lb = a.endppq - a.startppq, b.endppq - b.startppq
        if la ~= lb then return la > lb end
        return a.index < b.index
    end
    for _, key in ipairs(order) do
        local g = groups[key]
        table.sort(g, function(a, b)
            if a.startppq ~= b.startppq then return a.startppq < b.startppq end
            return a.index < b.index
        end)
        -- (1) dedupe: collapse each identical-onset run to its best note
        local kept = {}
        local i = 1
        while i <= #g do
            local j = i
            while j < #g and g[j + 1].startppq == g[i].startppq do j = j + 1 end
            local best = g[i]
            for k = i + 1, j do
                if beats(g[k], best) then best = g[k] end
            end
            for k = i, j do
                if g[k] ~= best then
                    removals[#removals + 1] = g[k].index
                    deduped = deduped + 1
                end
            end
            kept[#kept + 1] = best
            i = j + 1
        end
        if opts.mode == "trim" then
            -- (2a) pull each end back to the next onset; min_length_ppq 0 disables the floor
            -- naturally (a strict overlap always leaves a positive length)
            for k = 1, #kept - 1 do
                local a, b = kept[k], kept[k + 1]
                if a.endppq > b.startppq then
                    if (b.startppq - a.startppq) < opts.min_length_ppq then
                        removals[#removals + 1] = a.index
                        deduped = deduped + 1
                    else
                        edits[#edits + 1] = {index = a.index, new_end = b.startppq}
                        trimmed = trimmed + 1
                    end
                end
            end
        else
            -- (2b) greedy sweep: the loser of each overlap goes, the survivor is left alone
            local active
            for k = 1, #kept do
                local n = kept[k]
                if active and active.endppq > n.startppq then
                    local winner = beats(active, n) and active or n
                    local loser = (winner == active) and n or active
                    removals[#removals + 1] = loser.index
                    deleted = deleted + 1
                    active = winner
                else
                    active = n
                end
            end
        end
    end
    table.sort(edits, function(a, b) return a.index < b.index end)
    table.sort(removals, function(a, b) return a > b end)   -- DESCENDING; see note above
    return {edits = edits, removals = removals,
            trimmed = trimmed, deduped = deduped, deleted = deleted}
end
local function select_notes_pure(notes, filt, ctx, selected, exclusive)
    local changes = {}
    for _, n in ipairs(notes) do
        local want
        if note_in_filter(n, filt, ctx) then
            want = selected
        elseif selected and exclusive then
            want = false
        else
            want = n.selected
        end
        if want ~= n.selected then
            changes[#changes + 1] = {index = n.index, selected = want}
        end
    end
    return {changes = changes, notes_changed = #changes}
end

-- === MIDI_PURE_END ===

-- Impure helpers (need reaper.*): read notes, derive ctx, build the response note list.
local function midi_read_notes(take)
    local _, count = reaper.MIDI_CountEvts(take)
    local out = {}
    for n = 0, count - 1 do
        local ok, sel, mut, sppq, eppq, chan, pitch, vel = reaper.MIDI_GetNote(take, n)
        if ok then
            out[#out + 1] = {index = n, startppq = sppq, endppq = eppq,
                             chan = chan, pitch = pitch, vel = vel, selected = sel, muted = mut}
        end
    end
    return out
end

-- ctx for filter/timing math; ppq_per_qn is a fixed property of the take (tempo-map-safe).
local function midi_ctx(take, item)
    local ppq_per_qn = reaper.MIDI_GetPPQPosFromProjQN(take, 1) - reaper.MIDI_GetPPQPosFromProjQN(take, 0)
    local item_pos = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
    local item_len = reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
    local start_ppq = reaper.MIDI_GetPPQPosFromProjTime(take, item_pos)
    local end_ppq = reaper.MIDI_GetPPQPosFromProjTime(take, item_pos + item_len)
    return {
        ppq_per_qn = ppq_per_qn,
        item_start_ppq = start_ppq,
        item_end_ppq = end_ppq,
        -- QN bounds for the QN-native transforms (quantize): comparing in QN keeps the
        -- item-edge tests on the same tempo-safe axis the grid math runs on.
        item_start_qn = reaper.MIDI_GetProjQNFromPPQPos(take, start_ppq),
        item_end_qn = reaper.MIDI_GetProjQNFromPPQPos(take, end_ppq),
    }
end

-- The ONE shared response note-dict builder (contract [H]): seconds for back-compat +
-- item-relative start_beat/end_beat (tempo-safe) so output feeds the beat filter exactly.
local function midi_note_list(take, item)
    local item_pos = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
    local item_start_qn = reaper.MIDI_GetProjQNFromPPQPos(take, reaper.MIDI_GetPPQPosFromProjTime(take, item_pos))
    local _, count = reaper.MIDI_CountEvts(take)
    local notes = as_array({})
    for n = 0, count - 1 do
        local ok, sel, mut, sppq, eppq, chan, pitch, vel = reaper.MIDI_GetNote(take, n)
        if ok then
            notes[#notes + 1] = {
                index = n, pitch = pitch, velocity = vel, channel = chan,
                selected = sel, muted = mut,
                start_time = reaper.MIDI_GetProjTimeFromPPQPos(take, sppq),
                end_time = reaper.MIDI_GetProjTimeFromPPQPos(take, eppq),
                start_beat = reaper.MIDI_GetProjQNFromPPQPos(take, sppq) - item_start_qn,
                end_beat = reaper.MIDI_GetProjQNFromPPQPos(take, eppq) - item_start_qn,
            }
        end
    end
    return notes, count
end

-- Expose the pure seams for headless golden tests.
_G.__MIDI_TEST = {note_in_filter = note_in_filter, transpose_notes_pure = transpose_notes_pure,
                  nudge_notes_pure = nudge_notes_pure, filter_selected = filter_selected,
                  compute_note_span = compute_note_span, beats_to_take_ppq = beats_to_take_ppq,
                  len_beats_to_ppq = len_beats_to_ppq, note_out_of_bounds = note_out_of_bounds,
                  valid_pitch = valid_pitch, valid_channel = valid_channel, valid_length = valid_length,
                  midi_ramp_velocities = midi_ramp_velocities,
                  compute_scaled_velocities = compute_scaled_velocities, strum_notes_pure = strum_notes_pure,
                  scale_pitch_classes = scale_pitch_classes, resolve_mode_intervals = resolve_mode_intervals,
                  nearest_in_scale = nearest_in_scale, snap_notes_to_scale_pure = snap_notes_to_scale_pure,
                  quantize_notes = quantize_notes, stretch_notes = stretch_notes,
                  legato_pure = legato_pure, humanize_midi_notes_pure = humanize_midi_notes_pure,
                  remove_overlaps_pure = remove_overlaps_pure}
-- ========================================================================

-- Render speed

local slow_render_speed
do
    local RENDER_SPEEDS = {[1] = "offline, limited", [2] = "online, real time", [4] = "offline, limited"}

    function slow_render_speed()
        local known, speed = false, nil
        if reaper.get_config_var_string then known, speed = reaper.get_config_var_string("projrenderlimit") end
        return known and RENDER_SPEEDS[tonumber(speed)] or nil
    end
end

local function first_sound_s(gain_to, length, threshold)
    local step = 0.001
    local lo, hi = 0, step
    while hi < length do
        local g = gain_to(threshold, lo, hi)
        if not g then return nil end
        if g < 1 then break end
        lo, hi = hi, hi * 2
    end
    hi = math.min(hi, length)
    while hi - lo > step do
        local mid = (lo + hi) / 2
        local g = gain_to(threshold, lo, mid)
        if not g then return nil end
        if g < 1 then hi = mid else lo = mid end
    end
    return math.floor(lo * 1000 + 0.5) / 1000
end

local function rendered_file_peak(p, threshold)
    if not (reaper.PCM_Source_CreateFromFile and reaper.CalculateNormalization and reaper.PCM_Source_Destroy) then
        return nil
    end
    local src = reaper.PCM_Source_CreateFromFile(p)
    if not src then return nil end
    local function usable(x) return type(x) == "number" and x == x and x > 0 and x < math.huge end
    local function gain_to(target, s, e)
        local ok, g = pcall(reaper.CalculateNormalization, src, 2, target, s, e)
        if ok and usable(g) then return g end
    end
    local result
    local gain = gain_to(0, 0, 0)
    if gain and math.abs(gain - 1) < 0.01 then
        local lower = gain_to(-6, 0, 0)
        if not lower then
            gain = nil
        elseif lower > gain * 0.75 then
            result = {silent = true}
        end
    end
    if gain and not result then
        local peak = -20 * math.log(gain, 10)
        result = {silent = false, peak_dbfs = math.floor(peak * 100 + 0.5) / 100}
        if threshold and peak <= threshold then
            result.sound_starts_s = math.huge
        elseif threshold and reaper.GetMediaSourceLength then
            local length = reaper.GetMediaSourceLength(src)
            if usable(length) then result.sound_starts_s = first_sound_s(gain_to, length, threshold) end
        end
    elseif result and threshold then
        result.sound_starts_s = math.huge
    end
    reaper.PCM_Source_Destroy(src)
    return result
end

-- Render the master mix via "render using last settings", leaving the project's
-- render settings exactly as they were found. Extracted from the dispatcher so the
-- lupa suite can pin its exit paths; the wire name and arguments are unchanged.
local function RenderProject(path, start_t, end_t, tail, overwrite, skip_postprocessing, sound_threshold, mp3_format)
    local dir = path:match("^(.*)[/\\]") or ""
    local file = path:match("[^/\\]+$") or path
    local base = file:gsub("%.[A-Za-z0-9]+$", "")
    local ext = file:match("%.([A-Za-z0-9]+)$")

    local function target_size(p)
        local f = io.open(p, "rb")
        if not f then return nil end
        local size = f:seek("end")
        f:close()
        return size
    end
    local function target_exists(p)
        return target_size(p) ~= nil
    end

    local prev_file     = select(2, reaper.GetSetProjectInfo_String(0, "RENDER_FILE", "", false)) or ""
    local prev_pattern  = select(2, reaper.GetSetProjectInfo_String(0, "RENDER_PATTERN", "", false)) or ""
    local prev_format   = select(2, reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT", "", false)) or ""
    local prev_format2  = select(2, reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT2", "", false)) or ""
    local prev_settings = reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", 0, false)
    local prev_bounds   = reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", 0, false)
    local prev_start    = reaper.GetSetProjectInfo(0, "RENDER_STARTPOS", 0, false)
    local prev_end      = reaper.GetSetProjectInfo(0, "RENDER_ENDPOS", 0, false)
    local prev_delay    = reaper.GetSetProjectInfo(0, "RENDER_DELAY", 0, false)
    local prev_post     = reaper.GetSetProjectInfo(0, "RENDER_NORMALIZE", 0, false)
    local prev_addtoproj = reaper.GetSetProjectInfo(0, "RENDER_ADDTOPROJ", 0, false)
    local function restore_render_settings()
        reaper.GetSetProjectInfo(0, "RENDER_ADDTOPROJ", prev_addtoproj, true)
        reaper.GetSetProjectInfo_String(0, "RENDER_FILE", prev_file, true)
        reaper.GetSetProjectInfo_String(0, "RENDER_PATTERN", prev_pattern, true)
        reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT", prev_format, true)
        reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT2", prev_format2, true)
        reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", prev_settings, true)
        reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", prev_bounds, true)
        reaper.GetSetProjectInfo(0, "RENDER_STARTPOS", prev_start, true)
        reaper.GetSetProjectInfo(0, "RENDER_ENDPOS", prev_end, true)
        reaper.GetSetProjectInfo(0, "RENDER_DELAY", prev_delay, true)
        reaper.GetSetProjectInfo(0, "RENDER_NORMALIZE", prev_post, true)
    end

    local post_flags = math.floor(prev_post or 0)
    local post_off = 4 << 16
    local processing = {}
    if skip_postprocessing then
        reaper.GetSetProjectInfo(0, "RENDER_NORMALIZE", post_flags | post_off, true)
    elseif post_flags & post_off == 0 then
        local function value(key)
            return reaper.GetSetProjectInfo(0, key, 0, false)
        end
        local function db(gain)
            if not gain or gain <= 0 then return nil end
            return math.floor(2000 * math.log(gain, 10) + 0.5) / 100
        end
        if post_flags & 1 ~= 0 then
            local modes = {[0] = "LUFS-I", [2] = "RMS", [4] = "peak", [6] = "true peak",
                           [8] = "LUFS-M max", [10] = "LUFS-S max"}
            local when = "always"
            if post_flags & (256 | 2048) == 256 then
                when = "only if too loud"
            elseif post_flags & (256 | 2048) == 2048 then
                when = "only if too quiet"
            end
            processing.normalize = {mode = modes[post_flags & 14],
                                    target_db = db(value("RENDER_NORMALIZE_TARGET")), when = when}
        end
        if post_flags & 64 ~= 0 then
            processing.limit = {ceiling_db = db(value("RENDER_BRICKWALL")),
                                true_peak = post_flags & 128 ~= 0}
        end
        if post_flags & 512 ~= 0 then processing.fade_in_s = value("RENDER_FADEIN") end
        if post_flags & 1024 ~= 0 then processing.fade_out_s = value("RENDER_FADEOUT") end
        if post_flags & 16384 ~= 0 then processing.trim_start_below_db = db(value("RENDER_TRIMSTART")) end
        if post_flags & 32768 ~= 0 then processing.trim_end_below_db = db(value("RENDER_TRIMEND")) end
        if post_flags & (1 << 16) ~= 0 then processing.pad_start_s = value("RENDER_PADSTART") end
        if post_flags & (2 << 16) ~= 0 then processing.pad_end_s = value("RENDER_PADEND") end
    end

    reaper.GetSetProjectInfo_String(0, "RENDER_FILE", dir, true)
    reaper.GetSetProjectInfo_String(0, "RENDER_PATTERN", base, true)
    local kind = ext and ext:lower()
    if kind == "wav" or kind == "mp3" then
        local format = "evaw"
        if kind == "mp3" then
            local MP3_BASE64 = "bDNwb"
            format = mp3_format or "l3pm"
            if prev_format2:sub(1, #MP3_BASE64) == MP3_BASE64 then format = prev_format2 end
            if prev_format:sub(1, #MP3_BASE64) == MP3_BASE64 then format = prev_format end
        end
        reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT", format, true)
        reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT2", "", true)
    end
    -- master mix, source = master
    local users_render_options = 256 | 512 | 1024 | 2048
    reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", math.floor(prev_settings or 0) & users_render_options, true)
    local add_to_project, skip_silent = 1, 2
    reaper.GetSetProjectInfo(0, "RENDER_ADDTOPROJ", math.floor(prev_addtoproj or 0) & ~(add_to_project | skip_silent), true)
    if start_t >= 0 and end_t > start_t then
        reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", 0, true) -- custom bounds
        reaper.GetSetProjectInfo(0, "RENDER_STARTPOS", start_t, true)
        reaper.GetSetProjectInfo(0, "RENDER_ENDPOS", end_t + tail, true)
    elseif tail > 0 then
        local proj_len = reaper.GetProjectLength(0)
        reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", 0, true)
        reaper.GetSetProjectInfo(0, "RENDER_STARTPOS", 0, true)
        reaper.GetSetProjectInfo(0, "RENDER_ENDPOS", proj_len + tail, true)
    else
        reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", 1, true) -- entire project
    end

    -- Read back REAPER's own computed output target(s). Must happen inside the
    -- mutated window: RENDER_TARGETS is derived from the settings written above.
    local _, targets = reaper.GetSetProjectInfo_String(0, "RENDER_TARGETS", "", false)
    local expected = {}
    if targets and targets ~= "" then
        -- RENDER_TARGETS joins multiple outputs with ";", but ";" is also a legal
        -- filename character, and a master-mix render has exactly one target. Trust
        -- the split only when the unsplit string does not name a real file.
        if not targets:find(";", 1, true) or target_exists(targets) then
            expected[1] = targets
        else
            for t in string.gmatch(targets, "[^;]+") do expected[#expected + 1] = t end
        end
    else
        expected[1] = path
    end

    -- Existing-target handling is part of the tool contract (overwrite arg). We
    -- never delete files unless the caller asked, because REAPER's behavior on
    -- existing files (prompt vs auto-increment) is a user preference we cannot
    -- assume.
    local existing = {}
    for _, t in ipairs(expected) do
        if target_exists(t) then existing[#existing + 1] = t end
    end
    if #existing > 0 and not overwrite then
        restore_render_settings()
        return {ok = false, error = "Render target already exists: "
            .. table.concat(existing, "; ")
            .. ". Pass overwrite=true to replace it, or render to a "
            .. "different path. (Rendering onto an existing file may "
            .. "otherwise pop REAPER's overwrite prompt, which blocks "
            .. "unattended rendering.)"}
    end
    if #existing > 0 then
        for _, t in ipairs(existing) do
            os.remove(t)
            if target_exists(t) then
                -- A locked target (open in another app) survives os.remove. Rendering
                -- over it would pop REAPER's modal overwrite prompt, block the defer
                -- loop, and then report the stale file as fresh output. Refuse instead.
                restore_render_settings()
                return {ok = false, error = "Could not delete existing render target"
                    .. " (file in use by another program?): " .. t}
            end
        end
    end

    -- 42230 = render using last settings, auto-close render dialog.
    -- (41824 opens the dialog on projects that have never rendered.)
    -- pcall so the restore runs even when the render throws. Do NOT unwind with
    -- error(): the per-request handler flattens that into a generic "Bridge
    -- error" and this structured response is lost.
    bring_media_online()
    local missing_files = missing_media()
    local render_ok, render_err = pcall(reaper.Main_OnCommand, 42230, 0)
    restore_render_settings()
    if not render_ok then
        return {ok = false, error = "Render failed: " .. tostring(render_err)}
    end

    -- Main_OnCommand signals failure by doing nothing, so the only honest
    -- success check is the output itself. By this point a render that did not run
    -- has already deleted the caller's previous file when overwrite=true was
    -- passed; say so rather than reporting success for a file that is gone.
    local missing = {}
    for _, t in ipairs(expected) do
        -- REAPER creates the target at zero bytes the moment a render starts, so a
        -- zero-length file is a render that began and died, not output. (A nonzero
        -- truncated file from a mid-render cancel is not detectable from here.)
        local size = target_size(t)
        if not size or size == 0 then missing[#missing + 1] = t end
    end
    if #missing > 0 and #expected > 1 and (target_size(targets) or 0) > 0 then
        -- The fragments were a mis-split single filename containing ";" after all:
        -- the unsplit string is a real, non-empty file. The render succeeded.
        missing = {}
    end
    if #missing > 0 then
        local msg = "Render produced no output at: " .. table.concat(missing, "; ")
            .. ". The render command ran but the expected file never appeared."
        if #existing > 0 then
            msg = msg .. " The previously existing target was deleted (overwrite=true) before the render started."
        end
        return {ok = false, error = msg}
    end

    -- The targets existing is not the same as the caller's file existing. The format
    -- is forced only for .wav (above), so for any other extension REAPER renders in
    -- the project's configured format and writes its own filename. Every target can
    -- then be present while the path the caller asked for was never written, and
    -- returning ok for that path is a wrong answer about a file that is not there.
    if (target_size(path) or 0) == 0 then
        return {ok = false, error = "Render wrote " .. tostring(targets)
            .. ", not the requested " .. path
            .. ". Only .wav and .mp3 extensions set the render format; any other extension"
            .. " renders in the format the project is already configured for."
            .. " Ask for a .wav or .mp3 path, or set the project's render format to match."}
    end

    local result = {ok = true, ret = true, output = path, targets = targets, processing = processing,
                    missing_files = missing_files, render_speed = slow_render_speed()}
    local peak = rendered_file_peak(path, sound_threshold)
    if peak then
        result.silent = peak.silent
        result.peak_dbfs = peak.peak_dbfs
        result.sound_starts_s = peak.sound_starts_s
    end
    return result
end

-- Audio measurement

local ANALYZER_PROTOCOL = 2
local ANALYZER_GMEM = "TwelveTake_MCP_Analyzer"
local ANALYZER_BIN_BASE = 1024
local ANALYZER_BINS = 2049
local ANALYZER_FILES = {
    "TwelveTake/twelvetake_mcp_analyzer.jsfx",
    "TwelveTake REAPER MCP/TwelveTake/twelvetake_mcp_analyzer.jsfx",
}
local ANALYZER_HINT = "Install it with: twelvetake-reaper-mcp --install-bridge (ReaPack users: Extensions > ReaPack > Synchronize packages)"
local MEASURE_HELPER_NAME = "__twelvetake_measure__"
local OCTAVE_CENTERS = {31.5, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000}
local audible = {window_s = 0.1, default_db = -60, silent_dbfs = -144, block = 8192}

local function finite(x)
    return type(x) == "number" and x == x and x ~= math.huge and x ~= -math.huge
end

local function round_to(x, places)
    if not finite(x) then return nil end
    local m = 10 ^ places
    if x < 0 then return -math.floor(-x * m + 0.5) / m end
    return math.floor(x * m + 0.5) / m
end

local function db_power(x)
    if not finite(x) or x <= 0 then return nil end
    return 10 * math.log(x, 10)
end

local function db_amp(x)
    if not finite(x) or x <= 0 then return nil end
    return 20 * math.log(x, 10)
end

local function parse_duration(text)
    local total = 0
    for part in tostring(text):gmatch("[^:]+") do
        local v = tonumber(part)
        if not v then return nil end
        total = total * 60 + v
    end
    return total
end

local function parse_render_stats(text)
    local entries = {}
    local current
    for token in (tostring(text or "") .. ";"):gmatch("([^;]*);") do
        local key, value = token:match("^([A-Z]+):(.*)$")
        if key == "FILE" then
            current = {name = value}
            entries[#entries + 1] = current
        elseif current and key then
            value = value:match("^%s*(.-)%s*$")
            if key == "LENGTH" then
                current.length = parse_duration(value)
            else
                current[key] = tonumber(value)
            end
        elseif current and token ~= "" then
            current.name = current.name .. ";" .. token
        end
    end
    return entries
end

function audible.dry_run_stats(action)
    local skip_silent = 2
    local prev = reaper.GetSetProjectInfo(0, "RENDER_ADDTOPROJ", 0, false)
    local flags = math.floor(prev or 0)
    if flags & skip_silent ~= 0 then
        reaper.GetSetProjectInfo(0, "RENDER_ADDTOPROJ", flags & ~skip_silent, true)
    end
    local ok, ret, text = pcall(reaper.GetSetProjectInfo_String, 0, "RENDER_STATS", action, false)
    if flags & skip_silent ~= 0 then
        reaper.GetSetProjectInfo(0, "RENDER_ADDTOPROJ", prev, true)
    end
    if not ok then error(ret) end
    return text
end

local SILENT_RATIO = 1e-12

local function both_audible(a, b)
    return finite(a) and finite(b) and a > 0 and b > 0
        and math.min(a, b) >= SILENT_RATIO * math.max(a, b)
end

local function stereo_from_sums(sll, srr, slr)
    local out = {}
    if both_audible(sll, srr) then
        out.correlation = slr / math.sqrt(sll * srr)
        out.balance_db = db_power(sll / srr)
    elseif finite(sll) and finite(srr) and math.max(sll, srr) > 0 then
        out.only = sll > srr and "left" or "right"
    end
    local mid, side = sll + srr + 2 * slr, sll + srr - 2 * slr
    if finite(mid) and finite(side) and mid > 0 and side > 0 then
        out.side_to_mid_db = db_power(side / mid)
    end
    return out
end

local function spectrum_from_bins(pl, pr, cross, bins, frames, srate, n_fft, wsum2)
    if not (frames and frames >= 1 and srate and srate > 0 and n_fft and n_fft > 0 and wsum2 and wsum2 > 0) then
        return nil
    end
    local norm = 2 / (n_fft * wsum2 * frames)
    local bin_hz = srate / n_fft
    local bands = as_array({})
    local xs, ys = {}, {}
    for _, c in ipairs(OCTAVE_CENTERS) do
        local lo, hi = c / math.sqrt(2), c * math.sqrt(2)
        if lo < srate / 2 then
            local sum = 0
            for k = math.max(1, math.ceil(lo / bin_hz)), bins - 2 do
                local f = k * bin_hz
                if f >= hi then break end
                if f >= lo then sum = sum + (pl[k] + pr[k]) / 2 end
            end
            local level = db_power(2 * norm * sum)
            bands[#bands + 1] = {hz = c, dbfs = level and round_to(level, 1) or -math.huge}
            if level and c >= 63 and c <= 8000 then
                xs[#xs + 1] = math.log(c, 2)
                ys[#ys + 1] = level
            end
        end
    end
    local weighted, total, low_x, low_l, low_r = 0, 0, 0, 0, 0
    for k = 1, bins - 2 do
        local f = k * bin_hz
        local p = pl[k] + pr[k]
        if f >= 20 and f <= 20000 then
            weighted = weighted + f * p
            total = total + p
        end
        if f >= 20 and f < 150 then
            low_x = low_x + cross[k]
            low_l = low_l + pl[k]
            low_r = low_r + pr[k]
        end
    end
    local tilt
    if #xs >= 3 then
        local mx, my = 0, 0
        for i = 1, #xs do mx = mx + xs[i]; my = my + ys[i] end
        mx, my = mx / #xs, my / #xs
        local num, den = 0, 0
        for i = 1, #xs do
            num = num + (xs[i] - mx) * (ys[i] - my)
            den = den + (xs[i] - mx) ^ 2
        end
        if den > 0 then tilt = num / den end
    end
    return {
        bands = bands,
        centroid_hz = total > 0 and round_to(weighted / total, 0) or nil,
        tilt_db_per_octave = round_to(tilt, 2),
        low_correlation = both_audible(low_l, low_r) and round_to(low_x / math.sqrt(low_l * low_r), 3) or nil,
    }
end

local function analyzer_path()
    local base = reaper.GetResourcePath() .. "/Effects/"
    for _, rel in ipairs(ANALYZER_FILES) do
        if file_exists(base .. rel) then return rel end
    end
    return nil
end

local MASTER_POST_FX_ENVELOPES = {"Volume", "Pan", "Width", "Trim Volume", "Mute"}

local function master_output_altered(master)
    local v = function(key) return reaper.GetMediaTrackInfo_Value(master, key) end
    if v("D_PAN") ~= 0 or v("D_WIDTH") ~= 1 then return true end
    if v("I_PANMODE") == 6 and (v("D_DUALPANL") ~= -1 or v("D_DUALPANR") ~= 1) then return true end
    for _, name in ipairs(MASTER_POST_FX_ENVELOPES) do
        local env = reaper.GetTrackEnvelopeByName(master, name)
        if env and reaper.CountEnvelopePoints(env) > 0 then return true end
    end
    return false
end

local function add_analyzer_quietly(helper, rel, instance)
    local ok, chunk = reaper.GetTrackStateChunk(helper, "", false)
    if not ok or chunk:find("<FXCHAIN", 1, true) then return -1 end
    local fxchain = "<FXCHAIN\nSHOW 0\nLASTSEL 0\nDOCKED 0\nBYPASS 0 0 0\n<JS \"" .. rel .. "\" \"\"\n"
        .. "- " .. tostring(math.floor(instance or 0)) .. " " .. string.rep("- ", 62) .. "\n>\nFLOATPOS 0 0 0 0\nWAK 0 0\n>\n"
    local replaced, count = chunk:gsub(">%s*$", fxchain .. ">")
    if count ~= 1 or not reaper.SetTrackStateChunk(helper, replaced, false) then return -1 end
    return reaper.TrackFX_GetCount(helper) == 1 and 0 or -1
end

local function read_analyzer(base)
    base = base or 0
    local function g(i) return reaper.gmem_read(base + i) end
    local n_fft = g(15)
    local bins = math.floor(n_fft / 2 + 0.5) + 1
    local pl, pr, cross = {}, {}, {}
    for k = 0, bins - 1 do
        pl[k] = g(ANALYZER_BIN_BASE + k)
        pr[k] = g(ANALYZER_BIN_BASE + bins + k)
        cross[k] = g(ANALYZER_BIN_BASE + 2 * bins + k)
    end
    return {
        ran = g(1) == ANALYZER_PROTOCOL, samples = g(2),
        peak = math.max(g(3), g(4)), true_peak = math.max(g(5), g(6)),
        sll = g(7), srr = g(8), slr = g(9), overs = g(12),
        windows = g(18), audible = g(19), window_s = g(21),
        frames = g(13), srate = g(14), n_fft = n_fft, wsum2 = g(16),
        bins = bins, pl = pl, pr = pr, cross = cross,
    }
end

function audible.has_unheard_channels(track)
    return reaper.GetMediaTrackInfo_Value(track, "I_NCHAN") > 2
        and reaper.GetMediaTrackInfo_Value(reaper.GetMasterTrack(0), "I_NCHAN") <= 2
end

function audible.listen_in(helper, track)
    reaper.GetSetMediaTrackInfo_String(helper, "P_NAME", MEASURE_HELPER_NAME, true)
    reaper.SetMediaTrackInfo_Value(helper, "B_MAINSEND", 0)
    reaper.SetMediaTrackInfo_Value(helper, "D_VOL", 1)
    reaper.SetMediaTrackInfo_Value(helper, "D_PAN", 0)
    reaper.SetMediaTrackInfo_Value(helper, "B_SOLO_DEFEAT", 1)
    local send = reaper.CreateTrackSend(track, helper)
    for key, value in pairs({I_SENDMODE = 0, D_VOL = 1, D_PAN = 0, B_MUTE = 0, B_PHASE = 0,
                             B_MONO = 0, I_SRCCHAN = 0, I_DSTCHAN = 0}) do
        reaper.SetTrackSendInfo_Value(track, 0, send, key, value)
    end
    reaper.SetTrackSelected(helper, true)
end

local function measure_target(track_index, item_index, start_t, end_t, want_analyzer, audible_db)
    local master = reaper.GetMasterTrack(0)
    local track = track_index == -1 and master or reaper.GetTrack(0, track_index)
    if not track then return nil, {ok = false, error = "Track not found"} end
    local item
    if item_index >= 0 then
        if track == master then
            return nil, {ok = false, error = "Items are on tracks: pass the item's track_index with item_index"}
        end
        item = reaper.GetTrackMediaItem(track, item_index)
        if not item then return nil, {ok = false, error = "Item not found"} end
        if start_t >= 0 or end_t >= 0 then
            return nil, {ok = false, error = "An item is measured over its own span: leave start_time and end_time out"}
        end
        start_t = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
        end_t = start_t + reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
    end
    local ranged = start_t >= 0 or end_t >= 0
    if ranged and (start_t < 0 or end_t < 0) then
        return nil, {ok = false, error = "Pass both start_time and end_time, or neither"}
    end
    if ranged and end_t <= start_t then
        return nil, {ok = false, error = "end_time must be after start_time"}
    end
    if not ranged and reaper.GetProjectLength(0) <= 0 then
        return nil, {ok = false, error = "Nothing to measure: the project is empty"}
    end
    local play = reaper.GetPlayState()
    if play & 1 == 1 or play & 4 == 4 then
        return nil, {ok = false, error = "Stop playback first: measuring runs a render dry run of the project"}
    end
    bring_media_online()
    local missing_files = missing_media()

    local saved = {tracks = {}, muted = {}}
    for i = 0, reaper.CountTracks(0) - 1 do
        local t = reaper.GetTrack(0, i)
        saved.tracks[#saved.tracks + 1] = {t, reaper.IsTrackSelected(t)}
    end
    saved.master_selected = reaper.IsTrackSelected(master)
    saved.ts_start, saved.ts_end = reaper.GetSet_LoopTimeRange2(0, false, false, 0, 0, false)
    saved.loop_start, saved.loop_end = reaper.GetSet_LoopTimeRange2(0, false, true, 0, 0, false)
    saved.cursor = reaper.GetCursorPosition()

    local helper, analyzer_track, analyzer_fx
    local function restore()
        if analyzer_track and analyzer_track ~= helper and analyzer_fx then
            local _, name = reaper.TrackFX_GetFXName(analyzer_track, analyzer_fx, "")
            if name:find("TwelveTake MCP Analyzer", 1, true) then
                reaper.TrackFX_Delete(analyzer_track, analyzer_fx)
            end
        end
        if helper then reaper.DeleteTrack(helper) end
        for _, m in ipairs(saved.muted) do reaper.SetMediaItemInfo_Value(m[1], "B_MUTE", m[2]) end
        for _, e in ipairs(saved.tracks) do reaper.SetTrackSelected(e[1], e[2]) end
        reaper.SetTrackSelected(master, saved.master_selected)
        reaper.GetSet_LoopTimeRange2(0, true, false, saved.ts_start, saved.ts_end, false)
        reaper.GetSet_LoopTimeRange2(0, true, true, saved.loop_start, saved.loop_end, false)
        reaper.SetEditCurPos(saved.cursor, false, false)
    end

    local function run()
        local note
        for _, e in ipairs(saved.tracks) do reaper.SetTrackSelected(e[1], false) end
        reaper.SetTrackSelected(master, false)
        if track ~= master then reaper.SetTrackSelected(track, true) end
        if ranged then reaper.GetSet_LoopTimeRange2(0, true, false, start_t, end_t, false) end
        if item then
            for i = 0, reaper.CountTrackMediaItems(track) - 1 do
                local it = reaper.GetTrackMediaItem(track, i)
                if it ~= item then
                    local pos = reaper.GetMediaItemInfo_Value(it, "D_POSITION")
                    local len = reaper.GetMediaItemInfo_Value(it, "D_LENGTH")
                    if pos < end_t and pos + len > start_t then
                        saved.muted[#saved.muted + 1] = {it, reaper.GetMediaItemInfo_Value(it, "B_MUTE")}
                        reaper.SetMediaItemInfo_Value(it, "B_MUTE", 1)
                    end
                end
            end
        end

        local rel = want_analyzer and analyzer_path() or nil
        if want_analyzer and not rel then
            note = "The TwelveTake MCP Analyzer is not installed, so true peak and the spectrum are unavailable. " .. ANALYZER_HINT
        end
        local heard_only = track ~= master and audible.has_unheard_channels(track)
        if track ~= master and (rel or heard_only) then
            reaper.InsertTrackAtIndex(0, false)
            helper = reaper.GetTrack(0, 0)
            audible.listen_in(helper, track)
        end
        if rel then
            if track == master then
                if reaper.GetMediaTrackInfo_Value(master, "I_FXEN") == 0 then
                    note = "The master's FX chain is bypassed, so the analyzer could not run there."
                    rel = nil
                else
                    analyzer_track = master
                end
            else
                analyzer_track = helper
            end
        end
        if rel then
            if analyzer_track == helper then
                analyzer_fx = add_analyzer_quietly(helper, rel)
            else
                analyzer_fx = reaper.TrackFX_AddByName(analyzer_track, "JS:" .. rel, false, -1)
            end
            if analyzer_fx < 0 then
                note = "The TwelveTake MCP Analyzer could not be loaded. " .. ANALYZER_HINT
                analyzer_fx = nil
            elseif reaper.TrackFX_GetParam(analyzer_track, analyzer_fx, 0) ~= ANALYZER_PROTOCOL then
                note = "The installed TwelveTake MCP Analyzer does not match this bridge. " .. ANALYZER_HINT
            else
                reaper.gmem_attach(ANALYZER_GMEM)
                for i = 0, ANALYZER_BIN_BASE + 3 * ANALYZER_BINS do reaper.gmem_write(i, 0) end
                reaper.gmem_write(20, 10 ^ ((finite(audible_db) and audible_db or audible.default_db) / 10))
                reaper.gmem_write(21, audible.window_s)
                reaper.gmem_write(17, reaper.time_precise())
                reaper.gmem_write(0, 1)
            end
        end

        local action
        if track == master then action = ranged and "42441" or "42440"
        else action = ranged and "42439" or "42438" end
        local text = audible.dry_run_stats(action)
        local raw
        if analyzer_fx and not note then
            reaper.gmem_write(0, 0)
            raw = read_analyzer()
            if not raw.ran then
                note = "The TwelveTake MCP Analyzer did not run during the measurement (is the FX chain bypassed or offline?)."
                raw = nil
            end
        end

        local entries = parse_render_stats(text)
        local stats = entries[helper and not heard_only and 2 or 1]
        if not stats then
            return nil, {ok = false, error = "REAPER returned no measurement for this target", stats = text}
        end

        local gain = 1
        if raw and track == master then gain = reaper.GetMediaTrackInfo_Value(master, "D_VOL") end
        local master_note = "The master's pan, width or automation changes the signal after the master FX, where true peak and the spectrum are measured, so those figures are approximate."
        if raw and track == master and master_output_altered(master) then note = master_note end
        if raw and not note and finite(stats.PEAK) then
            local seen = db_amp(raw.peak * gain)
            if not seen or math.abs(seen - stats.PEAK) > 0.05 then
                if track == master then
                    note = master_note
                else
                    note = "The analyzer's view differs from REAPER's by " .. tostring(round_to((seen or -999) - stats.PEAK, 2)) .. " dB, so true peak and the spectrum are approximate."
                end
            end
        end
        return {
            target = item and "item" or (track == master and "master" or "track"),
            stats = stats, analyzer = raw, gain = gain, note = note, missing_files = missing_files,
            audible_db = audible_db,
        }
    end

    local on_master = track == master and want_analyzer
    reaper.PreventUIRefresh(1)
    if on_master then reaper.Undo_BeginBlock() end
    local ok, result, err = pcall(run)
    restore()
    if on_master then reaper.Undo_EndBlock2(0, "", 0) end
    reaper.PreventUIRefresh(-1)
    reaper.UpdateArrange()
    if not ok then return nil, {ok = false, error = "Measurement failed: " .. tostring(result)} end
    return result, err
end

function audible.join_notes(...)
    local parts = {}
    for i = 1, select("#", ...) do
        local text = select(i, ...)
        if text and text ~= "" then parts[#parts + 1] = text end
    end
    return #parts > 0 and table.concat(parts, " ") or nil
end

function audible.below_floor(db)
    return not finite(db) or db < audible.silent_dbfs
end

function audible.is_silent(m)
    return audible.below_floor(m.stats.PEAK) and (not m.analyzer or audible.below_floor(db_amp(m.analyzer.peak * m.gain)))
end

function audible.silent_note(m)
    return "Nothing reaches the " .. m.target .. "'s output over this range: it is silent."
end

function audible.never_audible(m)
    local a = m.analyzer
    return a ~= nil and (a.windows or 0) > 0 and (a.audible or 0) == 0
end

function audible.quiet_note(m)
    local threshold = finite(m.audible_db) and m.audible_db or audible.default_db
    return "Nothing at the " .. m.target .. "'s output rises above " .. tostring(round_to(threshold, 1))
        .. " dB over this range (its peak is " .. tostring(round_to(m.stats.PEAK, 1))
        .. " dBFS), so it counts as silent. REAPER_MEASURE_AUDIBLE_DB sets that level."
end

function audible.audible_figures(m, duration)
    local a = m.analyzer
    if not a or not (a.windows and a.windows > 0) or not finite(a.window_s) or a.window_s <= 0 then return nil end
    local seconds = math.min(a.audible * a.window_s, duration or math.huge)
    local note
    if finite(duration) and duration > 0 and seconds < duration / 2 then
        note = "It plays for " .. tostring(round_to(seconds, 1)) .. " s of the " .. tostring(round_to(duration, 1))
            .. " s measured; the figures describe the part where it plays."
    end
    return round_to(seconds, 1), note
end

function audible.one_side_note(side)
    return "Only the " .. side .. " channel carries sound, so correlation and balance do not apply."
end

function audible.loudness_out(m)
    local s = m.stats
    local out = {
        ok = true, target = m.target, duration = round_to(s.length, 3),
        integrated_lufs = round_to(s.LUFSI, 2), short_term_max_lufs = round_to(s.LUFSSMAX, 2),
        momentary_max_lufs = round_to(s.LUFSMMAX, 2), loudness_range_lu = round_to(s.LRA, 1),
        sample_peak_dbfs = round_to(s.PEAK, 2),
    }
    if audible.is_silent(m) or audible.never_audible(m) then
        out.silent = true
        out.note = audible.join_notes(m.note, audible.is_silent(m) and audible.silent_note(m) or audible.quiet_note(m))
        out.missing_files = m.missing_files
        return out
    end
    local audible_note
    if m.analyzer then
        out.true_peak_dbtp = round_to(db_amp(m.analyzer.true_peak * m.gain), 2)
        out.samples_over_0dbfs = m.analyzer.overs
        out.audible_seconds, audible_note = audible.audible_figures(m, s.length)
    end
    out.note = audible.join_notes(m.note, audible_note)
    out.missing_files = m.missing_files
    return out
end

function audible.spectrum_out(m)
    local a = m.analyzer
    local out = {ok = true, target = m.target, duration = round_to(m.stats.length, 3)}
    if audible.is_silent(m) or audible.never_audible(m) then
        out.silent = true
        out.note = audible.join_notes(m.note, audible.is_silent(m) and audible.silent_note(m) or audible.quiet_note(m))
        out.missing_files = m.missing_files
        return out
    end
    if a.samples > 0 then
        out.rms_dbfs = round_to(db_power((a.sll + a.srr) / a.samples) + db_power(m.gain * m.gain), 1)
    end
    local spectrum = spectrum_from_bins(a.pl, a.pr, a.cross, a.bins, a.frames, a.srate, a.n_fft, a.wsum2)
    if spectrum then
        local offset = db_power(m.gain * m.gain) or 0
        for _, b in ipairs(spectrum.bands) do
            if finite(b.dbfs) then b.dbfs = round_to(b.dbfs + offset, 1) end
        end
        out.bands = spectrum.bands
        out.centroid_hz = spectrum.centroid_hz
        out.tilt_db_per_octave = spectrum.tilt_db_per_octave
        out.low_correlation = spectrum.low_correlation
    else
        out.note = "The range is too short for a spectrum (it needs at least 0.1 s)."
    end
    local stereo = stereo_from_sums(a.sll, a.srr, a.slr)
    out.correlation = round_to(stereo.correlation, 3)
    out.side_to_mid_db = round_to(stereo.side_to_mid_db, 1)
    out.balance_db = round_to(stereo.balance_db, 1)
    local audible_note
    out.audible_seconds, audible_note = audible.audible_figures(m, m.stats.length)
    out.note = audible.join_notes(m.note, out.note, stereo.only and audible.one_side_note(stereo.only), audible_note)
    out.missing_files = m.missing_files
    return out
end

local function MeasureLoudness(track_index, item_index, start_t, end_t, audible_db)
    local m, err = measure_target(track_index, item_index, start_t, end_t, true, audible_db)
    if not m then return err end
    return audible.loudness_out(m)
end

local function MeasureSpectrum(track_index, item_index, start_t, end_t, audible_db)
    if not analyzer_path() then
        return {ok = false, error = "The TwelveTake MCP Analyzer is not installed", hint = ANALYZER_HINT}
    end
    local m, err = measure_target(track_index, item_index, start_t, end_t, true, audible_db)
    if not m then return err end
    if not m.analyzer then return {ok = false, error = m.note or "The analyzer did not run"} end
    return audible.spectrum_out(m)
end

DSL_FUNCTIONS.MeasureLoudness = MeasureLoudness
DSL_FUNCTIONS.MeasureSpectrum = MeasureSpectrum
_G.__MEASURE_TEST = {parse_render_stats = parse_render_stats, parse_duration = parse_duration,
                     stereo_from_sums = stereo_from_sums, spectrum_from_bins = spectrum_from_bins,
                     round_to = round_to, measure_target = measure_target}

-- ============================================================================
-- SESSION ORGANIZING
-- ============================================================================

local function whole(n)
    return type(n) == "number" and n == math.floor(n)
end

local function listed_tracks(indices, allow_master)
    if type(indices) ~= "table" or #indices == 0 then
        return nil, "track_indices must list at least one track"
    end
    local tracks, seen = {}, {}
    for _, index in ipairs(indices) do
        local track = nil
        if allow_master and index == -1 then
            track = reaper.GetMasterTrack(0)
        elseif whole(index) and index >= 0 then
            track = reaper.GetTrack(0, index)
        end
        if not track then
            return nil, "Track not found at index " .. tostring(index)
        end
        if seen[index] then
            return nil, "Track " .. tostring(index) .. " is listed twice"
        end
        seen[index] = true
        tracks[#tracks + 1] = {index = index, track = track}
    end
    return tracks
end

local function MoveTracks(indices, before_index, into_folder)
    local count = reaper.CountTracks(0)
    if not whole(before_index) or before_index < 0 or before_index > count then
        return {ok = false, error = "before_index must be between 0 and " .. count
            .. " (got " .. tostring(before_index) .. ")"}
    end
    local moving, err = listed_tracks(indices, false)
    if not moving then return {ok = false, error = err} end
    local previous = {}
    for i = 0, reaper.CountSelectedTracks2(0, true) - 1 do
        previous[#previous + 1] = reaper.GetSelectedTrack2(0, i, true)
    end
    for _, track in ipairs(previous) do reaper.SetTrackSelected(track, false) end
    for _, t in ipairs(moving) do reaper.SetTrackSelected(t.track, true) end
    local moved = reaper.ReorderSelectedTracks(before_index, into_folder == true and 1 or 0)
    for _, t in ipairs(moving) do reaper.SetTrackSelected(t.track, false) end
    for _, track in ipairs(previous) do
        if reaper.ValidatePtr2(0, track, "MediaTrack*") then reaper.SetTrackSelected(track, true) end
    end
    if not moved then
        return {ok = false, error = "REAPER did not move the tracks"}
    end
    reaper.TrackList_AdjustWindows(false)
    local tracks = as_array({})
    for _, t in ipairs(moving) do
        tracks[#tracks + 1] = {from = t.index,
            to = math.floor(reaper.GetMediaTrackInfo_Value(t.track, "IP_TRACKNUMBER")) - 1}
    end
    return {ok = true, tracks = tracks}
end

local function SetTrackDisplay(indices, show_in_arrange, show_in_mixer, height)
    local settings = {show_in_arrange = show_in_arrange, show_in_mixer = show_in_mixer}
    for name, value in pairs(settings) do
        if value ~= -1 and value ~= 0 and value ~= 1 then
            return {ok = false, error = name .. " must be -1 (unchanged), 0 or 1 (got " .. tostring(value) .. ")"}
        end
    end
    if not whole(height) or height < -1 then
        return {ok = false, error = "height must be a whole number of pixels, 0 for REAPER's default (got "
            .. tostring(height) .. ")"}
    end
    if show_in_arrange == -1 and show_in_mixer == -1 and height == -1 then
        return {ok = false, error = "Nothing to change: give show_in_arrange, show_in_mixer or height"}
    end
    local targets, err = listed_tracks(indices, true)
    if not targets then return {ok = false, error = err} end
    for _, t in ipairs(targets) do
        if t.index == -1 then
            if show_in_arrange ~= -1 or show_in_mixer ~= -1 then
                local flags = reaper.GetMasterTrackVisibility()
                if show_in_arrange == 1 then flags = flags | 1 elseif show_in_arrange == 0 then flags = flags & ~1 end
                if show_in_mixer == 1 then flags = flags & ~2 elseif show_in_mixer == 0 then flags = flags | 2 end
                reaper.SetMasterTrackVisibility(flags)
            end
        else
            if show_in_arrange ~= -1 then reaper.SetMediaTrackInfo_Value(t.track, "B_SHOWINTCP", show_in_arrange) end
            if show_in_mixer ~= -1 then reaper.SetMediaTrackInfo_Value(t.track, "B_SHOWINMIXER", show_in_mixer) end
        end
        if height ~= -1 then reaper.SetMediaTrackInfo_Value(t.track, "I_HEIGHTOVERRIDE", height) end
    end
    reaper.TrackList_AdjustWindows(false)
    reaper.UpdateArrange()
    local tracks = as_array({})
    for _, t in ipairs(targets) do
        tracks[#tracks + 1] = {index = t.index, hidden_in = hidden_in_of(t.track, t.index == -1)}
    end
    return {ok = true, tracks = tracks}
end

local function RenameMarker(number, is_region, name)
    local kind = is_region and "region" or "marker"
    if type(name) ~= "string" then
        return {ok = false, error = "name must be text"}
    end
    local i = 0
    while true do
        local retval, isrgn, pos, rgnend, _, num = reaper.EnumProjectMarkers(i)
        if retval == 0 then break end
        if isrgn == is_region and num == number then
            reaper.SetProjectMarker4(0, number, is_region, pos, rgnend, name, 0, name == "" and 1 or 0)
            local _, _, _, _, now = reaper.EnumProjectMarkers(i)
            return {ok = true, index = number, name = now or ""}
        end
        i = i + 1
    end
    return {ok = false, error = "No " .. kind .. " numbered " .. tostring(number)}
end

local function SetTakeName(track_index, item_index, take_index, name)
    if type(name) ~= "string" then
        return {ok = false, error = "name must be text"}
    end
    local track = whole(track_index) and track_index >= 0 and reaper.GetTrack(0, track_index) or nil
    if not track then
        return {ok = false, error = "Track not found at index " .. tostring(track_index)}
    end
    local item = whole(item_index) and reaper.GetTrackMediaItem(track, item_index) or nil
    if not item then
        return {ok = false, error = "Media item not found at index " .. tostring(item_index)
            .. " on track " .. tostring(track_index)}
    end
    local take
    if take_index == -1 then
        take = reaper.GetActiveTake(item)
        if not take then
            return {ok = false, error = "Item " .. tostring(item_index) .. " on track "
                .. tostring(track_index) .. " has no takes"}
        end
    else
        take = whole(take_index) and reaper.GetTake(item, take_index) or nil
        if not take then
            return {ok = false, error = "Take not found at index " .. tostring(take_index)}
        end
    end
    reaper.GetSetMediaItemTakeInfo_String(take, "P_NAME", name, true)
    reaper.UpdateArrange()
    return {ok = true, take_index = math.floor(reaper.GetMediaItemTakeInfo_Value(take, "IP_TAKENUMBER")),
        name = reaper.GetTakeName(take)}
end

local function GetPlayRate()
    return {ok = true, rate = reaper.Master_GetPlayRate(0)}
end

local function SetPlayRate(rate)
    if type(rate) ~= "number" or rate ~= rate or rate < 0.25 or rate > 4 then
        return {ok = false, error = "rate must be between 0.25 and 4 (got " .. tostring(rate) .. ")"}
    end
    reaper.CSurf_OnPlayRateChange(rate)
    return {ok = true, rate = reaper.Master_GetPlayRate(0)}
end

DSL_FUNCTIONS.MoveTracks = MoveTracks
DSL_FUNCTIONS.SetTrackDisplay = SetTrackDisplay
DSL_FUNCTIONS.RenameMarker = RenameMarker
DSL_FUNCTIONS.SetTakeName = SetTakeName
DSL_FUNCTIONS.GetPlayRate = GetPlayRate
DSL_FUNCTIONS.SetPlayRate = SetPlayRate

-- Silence finder (1.11.0)

local SILENCE_WINDOW_FRACTION = 0.45
local SILENCE_MIN_LENGTH_S = 0.05

local function finite(n)
    return type(n) == "number" and n == n and n ~= math.huge and n ~= -math.huge
end

local function round6(x)
    return math.floor(x * 1e6 + 0.5) / 1e6
end

local function quiet_runs(quiet, lo_t, hi_t, min_len, edge)
    local h = min_len * SILENCE_WINDOW_FRACTION
    local n = math.floor((hi_t - lo_t) / h)
    local flags = {}
    for k = 0, n - 1 do
        local q = quiet(lo_t + k * h, lo_t + (k + 1) * h)
        if q == nil then return nil end
        flags[k] = q
    end
    local runs = {}
    local k = 0
    while k < n do
        if flags[k] then
            local k0 = k
            while k + 1 < n and flags[k + 1] do k = k + 1 end
            local k1 = k
            local a = lo_t
            if k0 > 0 then
                local lo, hi = lo_t + (k0 - 1) * h, lo_t + k0 * h
                while hi - lo > edge do
                    local mid = (lo + hi) / 2
                    local q = quiet(mid, lo_t + k0 * h)
                    if q == nil then return nil end
                    if q then hi = mid else lo = mid end
                end
                a = hi
            end
            local lo, hi = lo_t + (k1 + 1) * h, math.min(hi_t, lo_t + (k1 + 2) * h)
            while hi - lo > edge do
                local mid = (lo + hi) / 2
                local q = quiet(lo_t + (k1 + 1) * h, mid)
                if q == nil then return nil end
                if q then lo = mid else hi = mid end
            end
            local b = lo
            if b - a >= min_len - 2 * edge or a <= lo_t + edge or b >= hi_t - edge then
                runs[#runs + 1] = {a, b}
            end
        end
        k = k + 1
    end
    return runs
end

local function silence_in_item(item, take, src, threshold, min_len)
    local pos = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
    local len = reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
    local offs = reaper.GetMediaItemTakeInfo_Value(take, "D_STARTOFFS")
    local rate = reaper.GetMediaItemTakeInfo_Value(take, "D_PLAYRATE")
    if not finite(rate) or rate <= 0 then rate = 1 end
    local looped = reaper.GetMediaItemInfo_Value(item, "B_LOOPSRC") == 1
    local src_len = reaper.GetMediaSourceLength(src)
    local hz = reaper.GetMediaSourceSampleRate(src)
    if not finite(src_len) or src_len <= 0 then return nil end
    local edge = (finite(hz) and hz > 0) and 1 / hz or 0.0001
    local function measure(s, e)
        local ok, g = pcall(reaper.CalculateNormalization, src, 2, threshold, s, e)
        if not ok or type(g) ~= "number" or g ~= g then return nil end
        return g >= 1
    end
    local min_src = min_len * rate
    local tol = 2 * edge / rate
    local item_end = pos + len
    local raw = {}
    local function add(a, b, beyond)
        a, b = math.max(a, pos), math.min(b, item_end)
        if b > a then raw[#raw + 1] = {a, b, beyond} end
    end
    if looped then
        local function quiet(s, e)
            if e - s >= src_len then return measure(0, src_len) end
            local base = math.floor(s / src_len) * src_len
            s, e = s - base, e - base
            if e <= src_len then return measure(s, e) end
            local first = measure(s, src_len)
            if first ~= true then return first end
            return measure(0, e - src_len)
        end
        local runs = quiet_runs(quiet, 0, src_len + min_src, min_src, edge)
        if not runs then return nil end
        local head
        for _, r in ipairs(runs) do
            if r[1] <= edge then head = r end
        end
        for _, r in ipairs(runs) do
            if head and r ~= head and r[1] < src_len - edge and r[2] >= src_len + min_src - edge then
                r[2] = src_len + head[2]
            end
        end
        local reps = math.ceil(len * rate / src_len) + 1
        for _, r in ipairs(runs) do
            for k = -1, reps do
                add(pos + (r[1] - offs + k * src_len) / rate, pos + (r[2] - offs + k * src_len) / rate, false)
            end
        end
    else
        local function quiet(s, e)
            if s >= src_len or e <= 0 then return true end
            return measure(math.max(s, 0), math.min(e, src_len))
        end
        local runs = quiet_runs(quiet, offs, offs + len * rate, min_src, edge)
        if not runs then return nil end
        for _, r in ipairs(runs) do
            add(pos + (r[1] - offs) / rate, pos + (r[2] - offs) / rate, r[2] > src_len + edge or r[1] < -edge)
        end
    end
    table.sort(raw, function(x, y) return x[1] < y[1] end)
    local merged = {}
    for _, r in ipairs(raw) do
        local last = merged[#merged]
        if last and r[1] <= last[2] + tol then
            last[2] = math.max(last[2], r[2])
            last[3] = last[3] or r[3]
        else
            merged[#merged + 1] = {r[1], r[2], r[3]}
        end
    end
    local out = {}
    for _, r in ipairs(merged) do
        if r[2] - r[1] >= min_len - tol then
            out[#out + 1] = {start = round6(r[1]), ["end"] = round6(r[2]), length = round6(r[2] - r[1]),
                at_item_start = r[1] <= pos + tol, at_item_end = r[2] >= item_end - tol, beyond_source = r[3]}
        end
    end
    return out
end

local function FindSilence(track_index, item_index, threshold_db, min_length_s)
    if not finite(threshold_db) then
        return {ok = false, error = "threshold_db must be a number of dBFS (got " .. tostring(threshold_db) .. ")"}
    end
    if not finite(min_length_s) or min_length_s < SILENCE_MIN_LENGTH_S then
        return {ok = false, error = "min_length_s must be at least " .. SILENCE_MIN_LENGTH_S .. " seconds (got "
            .. tostring(min_length_s) .. ")"}
    end
    local track = whole(track_index) and track_index >= 0 and reaper.GetTrack(0, track_index) or nil
    if not track then
        return {ok = false, error = "Track not found at index " .. tostring(track_index)}
    end
    local targets = {}
    if item_index == -1 then
        for i = 0, reaper.CountTrackMediaItems(track) - 1 do
            targets[#targets + 1] = {index = i, item = reaper.GetTrackMediaItem(track, i)}
        end
    else
        local item = whole(item_index) and item_index >= 0 and reaper.GetTrackMediaItem(track, item_index) or nil
        if not item then
            return {ok = false, error = "Media item not found at index " .. tostring(item_index)
                .. " on track " .. tostring(track_index)}
        end
        targets[1] = {index = item_index, item = item}
    end
    local t0 = reaper.time_precise()
    bring_media_online()
    local silences, skipped = as_array({}), as_array({})
    local scanned = 0
    for _, t in ipairs(targets) do
        local take = reaper.GetActiveTake(t.item)
        local reason
        if not take then
            reason = "empty item"
        elseif reaper.TakeIsMIDI(take) then
            reason = "MIDI item"
        end
        local src = (not reason) and reaper.GetMediaItemTake_Source(take) or nil
        if not reason and not src then reason = "take has no source" end
        local missing = (not reason) and missing_file(take) or nil
        if missing then reason = "REAPER could not find " .. missing end
        local found = (not reason) and silence_in_item(t.item, take, src, threshold_db, min_length_s) or nil
        if not reason and not found then reason = "REAPER could not measure this source" end
        if reason then
            skipped[#skipped + 1] = {item_index = t.index, reason = reason}
        else
            scanned = scanned + 1
            for _, s in ipairs(found) do
                s.item_index = t.index
                silences[#silences + 1] = s
            end
        end
    end
    return {ok = true, items_scanned = scanned, skipped = skipped, silences = silences,
        threshold_db = threshold_db, min_length_s = min_length_s,
        scan_ms = math.floor((reaper.time_precise() - t0) * 1000 + 0.5)}
end

DSL_FUNCTIONS.FindSilence = FindSilence

-- ============================================================================
-- MIXING AND EDITING (1.15.0)
-- ============================================================================

local function install_mixing_and_editing()
    local SEND_MODES = {[0] = "post-fader", [1] = "pre-fx", [3] = "post-fx", [8] = "pre-receive"}
    local SEND_MODE_VALUES = {["post-fader"] = 0, ["pre-fx"] = 1, ["post-fx"] = 3, ["pre-receive"] = 8}
    local CATEGORY = {sends = 0, receives = -1, hardware = 1}
    local SILENT_DB = -150

    local function to_db(v)
        if not finite(v) or v <= 0 then return SILENT_DB end
        return round_to(20 * math.log(v, 10), 2)
    end

    local function track_at(index)
        if index == -1 then return reaper.GetMasterTrack(0) end
        if whole(index) and index >= 0 then return reaper.GetTrack(0, index) end
        return nil
    end

    local function track_number(track)
        if not track or not reaper.ValidatePtr2(0, track, "MediaTrack*") then return nil end
        if track == reaper.GetMasterTrack(0) then return -1 end
        return math.floor(reaper.GetMediaTrackInfo_Value(track, "IP_TRACKNUMBER")) - 1
    end

    local function track_name(track)
        if track == reaper.GetMasterTrack(0) then return "MASTER" end
        local _, name = reaper.GetSetMediaTrackInfo_String(track, "P_NAME", "", false)
        return name or ""
    end

    local function describe_send(track, category, i)
        local function v(key) return reaper.GetTrackSendInfo_Value(track, category, i, key) end
        local mode = math.floor(v("I_SENDMODE"))
        local entry = {volume_db = to_db(v("D_VOL")), pan = round_to(v("D_PAN"), 4), mute = v("B_MUTE") == 1,
            mode = SEND_MODES[mode] or ("mode " .. mode), phase_inverted = v("B_PHASE") == 1,
            mono = v("B_MONO") == 1, src_channels = math.floor(v("I_SRCCHAN")),
            dest_channels = math.floor(v("I_DSTCHAN"))}
        if category == CATEGORY.sends then
            local dest = reaper.GetTrackSendInfo_Value(track, category, i, "P_DESTTRACK")
            entry.send_index = i
            entry.dest_track = track_number(dest)
            entry.dest_name = entry.dest_track and track_name(dest) or nil
        elseif category == CATEGORY.receives then
            local src = reaper.GetTrackSendInfo_Value(track, category, i, "P_SRCTRACK")
            entry.receive_index = i
            entry.src_track = track_number(src)
            entry.src_name = entry.src_track and track_name(src) or nil
        else
            entry.index = i
            entry.output_channels = entry.dest_channels
            entry.dest_channels = nil
        end
        return entry
    end

    local function GetTrackSends(track_index)
        local track = track_at(track_index)
        if not track then return {ok = false, error = "Track not found at index " .. tostring(track_index)} end
        local result = {ok = true, track_index = track_index}
        for key, category in pairs({sends = CATEGORY.sends, receives = CATEGORY.receives,
                                    hardware_outputs = CATEGORY.hardware}) do
            local list = as_array({})
            if not (track_index == -1 and category == CATEGORY.sends) then
                for i = 0, reaper.GetTrackNumSends(track, category) - 1 do
                    list[#list + 1] = describe_send(track, category, i)
                end
            end
            result[key] = list
        end
        return result
    end

    local function SetSend(track_index, send_index, settings)
        local track = track_at(track_index)
        if not track or track_index == -1 then
            return {ok = false, error = "Track not found at index " .. tostring(track_index)}
        end
        if not whole(send_index) or send_index < 0 or send_index >= reaper.GetTrackNumSends(track, 0) then
            return {ok = false, error = "Track " .. tostring(track_index) .. " has no send with index "
                .. tostring(send_index)}
        end
        settings = type(settings) == "table" and settings or {}
        local values = {}
        if settings.volume_db ~= nil then
            if not finite(settings.volume_db) then return {ok = false, error = "volume_db must be a number"} end
            values.D_VOL = settings.volume_db <= SILENT_DB and 0 or 10 ^ (settings.volume_db / 20)
        end
        if settings.pan ~= nil then
            if not finite(settings.pan) or settings.pan < -1 or settings.pan > 1 then
                return {ok = false, error = "pan must be between -1 (left) and 1 (right) (got " .. tostring(settings.pan) .. ")"}
            end
            values.D_PAN = settings.pan
        end
        if settings.mode ~= nil then
            local mode = SEND_MODE_VALUES[settings.mode]
            if not mode then
                return {ok = false, error = "mode must be post-fader, pre-fx, post-fx or pre-receive (got " .. tostring(settings.mode) .. ")"}
            end
            values.I_SENDMODE = mode
        end
        for key, field in pairs({mute = "B_MUTE", phase_inverted = "B_PHASE", mono = "B_MONO"}) do
            if settings[key] ~= nil then values[field] = settings[key] and 1 or 0 end
        end
        if next(values) == nil then
            return {ok = false, error = "Nothing to change: give volume_db, pan, mute, mode, phase_inverted or mono"}
        end
        for field, value in pairs(values) do
            reaper.SetTrackSendInfo_Value(track, 0, send_index, field, value)
        end
        local send = describe_send(track, 0, send_index)
        if settings.mode ~= nil and send.mode ~= settings.mode then
            return {ok = false, error = "REAPER kept the send at " .. tostring(send.mode) .. "; pre-receive needs REAPER 7.78 or later", send = send}
        end
        send.ok = true
        return send
    end

    local function fx_target(track_index, fx_index, item_index, take_index)
        local track = track_at(track_index)
        if not track then return nil, "Track not found at index " .. tostring(track_index) end
        local api, owner, where
        if item_index == -1 then
            api, owner, where = "TrackFX_", track, "track " .. tostring(track_index)
        else
            local item = whole(item_index) and item_index >= 0 and reaper.GetTrackMediaItem(track, item_index) or nil
            if not item then
                return nil, "Media item not found at index " .. tostring(item_index) .. " on track " .. tostring(track_index)
            end
            local take
            if take_index == -1 then
                take = reaper.GetActiveTake(item)
            else
                take = whole(take_index) and take_index >= 0 and reaper.GetTake(item, take_index) or nil
            end
            if not take then return nil, "Take not found at index " .. tostring(take_index) end
            api, owner, where = "TakeFX_", take, "take " .. tostring(take_index) .. " of item " .. tostring(item_index)
        end
        local count = reaper[api .. "GetCount"](owner)
        if not whole(fx_index) or fx_index < 0 or fx_index >= count then
            return nil, "No FX at index " .. tostring(fx_index) .. " on " .. where .. " (it has " .. count .. ")"
        end
        local fx = {}
        for _, name in ipairs({"GetNumParams", "GetParam", "GetParamName", "GetParamNormalized", "SetParamNormalized",
                               "FormatParamValueNormalized", "GetFormattedParamValue", "GetParameterStepSizes",
                               "GetFXName"}) do
            local fn = reaper[api .. name]
            fx[name] = function(...) return fn(owner, fx_index, ...) end
        end
        return fx
    end

    local function display_at(fx, p, v)
        local ok, text = fx.FormatParamValueNormalized(p, v, "")
        if ok and text and text ~= "" then return text end
        return nil
    end

    local function current_display(fx, p)
        local text = display_at(fx, p, fx.GetParamNormalized(p))
        if text then return text end
        local _, shown = fx.GetFormattedParamValue(p, "")
        return shown or ""
    end

    local LIST_MAX_STEPS = 100

    local function param_steps(fx, p)
        local ok, step, _, _, toggle = fx.GetParameterStepSizes(p)
        if toggle then return true, 1 end
        if not (ok and finite(step) and step > 0) then return false, nil end
        local _, lo, hi = fx.GetParam(p)
        local span = (finite(lo) and finite(hi) and hi > lo) and (hi - lo) or 1
        local steps = math.floor(span / step + 0.5)
        if steps >= 1 and steps <= LIST_MAX_STEPS then return false, steps end
        return false, nil
    end

    local function describe_param(fx, p)
        local _, name = fx.GetParamName(p, "")
        local toggle, steps = param_steps(fx, p)
        return {index = p, name = name or "", display = current_display(fx, p),
            normalized = round_to(fx.GetParamNormalized(p), 6), toggle = toggle, steps = steps}
    end

    local function GetFXParams(track_index, fx_index, item_index, take_index, name_contains, offset, limit)
        local fx, err = fx_target(track_index, fx_index, item_index, take_index)
        if not fx then return {ok = false, error = err} end
        if not whole(offset) or offset < 0 then return {ok = false, error = "offset must be 0 or more"} end
        if not whole(limit) or limit < 1 then return {ok = false, error = "limit must be at least 1"} end
        local needle = type(name_contains) == "string" and name_contains ~= "" and name_contains:lower() or nil
        local params, matched = as_array({}), 0
        for p = 0, fx.GetNumParams() - 1 do
            local _, name = fx.GetParamName(p, "")
            if not needle or (name or ""):lower():find(needle, 1, true) then
                matched = matched + 1
                if matched > offset and #params < limit then params[#params + 1] = describe_param(fx, p) end
            end
        end
        local _, fx_name = fx.GetFXName("")
        return {ok = true, fx_name = fx_name, params = params, total = matched,
            truncated = offset + #params < matched}
    end

    local function parse_number(text)
        if type(text) == "number" then return text end
        if type(text) ~= "string" then return nil end
        local lower = text:lower()
        if lower:find("%-inf") then return -math.huge end
        if lower:find("inf") then return math.huge end
        local s, e = lower:find("[-+]?%d*%.?%d+")
        if not s then return nil end
        local n = tonumber(lower:sub(s, e))
        if not n then return nil end
        local rest = lower:sub(e + 1):gsub("^%s+", "")
        if rest:sub(1, 1) == "k" and rest:sub(2, 2):match("%a") then n = n * 1000 end
        return n
    end

    local function squash(text)
        return (tostring(text or "")):lower():gsub("%s+", "")
    end

    local function decimals(text)
        local frac = tostring(text or ""):match("%d%.(%d+)")
        return frac and #frac or 0
    end

    local ON_WORDS = {on = 1, ["true"] = 1, yes = 1, enabled = 1, off = 0, ["false"] = 0, no = 0, disabled = 0}

    local function find_param(fx, param)
        local count = fx.GetNumParams()
        if type(param) == "number" then
            if whole(param) and param >= 0 and param < count then return param end
            return nil, "No control at index " .. tostring(param) .. " (this plugin has " .. count .. ")"
        end
        if type(param) ~= "string" or param == "" then return nil, "param must be a control name or index" end
        local want = param:lower()
        local exact, partial = {}, {}
        for p = 0, count - 1 do
            local _, name = fx.GetParamName(p, "")
            local lower = (name or ""):lower()
            if lower == want then exact[#exact + 1] = {p, name} end
            if lower:find(want, 1, true) then partial[#partial + 1] = {p, name} end
        end
        local found = #exact > 0 and exact or partial
        if #found == 1 then return found[1][1] end
        if #found == 0 then return nil, "No control named " .. param .. "; get_fx_params lists them" end
        local names = {}
        for i = 1, math.min(#found, 20) do names[#names + 1] = found[i][1] .. " " .. found[i][2] end
        return nil, "Several controls match " .. param .. ": " .. table.concat(names, ", ")
            .. (#found > 20 and ", ..." or "") .. ". Give the index or the full name."
    end

    local function stepped_value(fx, p, value, steps)
        local target_text, target_num = squash(value), parse_number(value)
        local best, best_diff
        for k = 0, steps do
            local v = k / steps
            local text = display_at(fx, p, v)
            if text and squash(text) == target_text then return v end
            local n = text and parse_number(text)
            if target_num and n and math.abs(n - target_num) < (best_diff or math.huge) then
                best, best_diff = v, math.abs(n - target_num)
            end
        end
        if best then return best end
        if steps == 1 then
            local word = type(value) == "string" and ON_WORDS[value:lower()]
            if word then return word end
            if value == 0 or value == 1 then return value end
        end
        local options = {}
        for k = 0, math.min(steps, 40) do options[#options + 1] = display_at(fx, p, k / steps) or "?" end
        return nil, "No setting reads " .. tostring(value) .. "; this control offers: " .. table.concat(options, ", ")
    end

    local SAMPLES = 100

    local function continuous_value(fx, p, value)
        local target = parse_number(value)
        local wanted = squash(value)
        local points = {}
        for k = 0, SAMPLES do
            local v = k / SAMPLES
            local text = display_at(fx, p, v)
            if not target and text and squash(text) == wanted then return v end
            local n = parse_number(text)
            if n then points[#points + 1] = {v, n} end
        end
        if not target then
            return nil, "No setting of this control reads " .. tostring(value) .. " (it reads " .. current_display(fx, p) .. ")"
        end
        if #points < 2 then
            return nil, "This plugin does not show this control as a number; set it with track_fx_set_param"
        end
        local lo_text = display_at(fx, p, points[1][1])
        local hi_text = display_at(fx, p, points[#points][1])
        for i = 1, #points - 1 do
            local a, b = points[i], points[i + 1]
            if (target >= a[2] and target <= b[2]) or (target <= a[2] and target >= b[2]) then
                if a[2] == target then return a[1] end
                if b[2] == target then return b[1] end
                local lo, hi = a[1], b[1]
                local rising = b[2] > a[2]
                for _ = 1, 50 do
                    local mid = (lo + hi) / 2
                    local n = parse_number(display_at(fx, p, mid))
                    if not n then break end
                    if (n < target) == rising then lo = mid else hi = mid end
                end
                local nl = parse_number(display_at(fx, p, lo))
                local nh = parse_number(display_at(fx, p, hi))
                if nl and nh and math.abs(nl - target) <= math.abs(nh - target) then return lo end
                return hi
            end
        end
        return nil, "This control goes from " .. tostring(lo_text) .. " to " .. tostring(hi_text)
            .. "; " .. tostring(value) .. " is outside it"
    end

    local LANDED_TOLERANCE = 1e-4

    local function SetFXParam(track_index, fx_index, item_index, take_index, param, value)
        local fx, err = fx_target(track_index, fx_index, item_index, take_index)
        if not fx then return {ok = false, error = err} end
        local p
        p, err = find_param(fx, param)
        if not p then return {ok = false, error = err} end
        if type(value) ~= "string" and type(value) ~= "number" then
            return {ok = false, error = "value must be text or a number, as the plugin shows it"}
        end
        local _, name = fx.GetParamName(p, "")
        if not display_at(fx, p, fx.GetParamNormalized(p)) and not display_at(fx, p, 0.5) then
            return {ok = false, error = name .. " has no readable value in this plugin; set it with track_fx_set_param",
                param_index = p}
        end
        local before = current_display(fx, p)
        local toggle, steps = param_steps(fx, p)
        local v
        if toggle or steps then
            v, err = stepped_value(fx, p, value, steps)
        else
            v, err = continuous_value(fx, p, value)
        end
        if not v then return {ok = false, error = err, param_index = p, name = name, display = before} end
        fx.SetParamNormalized(p, v)
        local landed = fx.GetParamNormalized(p)
        local after = current_display(fx, p)
        if math.abs(landed - v) > LANDED_TOLERANCE and after == before then
            return {ok = false, error = "The plugin did not take the change; " .. name .. " still reads " .. after,
                param_index = p, name = name, display = after}
        end
        local target, shown = parse_number(value), parse_number(after)
        local word = type(value) == "string" and ON_WORDS[value:lower()]
        local exact
        if word and (toggle or steps == 1) then
            exact = math.abs(landed - word) <= LANDED_TOLERANCE
        elseif target and shown then
            exact = target == shown or math.abs(shown - target) <= 0.5 * 10 ^ -decimals(after) + 1e-9
        else
            exact = squash(after) == squash(value)
        end
        return {ok = true, param_index = p, name = name, display_before = before, display = after,
            normalized = round_to(landed, 6), exact = exact}
    end

    local FX_KINDS = {"VST3", "VST", "CLAP", "JS", "AU", "LV2", "DX"}

    local function ListInstalledFX(name_contains, kind)
        if not reaper.EnumInstalledFX then
            return {ok = false, error = "This REAPER cannot list installed plugins; REAPER 6.69 or later can"}
        end
        local needle = type(name_contains) == "string" and name_contains ~= "" and name_contains:lower() or nil
        local want = type(kind) == "string" and kind ~= "" and kind:upper() or nil
        local list = as_array({})
        local i = 0
        while true do
            local ok, name = reaper.EnumInstalledFX(i)
            if not ok then break end
            i = i + 1
            local prefix = name:match("^(%w+):") or ""
            local this_kind, instrument = "REAPER", false
            for _, k in ipairs(FX_KINDS) do
                if prefix == k or prefix == k .. "i" then
                    this_kind, instrument = k, prefix == k .. "i"
                    break
                end
            end
            if (not needle or name:lower():find(needle, 1, true)) and (not want or this_kind == want) then
                list[#list + 1] = {name = name, kind = this_kind, instrument = instrument}
            end
        end
        return {ok = true, plugins = list, total = #list}
    end

    local function listed_items(track_index, indices)
        local track = whole(track_index) and track_index >= 0 and reaper.GetTrack(0, track_index) or nil
        if not track then return nil, "Track not found at index " .. tostring(track_index) end
        if type(indices) ~= "table" or #indices == 0 then return nil, "item_indices must list at least one item" end
        local items, seen = {}, {}
        for _, index in ipairs(indices) do
            local item = whole(index) and index >= 0 and reaper.GetTrackMediaItem(track, index) or nil
            if not item then
                return nil, "Media item not found at index " .. tostring(index) .. " on track " .. tostring(track_index)
            end
            if seen[index] then return nil, "Item " .. tostring(index) .. " is listed twice" end
            seen[index] = true
            items[#items + 1] = {index = index, item = item}
        end
        return items, nil, track
    end

    local function item_number(item)
        return math.floor(reaper.GetMediaItemInfo_Value(item, "IP_ITEMNUMBER"))
    end

    local function with_items_selected(items, fn)
        local cursor = reaper.GetCursorPosition()
        local saved_items, saved_tracks = {}, {}
        for i = 0, reaper.CountSelectedMediaItems(0) - 1 do saved_items[#saved_items + 1] = reaper.GetSelectedMediaItem(0, i) end
        for i = 0, reaper.CountSelectedTracks2(0, true) - 1 do saved_tracks[#saved_tracks + 1] = reaper.GetSelectedTrack2(0, i, true) end
        reaper.SelectAllMediaItems(0, false)
        for _, t in ipairs(items) do reaper.SetMediaItemSelected(t.item, true) end
        fn()
        local produced = {}
        for i = 0, reaper.CountSelectedMediaItems(0) - 1 do produced[#produced + 1] = reaper.GetSelectedMediaItem(0, i) end
        reaper.SelectAllMediaItems(0, false)
        for _, it in ipairs(saved_items) do
            if reaper.ValidatePtr2(0, it, "MediaItem*") then reaper.SetMediaItemSelected(it, true) end
        end
        for i = reaper.CountTracks(0) - 1, 0, -1 do reaper.SetTrackSelected(reaper.GetTrack(0, i), false) end
        for _, tr in ipairs(saved_tracks) do
            if reaper.ValidatePtr2(0, tr, "MediaTrack*") then reaper.SetTrackSelected(tr, true) end
        end
        reaper.SetEditCurPos(cursor, false, false)
        reaper.UpdateArrange()
        return produced
    end

    local function missing_among(items)
        bring_media_online()
        for _, t in ipairs(items) do
            for k = 0, reaper.CountTakes(t.item) - 1 do
                local missing = missing_file(reaper.GetTake(t.item, k))
                if missing then return "REAPER could not find " .. missing .. " (item " .. t.index .. ")" end
            end
        end
    end

    local function describe_item(item)
        local take = reaper.GetActiveTake(item)
        return {item_index = item_number(item),
            position = round6(reaper.GetMediaItemInfo_Value(item, "D_POSITION")),
            length = round6(reaper.GetMediaItemInfo_Value(item, "D_LENGTH")),
            take_index = take and math.floor(reaper.GetMediaItemTakeInfo_Value(take, "IP_TAKENUMBER")) or nil,
            file = take and media_file(take) or nil}
    end

    local GLUE_IGNORING_TIME_SELECTION = 40362

    local function GlueItems(track_index, indices)
        local items, err = listed_items(track_index, indices)
        if not items then return {ok = false, error = err} end
        local missing = missing_among(items)
        if missing then return {ok = false, error = missing .. "; gluing it would make silence"} end
        local produced = with_items_selected(items, function() reaper.Main_OnCommand(GLUE_IGNORING_TIME_SELECTION, 0) end)
        local result = as_array({})
        for _, it in ipairs(produced) do result[#result + 1] = describe_item(it) end
        if #result == 0 then return {ok = false, error = "REAPER did not glue the items"} end
        return {ok = true, items = result}
    end

    local TOGGLE_TAKE_REVERSE = 41051

    local function is_reversed(take)
        local ok, _, _, reversed = reaper.PCM_Source_GetSectionInfo(reaper.GetMediaItemTake_Source(take))
        return ok and reversed or false
    end

    local function ReverseItems(track_index, indices, reversed)
        local items, err = listed_items(track_index, indices)
        if not items then return {ok = false, error = err} end
        local change = {}
        for _, t in ipairs(items) do
            local take = reaper.GetActiveTake(t.item)
            if not take or reaper.TakeIsMIDI(take) then
                return {ok = false, error = "Item " .. t.index .. " is not audio; only audio items can be reversed"}
            end
            if is_reversed(take) ~= (reversed == true) then change[#change + 1] = t end
        end
        if #change > 0 then
            with_items_selected(change, function() reaper.Main_OnCommand(TOGGLE_TAKE_REVERSE, 0) end)
        end
        local result = as_array({})
        for _, t in ipairs(items) do
            result[#result + 1] = {item_index = t.index, reversed = is_reversed(reaper.GetActiveTake(t.item))}
        end
        return {ok = true, items = result, changed = #change}
    end

    local NORMALIZE_MODES = {lufs_i = 0, rms = 1, peak = 2, true_peak = 3, lufs_m_max = 4, lufs_s_max = 5}

    local function played_range(item, take, src)
        local src_len = reaper.GetMediaSourceLength(src)
        if reaper.GetMediaItemInfo_Value(item, "B_LOOPSRC") == 1 then return 0, src_len end
        local offs = reaper.GetMediaItemTakeInfo_Value(take, "D_STARTOFFS")
        local rate = reaper.GetMediaItemTakeInfo_Value(take, "D_PLAYRATE")
        if not finite(rate) or rate <= 0 then rate = 1 end
        local len = reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
        local s, e = math.max(offs, 0), math.min(offs + len * rate, src_len)
        if e <= s then return 0, src_len end
        return s, e
    end

    local function NormalizeItems(track_index, indices, target, level_db, together, dry_run)
        local mode = NORMALIZE_MODES[target]
        if not mode then
            return {ok = false, error = "target must be peak, true_peak, rms, lufs_i, lufs_m_max or lufs_s_max (got "
                .. tostring(target) .. ")"}
        end
        if not finite(level_db) then return {ok = false, error = "level_db must be a number"} end
        local items, err = listed_items(track_index, indices)
        if not items then return {ok = false, error = err} end
        local missing = missing_among(items)
        if missing then return {ok = false, error = missing} end
        local plans = {}
        for _, t in ipairs(items) do
            local take = reaper.GetActiveTake(t.item)
            if not take or reaper.TakeIsMIDI(take) then
                return {ok = false, error = "Item " .. t.index .. " is not audio; only audio items can be normalized"}
            end
            local src = reaper.GetMediaItemTake_Source(take)
            local s, e = played_range(t.item, take, src)
            local ok, gain = pcall(reaper.CalculateNormalization, src, mode, level_db, s, e)
            if not ok or not finite(gain) or gain <= 0 then
                return {ok = false, error = "REAPER could not measure item " .. t.index .. " (it may be silent)"}
            end
            plans[#plans + 1] = {t = t, take = take, gain = gain}
        end
        if together then
            local common = math.huge
            for _, plan in ipairs(plans) do common = math.min(common, plan.gain) end
            for _, plan in ipairs(plans) do plan.gain = common end
        end
        local result = as_array({})
        for _, plan in ipairs(plans) do
            local old = reaper.GetMediaItemTakeInfo_Value(plan.take, "D_VOL")
            local new = (old < 0 and -1 or 1) * plan.gain
            if not dry_run then reaper.SetMediaItemTakeInfo_Value(plan.take, "D_VOL", new) end
            result[#result + 1] = {item_index = plan.t.index, take_volume_db_before = to_db(math.abs(old)),
                take_volume_db = to_db(math.abs(new))}
        end
        if not dry_run then reaper.UpdateArrange() end
        return {ok = true, items = result, target = target, level_db = level_db, together = together == true,
            applied = not dry_run}
    end

    local RATE_MIN, RATE_MAX = 0.01, 100

    local function SetItemRate(track_index, item_index, settings)
        local items, err = listed_items(track_index, {item_index})
        if not items then return {ok = false, error = err} end
        local item = items[1].item
        local take = reaper.GetActiveTake(item)
        if not take or reaper.TakeIsMIDI(take) then
            return {ok = false, error = "Item " .. item_index .. " is not audio; for MIDI use stretch_midi_notes or transpose_midi_notes"}
        end
        settings = type(settings) == "table" and settings or {}
        local rate, pitch, preserve = settings.rate, settings.pitch_semitones, settings.preserve_pitch
        if rate == nil and pitch == nil and preserve == nil then
            return {ok = false, error = "Nothing to change: give rate, pitch_semitones or preserve_pitch"}
        end
        if rate ~= nil and (not finite(rate) or rate < RATE_MIN or rate > RATE_MAX) then
            return {ok = false, error = "rate must be between " .. RATE_MIN .. " and " .. RATE_MAX .. " (got " .. tostring(rate) .. ")"}
        end
        if pitch ~= nil and not finite(pitch) then return {ok = false, error = "pitch_semitones must be a number"} end
        if preserve ~= nil then reaper.SetMediaItemTakeInfo_Value(take, "B_PPITCH", preserve and 1 or 0) end
        if pitch ~= nil then reaper.SetMediaItemTakeInfo_Value(take, "D_PITCH", pitch) end
        if rate ~= nil then
            local old = reaper.GetMediaItemTakeInfo_Value(take, "D_PLAYRATE")
            reaper.SetMediaItemTakeInfo_Value(take, "D_PLAYRATE", rate)
            if not settings.keep_length and finite(old) and old > 0 then
                local len = reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
                reaper.SetMediaItemInfo_Value(item, "D_LENGTH", len * old / rate)
            end
        end
        reaper.UpdateItemInProject(item)
        return {ok = true, item_index = item_index,
            rate = round6(reaper.GetMediaItemTakeInfo_Value(take, "D_PLAYRATE")),
            pitch_semitones = round6(reaper.GetMediaItemTakeInfo_Value(take, "D_PITCH")),
            preserve_pitch = reaper.GetMediaItemTakeInfo_Value(take, "B_PPITCH") == 1,
            length = round6(reaper.GetMediaItemInfo_Value(item, "D_LENGTH"))}
    end

    local RENDER_TAKE_FX, APPLY_TRACK_AND_TAKE_FX = 41999, 40209

    local function RenderItemFX(track_index, indices, include_track_fx)
        local items, err, track = listed_items(track_index, indices)
        if not items then return {ok = false, error = err} end
        local missing = missing_among(items)
        if missing then return {ok = false, error = missing .. "; rendering it would make silence"} end
        local before = {}
        for _, t in ipairs(items) do before[t.item] = reaper.CountTakes(t.item) end
        local cmd = include_track_fx and APPLY_TRACK_AND_TAKE_FX or RENDER_TAKE_FX
        with_items_selected(items, function() reaper.Main_OnCommand(cmd, 0) end)
        local result = as_array({})
        for _, t in ipairs(items) do
            if not reaper.ValidatePtr2(0, t.item, "MediaItem*") or reaper.CountTakes(t.item) <= before[t.item] then
                return {ok = false, error = "REAPER did not render item " .. t.index}
            end
            result[#result + 1] = describe_item(t.item)
        end
        local response = {ok = true, items = result}
        if include_track_fx then
            local active = 0
            for i = 0, reaper.TrackFX_GetCount(track) - 1 do
                if reaper.TrackFX_GetEnabled(track, i) then active = active + 1 end
            end
            if active > 0 then
                response.track_fx_still_active = active
                response.note = "The track's FX are still on and now process audio that already has them; bypass them if that is not wanted"
            end
        end
        return response
    end

    local function SplitItemAt(track_index, item_index, positions)
        local items, err = listed_items(track_index, {item_index})
        if not items then return {ok = false, error = err} end
        if type(positions) ~= "table" or #positions == 0 then return {ok = false, error = "positions must list at least one time"} end
        local item = items[1].item
        local pos = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
        local stop = pos + reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
        local sorted = {}
        for _, p in ipairs(positions) do
            if not finite(p) or p <= pos or p >= stop then
                return {ok = false, error = "Position " .. tostring(p) .. " is not inside the item (" .. round6(pos)
                    .. " to " .. round6(stop) .. ")"}
            end
            sorted[#sorted + 1] = p
        end
        table.sort(sorted, function(a, b) return a > b end)
        local pieces = {item}
        for _, p in ipairs(sorted) do
            local right = reaper.SplitMediaItem(item, p)
            if right then table.insert(pieces, 2, right) end
        end
        reaper.UpdateArrange()
        local result = as_array({})
        for _, it in ipairs(pieces) do result[#result + 1] = describe_item(it) end
        table.sort(result, function(a, b) return a.position < b.position end)
        return {ok = true, items = result}
    end

    local RIPPLE = {none = true, track = true, all = true}

    local function crossing_items(start_t, end_t, except_track)
        for i = 0, reaper.CountMediaItems(0) - 1 do
            local it = reaper.GetMediaItem(0, i)
            if reaper.GetMediaItem_Track(it) ~= except_track then
                local p = reaper.GetMediaItemInfo_Value(it, "D_POSITION")
                local e = p + reaper.GetMediaItemInfo_Value(it, "D_LENGTH")
                if p < end_t - 1e-9 and e > start_t + 1e-9 then return it end
            end
        end
    end

    local function shift_after(track, at, by)
        local targets = {}
        if track then
            for i = 0, reaper.CountTrackMediaItems(track) - 1 do targets[#targets + 1] = reaper.GetTrackMediaItem(track, i) end
        else
            for i = 0, reaper.CountMediaItems(0) - 1 do targets[#targets + 1] = reaper.GetMediaItem(0, i) end
        end
        for _, it in ipairs(targets) do
            local p = reaper.GetMediaItemInfo_Value(it, "D_POSITION")
            if p >= at - 1e-9 then reaper.SetMediaItemInfo_Value(it, "D_POSITION", p - by) end
        end
        if not track then
            local i = 0
            while true do
                local retval, isrgn, mpos, rgnend, name, num = reaper.EnumProjectMarkers(i)
                if retval == 0 then break end
                if mpos >= at - 1e-9 then
                    reaper.SetProjectMarker(num, isrgn, mpos - by, isrgn and rgnend - by or 0, name)
                end
                i = i + 1
            end
        end
    end

    local function RemoveSilence(track_index, item_index, threshold_db, min_length_s, padding_s, fade_s, ripple)
        if not finite(padding_s) or padding_s < 0 then return {ok = false, error = "padding_s must be 0 or more"} end
        if not finite(fade_s) or fade_s < 0 then return {ok = false, error = "fade_s must be 0 or more"} end
        if not RIPPLE[ripple] then return {ok = false, error = "ripple must be none, track or all (got " .. tostring(ripple) .. ")"} end
        local found = FindSilence(track_index, item_index, threshold_db, min_length_s)
        if not found.ok then return found end
        local track = reaper.GetTrack(0, track_index)
        local item_by_index = {}
        for i = 0, reaper.CountTrackMediaItems(track) - 1 do item_by_index[i] = reaper.GetTrackMediaItem(track, i) end
        local cuts = {}
        for _, s in ipairs(found.silences) do
            local a = s.start + (s.at_item_start and 0 or padding_s)
            local b = s["end"] - (s.at_item_end and 0 or padding_s)
            if b - a > 1e-6 then
                cuts[#cuts + 1] = {item = item_by_index[s.item_index], a = a, b = b}
            end
        end
        if ripple == "all" then
            for _, c in ipairs(cuts) do
                local other = crossing_items(c.a, c.b, track)
                if other then
                    local tr = reaper.GetMediaItem_Track(other)
                    return {ok = false, error = "An item on track " .. track_number(tr) .. " plays during "
                        .. round6(c.a) .. " to " .. round6(c.b) .. "; ripple all would move it out of time. Use ripple track or none"}
                end
            end
        end
        table.sort(cuts, function(x, y) return x.a > y.a end)
        local removed, deleted = as_array({}), 0
        for _, c in ipairs(cuts) do
            local item = c.item
            if item and reaper.ValidatePtr2(0, item, "MediaItem*") then
                local pos = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
                local stop = pos + reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
                local a, b = math.max(c.a, pos), math.min(c.b, stop)
                local cut_start, cut_end = a > pos + 1e-9, b < stop - 1e-9
                if b > a then
                    local right = cut_end and reaper.SplitMediaItem(item, b) or nil
                    local middle = cut_start and reaper.SplitMediaItem(item, a) or item
                    if not cut_start and not cut_end then deleted = deleted + 1 end
                    reaper.DeleteTrackMediaItem(track, middle)
                    if fade_s > 0 then
                        if right then reaper.SetMediaItemInfo_Value(right, "D_FADEINLEN", fade_s) end
                        if cut_start then reaper.SetMediaItemInfo_Value(item, "D_FADEOUTLEN", fade_s) end
                    end
                    if ripple ~= "none" then shift_after(ripple == "track" and track or nil, b, b - a) end
                    removed[#removed + 1] = {start = round6(a), ["end"] = round6(b), length = round6(b - a)}
                end
            end
        end
        reaper.UpdateArrange()
        local total = 0
        for _, r in ipairs(removed) do total = total + r.length end
        table.sort(removed, function(x, y) return x.start < y.start end)
        return {ok = true, removed = removed, removed_s = round6(total), items_deleted = deleted, ripple = ripple,
            skipped = found.skipped, threshold_db = threshold_db, min_length_s = min_length_s}
    end

    local WS_DISABLED = 0x08000000

    local function MessageOpen()
        if not (reaper.BR_Win32_GetWindowLong and reaper.BR_Win32_GetConstant) then return {ok = true, known = false} end
        local style = reaper.BR_Win32_GetWindowLong(reaper.GetMainHwnd(), reaper.BR_Win32_GetConstant("GWL_STYLE"))
        if type(style) ~= "number" then return {ok = true, known = false} end
        return {ok = true, known = true, open = (math.floor(style) & WS_DISABLED) ~= 0}
    end

    DSL_FUNCTIONS.GetTrackSends = GetTrackSends
    DSL_FUNCTIONS.SetSend = SetSend
    DSL_FUNCTIONS.GetFXParams = GetFXParams
    DSL_FUNCTIONS.SetFXParam = SetFXParam
    DSL_FUNCTIONS.ListInstalledFX = ListInstalledFX
    DSL_FUNCTIONS.GlueItems = GlueItems
    DSL_FUNCTIONS.ReverseItems = ReverseItems
    DSL_FUNCTIONS.NormalizeItems = NormalizeItems
    DSL_FUNCTIONS.SetItemRate = SetItemRate
    DSL_FUNCTIONS.RenderItemFX = RenderItemFX
    DSL_FUNCTIONS.SplitItemAt = SplitItemAt
    DSL_FUNCTIONS.RemoveSilence = RemoveSilence
    DSL_FUNCTIONS.MessageOpen = MessageOpen
end
install_mixing_and_editing()

-- ============================================================================
-- TIMING AND DELIVERY (1.16.0)
-- ============================================================================

do
    local install = function()
    local RIPPLE = {off = 40309, track = 40310, all = 40311}
    local METRONOME_ON, METRONOME_OFF, METRONOME_TOGGLE = 41745, 41746, 40364
    local EMBED_METADATA = 512
    local USERS_RENDER_OPTIONS = 256 | 512 | 1024 | 2048
    local POST_OFF = 4 << 16
    local NOTE_NAMES = {"C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"}
    local METADATA = {
        title = {"INFO:INAM", "ID3:TIT2", "VORBIS:TITLE"},
        artist = {"INFO:IART", "ID3:TPE1", "VORBIS:ARTIST"},
        album = {"INFO:IPRD", "ID3:TALB", "VORBIS:ALBUM"},
        year = {"INFO:ICRD", "ID3:TYER", "VORBIS:DATE"},
        genre = {"INFO:IGNR", "ID3:TCON", "VORBIS:GENRE"},
        track_number = {"INFO:ITRK", "ID3:TRCK", "VORBIS:TRACKNUMBER"},
        isrc = {"INFO:ISRC", "ID3:TSRC", "VORBIS:ISRC"},
        comment = {"INFO:ICMT", "ID3:COMM", "VORBIS:COMMENT"},
    }
    local METADATA_ORDER = {"title", "artist", "album", "year", "genre", "track_number", "isrc", "comment"}
    local GM_DRUMS = {
        [35] = "Acoustic Bass Drum", [36] = "Bass Drum 1", [37] = "Side Stick", [38] = "Acoustic Snare",
        [39] = "Hand Clap", [40] = "Electric Snare", [41] = "Low Floor Tom", [42] = "Closed Hi-Hat",
        [43] = "High Floor Tom", [44] = "Pedal Hi-Hat", [45] = "Low Tom", [46] = "Open Hi-Hat",
        [47] = "Low-Mid Tom", [48] = "Hi-Mid Tom", [49] = "Crash Cymbal 1", [50] = "High Tom",
        [51] = "Ride Cymbal 1", [52] = "Chinese Cymbal", [53] = "Ride Bell", [54] = "Tambourine",
        [55] = "Splash Cymbal", [56] = "Cowbell", [57] = "Crash Cymbal 2", [58] = "Vibraslap",
        [59] = "Ride Cymbal 2", [60] = "Hi Bongo", [61] = "Low Bongo", [62] = "Mute Hi Conga",
        [63] = "Open Hi Conga", [64] = "Low Conga", [65] = "High Timbale", [66] = "Low Timbale",
        [67] = "High Agogo", [68] = "Low Agogo", [69] = "Cabasa", [70] = "Maracas",
        [71] = "Short Whistle", [72] = "Long Whistle", [73] = "Short Guiro", [74] = "Long Guiro",
        [75] = "Claves", [76] = "Hi Wood Block", [77] = "Low Wood Block", [78] = "Mute Cuica",
        [79] = "Open Cuica", [80] = "Mute Triangle", [81] = "Open Triangle",
    }

    local function fail(message) return {ok = false, error = message} end

    local function settings_of(s) return type(s) == "table" and s or {} end

    local function bar_offset()
        if not reaper.get_config_var_string then return 0 end
        local known, value = reaper.get_config_var_string("projmeasoffs")
        return known and math.floor(tonumber(value) or 0) or 0
    end

    local function time_of_bar(bar, beat)
        local measure = bar - 1 - bar_offset()
        return reaper.TimeMap2_beatsToTime(0, (beat or 1) - 1, measure), measure
    end

    local function describe_time(t)
        local beats, measures = reaper.TimeMap2_timeToBeats(0, t)
        local num, den, bpm = reaper.TimeMap_GetTimeSigAtTime(0, t)
        return {seconds = round_to(t, 6), bar = math.floor(measures) + 1 + bar_offset(),
                beat = round_to(beats + 1, 4), numerator = num, denominator = den, bpm = round_to(bpm, 4)}
    end

    local function first_bar() return 1 + bar_offset() end

    local function check_bar(value, label)
        if not whole(value) then return label .. " must be a whole bar number (got " .. tostring(value) .. ")" end
        if value < first_bar() then
            return label .. " must be " .. first_bar() .. " or later, the project's first bar (got " .. tostring(value) .. ")"
        end
        return nil
    end

    local function tempo_list()
        local list = as_array({})
        local offset = bar_offset()
        for i = 0, reaper.CountTempoTimeSigMarkers(0) - 1 do
            local ok, time, measure, beat, bpm, num, den, linear = reaper.GetTempoTimeSigMarker(0, i)
            if ok then
                local entry = {index = i, position = round_to(time, 6), bar = math.floor(measure) + 1 + offset,
                               beat = round_to(beat + 1, 4), bpm = round_to(bpm, 4), ramp = linear and true or false}
                if num and num > 0 then
                    entry.numerator = num
                    entry.denominator = den
                end
                list[#list + 1] = entry
            end
        end
        return list
    end

    local function item_snapshot()
        local snap = {}
        for ti = 0, reaper.CountTracks(0) - 1 do
            local tr = reaper.GetTrack(0, ti)
            for ii = 0, reaper.CountTrackMediaItems(tr) - 1 do
                local it = reaper.GetTrackMediaItem(tr, ii)
                local active = reaper.GetActiveTake(it)
                local rates = {}
                for k = 0, reaper.CountTakes(it) - 1 do
                    local tk = reaper.GetTake(it, k)
                    rates[k] = tk and reaper.GetMediaItemTakeInfo_Value(tk, "D_PLAYRATE") or 1
                end
                snap[#snap + 1] = {
                    item = it, track = ti, index = ii, rates = rates,
                    pos = reaper.GetMediaItemInfo_Value(it, "D_POSITION"),
                    len = reaper.GetMediaItemInfo_Value(it, "D_LENGTH"),
                    rate = active and reaper.GetMediaItemTakeInfo_Value(active, "D_PLAYRATE") or 1,
                    midi = active ~= nil and reaper.TakeIsMIDI(active) or false,
                }
            end
        end
        return snap
    end

    local function differs(a, b) return math.abs((a or 0) - (b or 0)) > 1e-6 end

    local function tempo_change(keep, change)
        local before = item_snapshot()
        local done, err = change()
        if not done then return fail(err or "REAPER did not change the tempo map") end
        reaper.UpdateTimeline()
        local moved, kept = as_array({}), 0
        for _, s in ipairs(before) do
            if reaper.ValidatePtr2(0, s.item, "MediaItem*") then
                local it = s.item
                local active = reaper.GetActiveTake(it)
                local pos = reaper.GetMediaItemInfo_Value(it, "D_POSITION")
                local len = reaper.GetMediaItemInfo_Value(it, "D_LENGTH")
                local rate = active and reaper.GetMediaItemTakeInfo_Value(active, "D_PLAYRATE") or 1
                if differs(pos, s.pos) or differs(len, s.len) or differs(rate, s.rate) then
                    if keep and not s.midi then
                        reaper.SetMediaItemInfo_Value(it, "D_POSITION", s.pos)
                        reaper.SetMediaItemInfo_Value(it, "D_LENGTH", s.len)
                        for k, r in pairs(s.rates) do
                            local tk = reaper.GetTake(it, k)
                            if tk then reaper.SetMediaItemTakeInfo_Value(tk, "D_PLAYRATE", r) end
                        end
                        kept = kept + 1
                    else
                        moved[#moved + 1] = {
                            track_index = s.track, item_index = s.index, midi = s.midi,
                            position_before = round_to(s.pos, 6), position = round_to(pos, 6),
                            length_before = round_to(s.len, 6), length = round_to(len, 6),
                            rate_before = round_to(s.rate, 6), rate = round_to(rate, 6),
                        }
                    end
                end
            end
        end
        reaper.UpdateArrange()
        return {ok = true, tempo_markers = tempo_list(), moved = moved, kept_in_place = kept}
    end

    local function check_tempo_values(s)
        if s.bpm ~= nil and (not finite(s.bpm) or s.bpm <= 0 or s.bpm > 960) then
            return "bpm must be above 0 and at most 960 (got " .. tostring(s.bpm) .. ")"
        end
        if (s.numerator == nil) ~= (s.denominator == nil) then
            return "Give numerator and denominator together"
        end
        if s.numerator ~= nil then
            if not whole(s.numerator) or s.numerator < 1 or s.numerator > 255 then
                return "numerator must be a whole number from 1 to 255 (got " .. tostring(s.numerator) .. ")"
            end
            local d = s.denominator
            if not whole(d) or d < 1 or d > 64 or (d & (d - 1)) ~= 0 then
                return "denominator must be 1, 2, 4, 8, 16, 32 or 64 (got " .. tostring(d) .. ")"
            end
        end
        if s.bar ~= nil and s.position ~= nil then return "Give bar or position, not both" end
        if s.bar ~= nil then
            local err = check_bar(s.bar, "bar")
            if err then return err end
        end
        if s.position ~= nil and (not finite(s.position) or s.position < 0) then
            return "position must be 0 or more seconds (got " .. tostring(s.position) .. ")"
        end
        return nil
    end

    local function marker_at(time)
        for i = 0, reaper.CountTempoTimeSigMarkers(0) - 1 do
            local ok, t = reaper.GetTempoTimeSigMarker(0, i)
            if ok and math.abs(t - time) < 1e-6 then return i end
        end
        return nil
    end

    local function ramp_check(result, s)
        if not result.ok or s.ramp ~= true or result.marker_index == nil then return result end
        local _, _, _, _, _, _, _, linear = reaper.GetTempoTimeSigMarker(0, result.marker_index)
        if linear then return result end
        local after = result.tempo_markers[result.marker_index + 2]
        result.ok = false
        if after then
            result.error = "The ramp was not set: a ramp moves toward the next tempo marker's tempo, and the marker at bar "
                .. after.bar .. " changes only the time signature. Give that marker a bpm, or make the whole change in one step "
                .. "with add_tempo_marker's ramp_to_bpm and ramp_to_bar. Any other change asked for was made."
        else
            result.error = "The ramp was not set: a ramp needs a later tempo marker to move toward. Use add_tempo_marker's "
                .. "ramp_to_bpm and ramp_to_bar to say where it ends. Any other change asked for was made."
        end
        return result
    end

    local function AddTempoMarker(s)
        s = settings_of(s)
        local err = check_tempo_values(s)
        if err then return fail(err) end
        if s.bar == nil and s.position == nil then return fail("Give bar or position for the tempo change") end
        local gradual = s.ramp_to_bpm ~= nil or s.ramp_to_bar ~= nil
        if gradual then
            if s.ramp_to_bpm == nil or s.ramp_to_bar == nil then
                return fail("Give ramp_to_bpm and ramp_to_bar together")
            end
            if not finite(s.ramp_to_bpm) or s.ramp_to_bpm <= 0 or s.ramp_to_bpm > 960 then
                return fail("ramp_to_bpm must be above 0 and at most 960 (got " .. tostring(s.ramp_to_bpm) .. ")")
            end
            local bar_err = check_bar(s.ramp_to_bar, "ramp_to_bar")
            if bar_err then return fail(bar_err) end
        elseif s.bpm == nil and s.numerator == nil then
            return fail("Give bpm, a time signature, or both")
        end
        local time, measure
        if s.bar ~= nil then time, measure = time_of_bar(s.bar) else time = s.position end
        if gradual then
            local end_time, end_measure = time_of_bar(s.ramp_to_bar)
            if end_time <= time + 1e-6 then
                return fail("ramp_to_bar must come after the start of the change (bar " .. s.ramp_to_bar
                    .. " starts at " .. round_to(end_time, 3) .. " s)")
            end
            for i = 0, reaper.CountTempoTimeSigMarkers(0) - 1 do
                local _, t, m = reaper.GetTempoTimeSigMarker(0, i)
                if t > time + 1e-6 and t < end_time - 1e-6 then
                    return fail("The tempo marker at bar " .. (math.floor(m) + 1 + bar_offset()) .. " (marker_index "
                        .. i .. ") lies inside the ramp. Delete or move it first, or end the ramp at that bar.")
                end
            end
            if s.bpm == nil then
                local _, _, here = reaper.TimeMap_GetTimeSigAtTime(0, time)
                s.bpm = here
            end
            s.ramp = true
            local result = tempo_change(s.keep_audio_in_place, function()
                local at_end = marker_at(end_time)
                local done
                if at_end then
                    local _, t, _, _, _, n, d, lin = reaper.GetTempoTimeSigMarker(0, at_end)
                    if not (n and n > 0) then n, d = 0, 0 end
                    done = reaper.SetTempoTimeSigMarker(0, at_end, t, -1, -1, s.ramp_to_bpm, n, d, lin and true or false)
                else
                    done = reaper.SetTempoTimeSigMarker(0, -1, -1, end_measure, 0, s.ramp_to_bpm, 0, 0, false)
                end
                if not done then return false, "REAPER did not set the tempo at bar " .. s.ramp_to_bar end
                reaper.UpdateTimeline()
                local at_start = marker_at(time)
                local num, den = s.numerator or 0, s.denominator or 0
                if at_start then
                    local _, t, _, _, _, n, d = reaper.GetTempoTimeSigMarker(0, at_start)
                    if s.numerator == nil and n and n > 0 then num, den = n, d end
                    return reaper.SetTempoTimeSigMarker(0, at_start, t, -1, -1, s.bpm, num, den, true)
                end
                if measure then
                    return reaper.SetTempoTimeSigMarker(0, -1, -1, measure, 0, s.bpm, num, den, true)
                end
                return reaper.SetTempoTimeSigMarker(0, -1, time, -1, -1, s.bpm, num, den, true)
            end)
            if result.ok then
                result.marker_index = marker_at(time)
                result.ramp_end_index = marker_at((time_of_bar(s.ramp_to_bar)))
            end
            return ramp_check(result, s)
        end
        local existing = marker_at(time)
        local result = tempo_change(s.keep_audio_in_place, function()
            local num, den = s.numerator or 0, s.denominator or 0
            if existing then
                local _, t, _, _, bpm, cur_num, cur_den, linear = reaper.GetTempoTimeSigMarker(0, existing)
                if s.numerator == nil and cur_num and cur_num > 0 then num, den = cur_num, cur_den end
                local ramp = linear
                if s.ramp ~= nil then ramp = s.ramp end
                return reaper.SetTempoTimeSigMarker(0, existing, t, -1, -1, s.bpm or bpm, num, den, ramp and true or false)
            end
            if measure then
                return reaper.SetTempoTimeSigMarker(0, -1, -1, measure, 0, s.bpm or 0, num, den, s.ramp and true or false)
            end
            return reaper.SetTempoTimeSigMarker(0, -1, time, -1, -1, s.bpm or 0, num, den, s.ramp and true or false)
        end)
        if result.ok then
            result.marker_index = marker_at(time)
            result.replaced_existing = existing ~= nil
        end
        return ramp_check(result, s)
    end

    local function tempo_index(index)
        local count = reaper.CountTempoTimeSigMarkers(0)
        if not whole(index) or index < 0 or index >= count then
            if count == 0 then return "The project has no tempo markers" end
            return "marker_index must be from 0 to " .. (count - 1) .. " (got " .. tostring(index) .. ")"
        end
        return nil
    end

    local function SetTempoMarker(index, s)
        s = settings_of(s)
        local err = tempo_index(index) or check_tempo_values(s)
        if err then return fail(err) end
        if s.bpm == nil and s.numerator == nil and s.bar == nil and s.position == nil and s.ramp == nil then
            return fail("Nothing to change: give bpm, bar, position, numerator and denominator, or ramp")
        end
        local _, time, _, _, bpm, num, den, linear = reaper.GetTempoTimeSigMarker(0, index)
        local new_num, new_den = 0, 0
        if s.numerator ~= nil then new_num, new_den = s.numerator, s.denominator
        elseif num and num > 0 then new_num, new_den = num, den end
        local ramp = linear
        if s.ramp ~= nil then ramp = s.ramp end
        local target = time
        local result = tempo_change(s.keep_audio_in_place, function()
            if s.bar ~= nil then
                local t, measure = time_of_bar(s.bar)
                target = t
                return reaper.SetTempoTimeSigMarker(0, index, -1, measure, 0, s.bpm or bpm, new_num, new_den, ramp and true or false)
            end
            if s.position ~= nil then target = s.position end
            return reaper.SetTempoTimeSigMarker(0, index, target, -1, -1, s.bpm or bpm, new_num, new_den, ramp and true or false)
        end)
        if result.ok then result.marker_index = marker_at(target) end
        return ramp_check(result, s)
    end

    local function DeleteTempoMarker(index, keep)
        local err = tempo_index(index)
        if err then return fail(err) end
        return tempo_change(keep, function()
            return reaper.DeleteTempoTimeSigMarker(0, index)
        end)
    end

    local function ConvertPosition(s)
        s = settings_of(s)
        if (s.seconds == nil) == (s.bar == nil) then return fail("Give seconds or bar") end
        if s.seconds ~= nil then
            if not finite(s.seconds) or s.seconds < 0 then
                return fail("seconds must be 0 or more (got " .. tostring(s.seconds) .. ")")
            end
            local out = describe_time(s.seconds)
            out.ok = true
            return out
        end
        local err = check_bar(s.bar, "bar")
        if err then return fail(err) end
        local beat = s.beat or 1
        local _, measure = time_of_bar(s.bar)
        local _, _, _, num = reaper.TimeMap_GetMeasureInfo(0, measure)
        if not finite(beat) or beat < 1 or (num and num > 0 and beat >= num + 1) then
            return fail("beat must be from 1 to below " .. tostring((num or 4) + 1) .. " in bar " .. s.bar .. " (got " .. tostring(beat) .. ")")
        end
        local out = describe_time(time_of_bar(s.bar, beat))
        out.ok = true
        return out
    end

    local function SetMetronome(s)
        local enabled = settings_of(s).enabled
        if enabled ~= nil then reaper.Main_OnCommand(enabled and METRONOME_ON or METRONOME_OFF, 0) end
        return {ok = true, enabled = reaper.GetToggleCommandState(METRONOME_TOGGLE) == 1}
    end

    local function ripple_mode()
        for mode, id in pairs(RIPPLE) do
            if reaper.GetToggleCommandState(id) == 1 then return mode end
        end
        return "off"
    end

    local function SetRippleEditing(s)
        local mode = settings_of(s).mode
        if mode ~= nil then
            local id = RIPPLE[mode]
            if not id then return fail("mode must be off, track or all (got " .. tostring(mode) .. ")") end
            reaper.Main_OnCommand(id, 0)
        end
        return {ok = true, mode = ripple_mode()}
    end

    local function file_size(path)
        local f = io.open(path, "rb")
        if not f then return nil end
        local size = f:seek("end")
        f:close()
        return size
    end

    local function safe_file_name(name)
        local cleaned = tostring(name or ""):gsub('[\\/:%*%?"<>|]', "-"):gsub("^%s+", ""):gsub("%s+$", "")
        return cleaned
    end

    local function render_state()
        local saved = {strings = {}, values = {}}
        for _, key in ipairs({"RENDER_FILE", "RENDER_PATTERN", "RENDER_FORMAT", "RENDER_FORMAT2"}) do
            saved.strings[key] = select(2, reaper.GetSetProjectInfo_String(0, key, "", false)) or ""
        end
        for _, key in ipairs({"RENDER_SETTINGS", "RENDER_BOUNDSFLAG", "RENDER_STARTPOS", "RENDER_ENDPOS",
                              "RENDER_ADDTOPROJ", "RENDER_NORMALIZE"}) do
            saved.values[key] = reaper.GetSetProjectInfo(0, key, 0, false)
        end
        local tracks = {}
        for i = 0, reaper.CountTracks(0) - 1 do
            local t = reaper.GetTrack(0, i)
            tracks[#tracks + 1] = {t, reaper.IsTrackSelected(t)}
        end
        saved.tracks = tracks
        return function()
            for key, value in pairs(saved.strings) do reaper.GetSetProjectInfo_String(0, key, value, true) end
            for key, value in pairs(saved.values) do reaper.GetSetProjectInfo(0, key, value, true) end
            for _, e in ipairs(saved.tracks) do
                if reaper.ValidatePtr2(0, e[1], "MediaTrack*") then reaper.SetTrackSelected(e[1], e[2]) end
            end
        end, saved
    end

    local function prepare_render(saved, folder, pattern, source, start_t, end_t, skip_post)
        reaper.GetSetProjectInfo_String(0, "RENDER_FILE", folder, true)
        reaper.GetSetProjectInfo_String(0, "RENDER_PATTERN", pattern, true)
        reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT", "evaw", true)
        reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT2", "", true)
        local prev = math.floor(saved.values.RENDER_SETTINGS or 0)
        reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", (prev & USERS_RENDER_OPTIONS) | source, true)
        reaper.GetSetProjectInfo(0, "RENDER_ADDTOPROJ", math.floor(saved.values.RENDER_ADDTOPROJ or 0) & ~3, true)
        local post = math.floor(saved.values.RENDER_NORMALIZE or 0)
        reaper.GetSetProjectInfo(0, "RENDER_NORMALIZE", skip_post and (post | POST_OFF) or post, true)
        if start_t and end_t then
            reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", 0, true)
            reaper.GetSetProjectInfo(0, "RENDER_STARTPOS", start_t, true)
            reaper.GetSetProjectInfo(0, "RENDER_ENDPOS", end_t, true)
        else
            reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", 1, true)
        end
        local _, targets = reaper.GetSetProjectInfo_String(0, "RENDER_TARGETS", "", false)
        local list = {}
        for t in tostring(targets or ""):gmatch("[^;]+") do list[#list + 1] = t end
        return list
    end

    local function clear_targets(targets, overwrite)
        local existing = {}
        for _, t in ipairs(targets) do
            if file_size(t) then existing[#existing + 1] = t end
        end
        if #existing > 0 and not overwrite then
            return "These files already exist: " .. table.concat(existing, "; ")
                .. ". Pass overwrite=true to replace them, or render to another folder."
        end
        for _, t in ipairs(existing) do
            os.remove(t)
            if file_size(t) then return "Could not replace " .. t .. " (is it open in another program?)" end
        end
        return nil
    end

    local function run_render()
        local ok, err = pcall(reaper.Main_OnCommand, 42230, 0)
        if not ok then return "Render failed: " .. tostring(err) end
        return nil
    end

    local function describe_file(path)
        local entry = {file = path}
        local size = file_size(path)
        if not size or size == 0 then
            entry.missing = true
            return entry
        end
        local peak = rendered_file_peak(path, nil)
        if peak then
            entry.silent = peak.silent
            entry.peak_dbfs = peak.peak_dbfs
        end
        return entry
    end

    local function check_range(s)
        if (s.start_time == nil) ~= (s.end_time == nil) then return "Give start_time and end_time together" end
        if s.start_time ~= nil then
            if not finite(s.start_time) or not finite(s.end_time) or s.start_time < 0 or s.end_time <= s.start_time then
                return "end_time must be later than start_time, and both 0 or more"
            end
        end
        return nil
    end

    local function track_display_name(track)
        local _, name = reaper.GetSetMediaTrackInfo_String(track, "P_NAME", "", false)
        return name or ""
    end

    local function RenderStems(s)
        s = settings_of(s)
        local folder = s.folder
        if type(folder) ~= "string" or folder == "" then return fail("output_folder must be a folder path") end
        local err = check_range(s)
        if err then return fail(err) end
        local chosen
        if s.tracks then
            local listed, lerr = listed_tracks(s.tracks, false)
            if not listed then return fail(lerr) end
            chosen = listed
        else
            chosen = {}
            for i = 0, reaper.CountTracks(0) - 1 do
                local t = reaper.GetTrack(0, i)
                if reaper.CountTrackMediaItems(t) > 0 then chosen[#chosen + 1] = {index = i, track = t} end
            end
            if #chosen == 0 then return fail("No track has items to render") end
        end
        table.sort(chosen, function(a, b) return a.index < b.index end)
        local pattern = s.pattern or "$track"
        local seen, repeated = {}, false
        for _, c in ipairs(chosen) do
            local key = track_display_name(c.track):lower()
            if seen[key] then repeated = true end
            seen[key] = true
        end
        if repeated and pattern == "$track" then pattern = "$tracknumber $track" end
        reaper.RecursiveCreateDirectory(folder, 0)

        local restore, saved = render_state()
        local function select_only(list)
            for i = 0, reaper.CountTracks(0) - 1 do reaper.SetTrackSelected(reaper.GetTrack(0, i), false) end
            for _, c in ipairs(list) do reaper.SetTrackSelected(c.track, true) end
        end
        local passes = {}
        if s.through_master then
            for _, c in ipairs(chosen) do passes[#passes + 1] = {tracks = {c}, source = 128} end
        else
            passes[1] = {tracks = chosen, source = 3}
        end
        local problem
        for _, pass in ipairs(passes) do
            select_only(pass.tracks)
            pass.targets = prepare_render(saved, folder, pattern, pass.source, s.start_time, s.end_time, s.skip_postprocessing)
            if #pass.targets ~= #pass.tracks then
                problem = "REAPER planned " .. #pass.targets .. " files for " .. #pass.tracks .. " tracks"
                break
            end
        end
        if not problem then
            local all = {}
            for _, pass in ipairs(passes) do for _, t in ipairs(pass.targets) do all[#all + 1] = t end end
            problem = clear_targets(all, s.overwrite)
        end
        if problem then
            restore()
            return fail(problem)
        end
        bring_media_online()
        local missing_files = missing_media()
        for _, pass in ipairs(passes) do
            select_only(pass.tracks)
            prepare_render(saved, folder, pattern, pass.source, s.start_time, s.end_time, s.skip_postprocessing)
            problem = run_render()
            if problem then break end
        end
        restore()
        if problem then return fail(problem) end
        local stems, silent, missing = as_array({}), {}, {}
        for _, pass in ipairs(passes) do
            for k, c in ipairs(pass.tracks) do
                local entry = describe_file(pass.targets[k])
                entry.track_index = c.index
                entry.track_name = track_display_name(c.track)
                if entry.silent then silent[#silent + 1] = entry.track_name end
                if entry.missing then missing[#missing + 1] = entry.track_name end
                stems[#stems + 1] = entry
            end
        end
        local notes = {}
        if #missing > 0 then notes[#notes + 1] = "No file was written for " .. table.concat(missing, ", ") .. "." end
        if #silent > 0 then
            notes[#notes + 1] = "These stems are silent: " .. table.concat(silent, ", ")
                .. ". Check that those tracks play in the range (muted, empty or a plugin that had not loaded)."
        end
        local result = {ok = #missing == 0, folder = folder, stems = stems, through_master = s.through_master and true or false,
                        missing_files = missing_files, render_speed = slow_render_speed()}
        if #notes > 0 then result.note = table.concat(notes, " ") end
        if #missing > 0 then result.error = result.note end
        return result
    end

    local function project_regions()
        local list = {}
        local _, markers, regions = reaper.CountProjectMarkers(0)
        for i = 0, markers + regions - 1 do
            local ok, isrgn, pos, rgnend, name, number = reaper.EnumProjectMarkers(i)
            if ok and isrgn then list[#list + 1] = {index = number, name = name or "", start = pos, ["end"] = rgnend} end
        end
        return list
    end

    local function RenderRegions(s)
        s = settings_of(s)
        local folder = s.folder
        if type(folder) ~= "string" or folder == "" then return fail("output_folder must be a folder path") end
        local all = project_regions()
        if #all == 0 then return fail("The project has no regions") end
        local chosen = {}
        if s.regions then
            if type(s.regions) ~= "table" or #s.regions == 0 then return fail("region_indices must list at least one region") end
            local by_number = {}
            for _, r in ipairs(all) do by_number[r.index] = r end
            for _, n in ipairs(s.regions) do
                if not by_number[n] then return fail("No region numbered " .. tostring(n)) end
                chosen[#chosen + 1] = by_number[n]
            end
        else
            chosen = all
        end
        local counts = {}
        for _, r in ipairs(chosen) do
            local key = r.name:lower()
            counts[key] = (counts[key] or 0) + 1
        end
        for _, r in ipairs(chosen) do
            local name
            if s.pattern then
                name = s.pattern:gsub("%$regionnumber", tostring(r.index)):gsub("%$region", function() return r.name end)
            elseif r.name == "" then
                name = "Region " .. r.index
            elseif counts[r.name:lower()] > 1 then
                name = r.index .. " " .. r.name
            else
                name = r.name
            end
            r.file_name = safe_file_name(name)
            if r.file_name == "" then r.file_name = "Region " .. r.index end
        end
        reaper.RecursiveCreateDirectory(folder, 0)
        local tail = finite(s.tail) and s.tail > 0 and s.tail or 0
        local restore, saved = render_state()
        local targets, problem = {}, nil
        for _, r in ipairs(chosen) do
            r.targets = prepare_render(saved, folder, r.file_name, 0, r.start, r["end"] + tail, s.skip_postprocessing)
            if #r.targets ~= 1 then
                problem = "REAPER planned " .. #r.targets .. " files for region " .. r.index
                break
            end
            targets[#targets + 1] = r.targets[1]
        end
        local named = {}
        for _, t in ipairs(targets) do
            if named[t:lower()] then problem = problem or ("Two regions would write the same file: " .. t) end
            named[t:lower()] = true
        end
        problem = problem or clear_targets(targets, s.overwrite)
        if problem then
            restore()
            return fail(problem)
        end
        bring_media_online()
        local missing_files = missing_media()
        for _, r in ipairs(chosen) do
            prepare_render(saved, folder, r.file_name, 0, r.start, r["end"] + tail, s.skip_postprocessing)
            problem = run_render()
            if problem then break end
        end
        restore()
        if problem then return fail(problem) end
        local files, silent, missing = as_array({}), {}, {}
        for _, r in ipairs(chosen) do
            local entry = describe_file(r.targets[1])
            entry.region_index = r.index
            entry.name = r.name
            entry.start = round_to(r.start, 6)
            entry["end"] = round_to(r["end"], 6)
            if entry.silent then silent[#silent + 1] = r.name end
            if entry.missing then missing[#missing + 1] = r.name end
            files[#files + 1] = entry
        end
        local result = {ok = #missing == 0, folder = folder, files = files, missing_files = missing_files,
                        render_speed = slow_render_speed()}
        if #missing > 0 then
            result.error = "No file was written for " .. table.concat(missing, ", ") .. "."
        elseif #silent > 0 then
            result.note = "These region files are silent: " .. table.concat(silent, ", ") .. "."
        end
        return result
    end

    local function read_metadata()
        local fields = {}
        for _, field in ipairs(METADATA_ORDER) do
            for _, key in ipairs(METADATA[field]) do
                local ok, value = reaper.GetSetProjectInfo_String(0, "RENDER_METADATA", key, false)
                if ok and value and value ~= "" then
                    fields[field] = value
                    break
                end
            end
        end
        local settings = math.floor(reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", 0, false) or 0)
        return fields, (settings & EMBED_METADATA) ~= 0
    end

    local function GetRenderMetadata()
        local fields, embed = read_metadata()
        return {ok = true, metadata = fields, embed_metadata = embed}
    end

    local function SetRenderMetadata(s)
        s = settings_of(s)
        for key in pairs(s) do
            if not METADATA[key] then return fail("Unknown metadata field: " .. tostring(key)) end
        end
        local given, any_value = 0, false
        local refused = as_array({})
        for _, field in ipairs(METADATA_ORDER) do
            local value = s[field]
            if value ~= nil then
                if type(value) ~= "string" then value = tostring(value) end
                given = given + 1
                if value ~= "" then any_value = true end
                for _, key in ipairs(METADATA[field]) do
                    if not reaper.GetSetProjectInfo_String(0, "RENDER_METADATA", key .. "|" .. value, true) then
                        refused[#refused + 1] = key
                    end
                end
            end
        end
        if given == 0 then
            return fail("Nothing to change: give title, artist, album, year, genre, track_number, isrc or comment")
        end
        local turned_on = false
        local settings = math.floor(reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", 0, false) or 0)
        if any_value and (settings & EMBED_METADATA) == 0 then
            reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", settings | EMBED_METADATA, true)
            turned_on = true
        end
        local fields, embed = read_metadata()
        local result = {ok = true, metadata = fields, embed_metadata = embed, embed_turned_on = turned_on}
        if #refused > 0 then result.not_written = refused end
        return result
    end

    local function check_name(name, ext, allow_folders)
        if type(name) ~= "string" then return nil, "name must be text" end
        local n = name:gsub("^%s+", ""):gsub("%s+$", ""):gsub("\\", "/")
        if n:lower():sub(-#ext) == ext:lower() then n = n:sub(1, -#ext - 1) end
        if n == "" then return nil, "name must not be empty" end
        if n:find("..", 1, true) or n:find(":", 1, true) or n:sub(1, 1) == "/" then
            return nil, "name must be a plain name in REAPER's own folder, not a path (got " .. name .. ")"
        end
        if n:find('[<>"|%?%*]') then return nil, 'name must not contain < > " | ? or *' end
        if not allow_folders and n:find("/", 1, true) then
            return nil, "name must not include a folder (got " .. name .. ")"
        end
        return n
    end

    local function resource_folder(kind)
        return reaper.GetResourcePath() .. "/" .. kind
    end

    local function list_named(folder, ext, prefix, out)
        pcall(reaper.EnumerateFiles, folder, -1)
        local i = 0
        while true do
            local f = reaper.EnumerateFiles(folder, i)
            if not f then break end
            if f:lower():sub(-#ext) == ext:lower() then out[#out + 1] = prefix .. f:sub(1, -#ext - 1) end
            i = i + 1
        end
        pcall(reaper.EnumerateSubdirectories, folder, -1)
        i = 0
        while true do
            local d = reaper.EnumerateSubdirectories(folder, i)
            if not d then break end
            list_named(folder .. "/" .. d, ext, prefix .. d .. "/", out)
            i = i + 1
        end
        return out
    end

    local function trimmed_lines(chunk)
        local lines = {}
        for line in (chunk .. "\n"):gmatch("([^\n]*)\n") do
            lines[#lines + 1] = line:gsub("\r$", ""):match("^%s*(.-)%s*$")
        end
        return lines
    end

    local function fx_blocks(chunk, tag, take_number)
        local blocks, current = {}, nil
        local depth, inside, chain_depth, take = 0, false, 0, 0
        for _, l in ipairs(trimmed_lines(chunk)) do
            local opens, closes = l:sub(1, 1) == "<", l == ">"
            if not inside then
                if depth == 1 and (l == "TAKE" or l:match("^TAKE%s")) then take = take + 1 end
                if opens then
                    depth = depth + 1
                    if depth == 2 and (l == tag or l:sub(1, #tag + 1) == tag .. " ")
                        and (take_number == nil or take == take_number) then
                        inside, chain_depth = true, depth
                    end
                elseif closes then
                    depth = depth - 1
                end
            else
                if closes and depth == chain_depth then
                    if current then blocks[#blocks + 1] = current end
                    current, inside = nil, false
                    depth = depth - 1
                elseif depth == chain_depth and l:match("^BYPASS") then
                    if current then blocks[#blocks + 1] = current end
                    current = {l}
                else
                    if opens then depth = depth + 1 elseif closes then depth = depth - 1 end
                    if current and not l:match("^FXID") then current[#current + 1] = l end
                end
            end
        end
        return blocks
    end

    local function fx_owner(track_index, item_index, take_index)
        local track = whole(track_index) and track_index >= -1 and
            (track_index == -1 and reaper.GetMasterTrack(0) or reaper.GetTrack(0, track_index)) or nil
        if not track then return nil, "Track not found at index " .. tostring(track_index) end
        if item_index == nil or item_index == -1 then return {track = track} end
        local item = whole(item_index) and item_index >= 0 and reaper.GetTrackMediaItem(track, item_index) or nil
        if not item then return nil, "Media item not found at index " .. tostring(item_index) end
        local take
        if take_index == nil or take_index == -1 then take = reaper.GetActiveTake(item)
        else take = whole(take_index) and take_index >= 0 and reaper.GetTake(item, take_index) or nil end
        if not take then return nil, "Take not found at index " .. tostring(take_index) end
        return {track = track, item = item, take = take,
                number = math.floor(reaper.GetMediaItemTakeInfo_Value(take, "IP_TAKENUMBER"))}
    end

    local function fx_count(o)
        if o.take then return reaper.TakeFX_GetCount(o.take) end
        return reaper.TrackFX_GetCount(o.track)
    end

    local function fx_name(o, i)
        local _, name
        if o.take then _, name = reaper.TakeFX_GetFXName(o.take, i, "") else _, name = reaper.TrackFX_GetFXName(o.track, i, "") end
        return name or ""
    end

    local function SaveFXChain(track_index, name, fx_indices, item_index, take_index, overwrite)
        local o, err = fx_owner(track_index, item_index, take_index)
        if not o then return fail(err) end
        local n, nerr = check_name(name, ".RfxChain", false)
        if not n then return fail(nerr) end
        local count = fx_count(o)
        if count == 0 then return fail("There are no FX to save") end
        local chunk, blocks
        if o.take then
            local _, c = reaper.GetItemStateChunk(o.item, "", false)
            chunk = c
            blocks = fx_blocks(chunk or "", "<TAKEFX", o.number)
        else
            local _, c = reaper.GetTrackStateChunk(o.track, "", false)
            chunk = c
            blocks = fx_blocks(chunk or "", "<FXCHAIN", nil)
        end
        if #blocks ~= count then
            return fail("Could not read the FX chain (found " .. #blocks .. " of " .. count .. " FX)")
        end
        local chosen = {}
        if type(fx_indices) == "table" and #fx_indices > 0 then
            for _, i in ipairs(fx_indices) do
                if not whole(i) or i < 0 or i >= count then return fail("No FX at index " .. tostring(i)) end
                chosen[#chosen + 1] = i
            end
        else
            for i = 0, count - 1 do chosen[#chosen + 1] = i end
        end
        local folder = resource_folder("FXChains")
        reaper.RecursiveCreateDirectory(folder, 0)
        local path = folder .. "/" .. n .. ".RfxChain"
        if file_size(path) and not overwrite then
            return fail("An FX chain named " .. n .. " already exists. Pass overwrite=true to replace it.")
        end
        local parts, names = {}, as_array({})
        for _, i in ipairs(chosen) do
            parts[#parts + 1] = table.concat(blocks[i + 1], "\n")
            names[#names + 1] = fx_name(o, i)
        end
        local f = io.open(path, "w")
        if not f then return fail("Could not write " .. path) end
        f:write(table.concat(parts, "\n"), "\n")
        f:close()
        return {ok = true, name = n, fx = names}
    end

    local function LoadFXChain(track_index, name, position, item_index, take_index)
        local o, err = fx_owner(track_index, item_index, take_index)
        if not o then return fail(err) end
        local n, nerr = check_name(name, ".RfxChain", true)
        if not n then return fail(nerr) end
        if n:find("/", 1, true) then
            return fail("REAPER loads FX chains only from the top of its FX chains folder, and " .. n
                .. " is in a subfolder. Move it to the top of that folder to load it.")
        end
        if not file_size(resource_folder("FXChains") .. "/" .. n .. ".RfxChain") then
            return fail("No FX chain named " .. n .. ". list_fx_chains lists the saved chains.")
        end
        local before = fx_count(o)
        if position == -1 then position = nil end
        if position ~= nil and (not whole(position) or position < 0 or position > before) then
            return fail("position must be from 0 to " .. before .. " (got " .. tostring(position) .. ")")
        end
        if o.take then reaper.TakeFX_AddByName(o.take, n .. ".RfxChain", -1)
        else reaper.TrackFX_AddByName(o.track, n .. ".RfxChain", false, -1) end
        local added = fx_count(o) - before
        if added <= 0 then return fail("REAPER did not load the FX chain " .. n) end
        local first = before
        if position ~= nil and position < before then
            for k = 0, added - 1 do
                if o.take then reaper.TakeFX_CopyToTake(o.take, before + k, o.take, position + k, true)
                else reaper.TrackFX_CopyToTrack(o.track, before + k, o.track, position + k, true) end
            end
            first = position
        end
        local fx = as_array({})
        for k = 0, added - 1 do fx[#fx + 1] = {fx_index = first + k, name = fx_name(o, first + k)} end
        return {ok = true, name = n, fx = fx}
    end

    local function ListFXChains(name_contains)
        local names = list_named(resource_folder("FXChains"), ".RfxChain", "", {})
        table.sort(names, function(a, b) return a:lower() < b:lower() end)
        local out = as_array({})
        local needle = type(name_contains) == "string" and name_contains:lower() or ""
        for _, n in ipairs(names) do
            if needle == "" or n:lower():find(needle, 1, true) then
                out[#out + 1] = {name = n, loadable = not n:find("/", 1, true)}
            end
        end
        return {ok = true, chains = out}
    end

    local function without_items(chunk)
        local kept, depth, skip_until = {}, 0, nil
        for line in (chunk .. "\n"):gmatch("([^\n]*)\n") do
            local l = line:gsub("\r$", ""):match("^%s*(.-)%s*$")
            local opens, closes = l:sub(1, 1) == "<", l == ">"
            if skip_until then
                if opens then depth = depth + 1 elseif closes then depth = depth - 1 end
                if depth < skip_until then skip_until = nil end
            else
                if opens then
                    depth = depth + 1
                    if depth == 2 and (l == "<ITEM" or l:sub(1, 6) == "<ITEM ") then skip_until = 2 end
                elseif closes then
                    depth = depth - 1
                end
                if not skip_until then kept[#kept + 1] = line:gsub("\r$", "") end
            end
        end
        return table.concat(kept, "\n")
    end

    local function with_folder_depth(chunk, delta)
        local value = delta == 1 and "ISBUS 1 1" or (delta < 0 and ("ISBUS 2 " .. delta) or "ISBUS 0 0")
        local replaced, count = chunk:gsub("\nISBUS [^\r\n]*", "\n" .. value, 1)
        if count == 0 then replaced = chunk:gsub("\n", "\n" .. value .. "\n", 1) end
        return replaced
    end

    local function SaveTrackTemplate(indices, name, include_items, overwrite)
        local listed, err = listed_tracks(indices, false)
        if not listed then return fail(err) end
        local n, nerr = check_name(name, ".RTrackTemplate", true)
        if not n then return fail(nerr) end
        local include, order = {}, {}
        local total = reaper.CountTracks(0)
        for _, entry in ipairs(listed) do
            include[entry.index] = true
            if reaper.GetMediaTrackInfo_Value(entry.track, "I_FOLDERDEPTH") == 1 then
                local level = 1
                local i = entry.index + 1
                while level > 0 and i < total do
                    include[i] = true
                    level = level + reaper.GetMediaTrackInfo_Value(reaper.GetTrack(0, i), "I_FOLDERDEPTH")
                    i = i + 1
                end
            end
        end
        for i = 0, total - 1 do if include[i] then order[#order + 1] = i end end
        local chunks, running = {}, 0
        for k, i in ipairs(order) do
            local tr = reaper.GetTrack(0, i)
            local _, chunk = reaper.GetTrackStateChunk(tr, "", false)
            if not include_items then chunk = without_items(chunk) end
            local delta = math.floor(reaper.GetMediaTrackInfo_Value(tr, "I_FOLDERDEPTH"))
            if k == #order then delta = -running
            elseif running + delta < 0 then delta = -running end
            if delta > 1 then delta = 1 end
            running = running + delta
            chunks[#chunks + 1] = with_folder_depth(chunk, delta)
        end
        local folder = resource_folder("TrackTemplates")
        local path = folder .. "/" .. n .. ".RTrackTemplate"
        reaper.RecursiveCreateDirectory(path:match("^(.*)/[^/]*$"), 0)
        if file_size(path) and not overwrite then
            return fail("A track template named " .. n .. " already exists. Pass overwrite=true to replace it.")
        end
        local f = io.open(path, "w")
        if not f then return fail("Could not write " .. path) end
        f:write(table.concat(chunks, "\n"), "\n")
        f:close()
        local names = as_array({})
        for _, i in ipairs(order) do names[#names + 1] = track_display_name(reaper.GetTrack(0, i)) end
        return {ok = true, name = n, tracks = names}
    end

    local function ApplyTrackTemplate(name, after_index)
        local n, nerr = check_name(name, ".RTrackTemplate", true)
        if not n then return fail(nerr) end
        local path = resource_folder("TrackTemplates") .. "/" .. n .. ".RTrackTemplate"
        if not file_size(path) then
            return fail("No track template named " .. n .. ". list_track_templates lists the saved templates.")
        end
        local total = reaper.CountTracks(0)
        if after_index == -2 then after_index = nil end
        if after_index ~= nil and (not whole(after_index) or after_index < -1 or after_index >= total) then
            return fail("after_track_index must be from -1 to " .. (total - 1) .. " (got " .. tostring(after_index) .. ")")
        end
        if after_index == nil then after_index = total - 1 end
        local before, selection = {}, {}
        for i = 0, total - 1 do
            local t = reaper.GetTrack(0, i)
            before[reaper.GetTrackGUID(t)] = true
            selection[#selection + 1] = {t, reaper.IsTrackSelected(t)}
            reaper.SetTrackSelected(t, false)
        end
        local following = after_index + 1 < total and reaper.GetTrack(0, after_index + 1) or nil
        if after_index >= 0 then
            reaper.SetTrackSelected(reaper.GetTrack(0, after_index), true)
            reaper.Main_OnCommand(40914, 0)
        end
        reaper.Main_openProject(path)
        local added = {}
        for i = 0, reaper.CountTracks(0) - 1 do
            local t = reaper.GetTrack(0, i)
            if not before[reaper.GetTrackGUID(t)] then added[#added + 1] = t end
        end
        if #added > 0 then
            local first = math.floor(reaper.GetMediaTrackInfo_Value(added[1], "IP_TRACKNUMBER")) - 1
            local want
            if after_index == -1 then want = 0
            elseif following then want = math.floor(reaper.GetMediaTrackInfo_Value(following, "IP_TRACKNUMBER")) - 1
            else want = reaper.CountTracks(0) end
            local expected = want
            if following and after_index >= 0 then expected = want - #added end
            if after_index >= 0 and not following then expected = reaper.CountTracks(0) - #added end
            if first ~= expected then
                for i = 0, reaper.CountTracks(0) - 1 do reaper.SetTrackSelected(reaper.GetTrack(0, i), false) end
                for _, t in ipairs(added) do reaper.SetTrackSelected(t, true) end
                reaper.ReorderSelectedTracks(want, 0)
            end
        end
        for i = 0, reaper.CountTracks(0) - 1 do reaper.SetTrackSelected(reaper.GetTrack(0, i), false) end
        for _, e in ipairs(selection) do
            if reaper.ValidatePtr2(0, e[1], "MediaTrack*") then reaper.SetTrackSelected(e[1], e[2]) end
        end
        if #added == 0 then return fail("REAPER did not add any track from " .. n) end
        local tracks = as_array({})
        for _, t in ipairs(added) do
            tracks[#tracks + 1] = {track_index = math.floor(reaper.GetMediaTrackInfo_Value(t, "IP_TRACKNUMBER")) - 1,
                                   name = track_display_name(t)}
        end
        table.sort(tracks, function(a, b) return a.track_index < b.track_index end)
        return {ok = true, name = n, tracks = tracks}
    end

    local function ListTrackTemplates(name_contains)
        local names = list_named(resource_folder("TrackTemplates"), ".RTrackTemplate", "", {})
        table.sort(names, function(a, b) return a:lower() < b:lower() end)
        local out = as_array({})
        local needle = type(name_contains) == "string" and name_contains:lower() or ""
        for _, n in ipairs(names) do
            if needle == "" or n:lower():find(needle, 1, true) then out[#out + 1] = n end
        end
        return {ok = true, templates = out}
    end

    local function MeasureTracks(s)
        s = settings_of(s)
        if type(s.tracks) == "table" then
            local rest, wanted = {}, 0
            for _, index in ipairs(s.tracks) do
                if index == -1 then wanted = wanted + 1 else rest[#rest + 1] = index end
            end
            if wanted > 1 then return fail("Track -1 is listed twice") end
            if wanted == 1 then
                local range_err = check_range(s)
                if range_err then return fail(range_err) end
                local result = {ok = true, tracks = as_array({})}
                if #rest > 0 then
                    local others = {}
                    for key, value in pairs(s) do others[key] = value end
                    others.tracks = rest
                    result = DSL_FUNCTIONS.MeasureTracks(others)
                    if not result.ok then return result end
                end
                local measure = s.spectrum and DSL_FUNCTIONS.MeasureMix or function(from, to, audible_db)
                    return DSL_FUNCTIONS.MeasureLoudness(-1, -1, from, to, audible_db)
                end
                local mix = measure(s.start_time or -1, s.end_time or -1, s.audible_db)
                if not mix.ok then return mix end
                mix.ok, mix.track_index, mix.name = nil, -1, "MASTER"
                if result.missing_files == nil then result.missing_files = mix.missing_files end
                mix.missing_files = nil
                table.insert(result.tracks, 1, mix)
                return result
            end
        end
        local err = check_range(s)
        if err then return fail(err) end
        local chosen
        if s.tracks then
            local listed, lerr = listed_tracks(s.tracks, false)
            if not listed then return fail(lerr) end
            chosen = listed
        else
            chosen = {}
            for i = 0, reaper.CountTracks(0) - 1 do
                local t = reaper.GetTrack(0, i)
                if track_display_name(t) ~= MEASURE_HELPER_NAME then chosen[#chosen + 1] = {index = i, track = t} end
            end
            if #chosen == 0 then return fail("The project has no tracks") end
        end
        table.sort(chosen, function(a, b) return a.index < b.index end)
        local ranged = s.start_time ~= nil
        if not ranged and reaper.GetProjectLength(0) <= 0 then return fail("Nothing to measure: the project is empty") end
        local play = reaper.GetPlayState()
        if play & 1 == 1 or play & 4 == 4 then
            return fail("Stop playback first: measuring runs a render dry run of the project")
        end
        bring_media_online()
        local missing_files = missing_media()
        local master = reaper.GetMasterTrack(0)
        local saved = {tracks = {}}
        for i = 0, reaper.CountTracks(0) - 1 do
            local t = reaper.GetTrack(0, i)
            saved.tracks[#saved.tracks + 1] = {t, reaper.IsTrackSelected(t)}
        end
        saved.master_selected = reaper.IsTrackSelected(master)
        saved.ts_start, saved.ts_end = reaper.GetSet_LoopTimeRange2(0, false, false, 0, 0, false)
        saved.loop_start, saved.loop_end = reaper.GetSet_LoopTimeRange2(0, false, true, 0, 0, false)
        saved.cursor = reaper.GetCursorPosition()
        local helpers = {}

        local function run()
            for _, e in ipairs(saved.tracks) do reaper.SetTrackSelected(e[1], false) end
            reaper.SetTrackSelected(master, false)
            if ranged then reaper.GetSet_LoopTimeRange2(0, true, false, s.start_time, s.end_time, false) end
            local rel = analyzer_path()
            local note
            if not rel then
                note = "The TwelveTake MCP Analyzer is not installed, so true peak, playing time and the spectrum are unavailable. " .. ANALYZER_HINT
            end
            local need_helpers = rel ~= nil
            for _, c in ipairs(chosen) do
                c.heard_only = audible.has_unheard_channels(c.track)
                need_helpers = need_helpers or c.heard_only
            end
            if need_helpers then
                for k, c in ipairs(chosen) do
                    reaper.InsertTrackAtIndex(k - 1, false)
                    helpers[k] = reaper.GetTrack(0, k - 1)
                    audible.listen_in(helpers[k], c.track)
                end
            end
            if rel then
                reaper.gmem_attach(ANALYZER_GMEM)
                for k, helper in ipairs(helpers) do
                    if add_analyzer_quietly(helper, rel, k - 1) < 0 then
                        note = "The TwelveTake MCP Analyzer could not be loaded. " .. ANALYZER_HINT
                        break
                    end
                    if reaper.TrackFX_GetParam(helper, 0, 0) ~= ANALYZER_PROTOCOL then
                        note = "The installed TwelveTake MCP Analyzer does not match this bridge. " .. ANALYZER_HINT
                        break
                    end
                    local base = (k - 1) * audible.block
                    for i = 0, ANALYZER_BIN_BASE + 3 * ANALYZER_BINS do reaper.gmem_write(base + i, 0) end
                    reaper.gmem_write(base + 20, 10 ^ ((finite(s.audible_db) and s.audible_db or audible.default_db) / 10))
                    reaper.gmem_write(base + 21, audible.window_s)
                    reaper.gmem_write(base + 17, reaper.time_precise() + k)
                    reaper.gmem_write(base, 1)
                end
            end
            for _, c in ipairs(chosen) do reaper.SetTrackSelected(c.track, true) end
            local action = ranged and "42439" or "42438"
            local text = audible.dry_run_stats(action)
            if rel then
                for k = 1, #helpers do reaper.gmem_write((k - 1) * audible.block, 0) end
            end
            local entries = parse_render_stats(text)
            local offset = #helpers
            if #entries ~= offset + #chosen then
                return nil, fail("REAPER returned " .. #entries .. " measurements for " .. #chosen .. " tracks")
            end
            local list = as_array({})
            local use_analyzer = rel and not note
            for k, c in ipairs(chosen) do
                local stats = entries[c.heard_only and k or offset + k]
                local raw
                local track_note = nil
                if use_analyzer then
                    raw = read_analyzer((k - 1) * audible.block)
                    if not raw.ran then
                        track_note = "The analyzer did not run for this track."
                        raw = nil
                    elseif finite(stats.PEAK) then
                        local seen = db_amp(raw.peak)
                        if not seen or math.abs(seen - stats.PEAK) > 0.05 then
                            track_note = "The analyzer's view differs from REAPER's by " .. tostring(round_to((seen or -999) - stats.PEAK, 2)) .. " dB, so true peak and the spectrum are approximate."
                        end
                    end
                end
                local m = {target = "track", stats = stats, analyzer = raw, gain = 1, note = track_note,
                           audible_db = s.audible_db}
                local out = audible.loudness_out(m)
                if s.spectrum and raw and not out.silent then
                    local sp = audible.spectrum_out(m)
                    for _, key in ipairs({"rms_dbfs", "bands", "centroid_hz", "tilt_db_per_octave", "low_correlation",
                                          "correlation", "side_to_mid_db", "balance_db", "note"}) do
                        out[key] = sp[key]
                    end
                end
                out.ok, out.target, out.missing_files = nil, nil, nil
                out.track_index = c.index
                out.name = track_display_name(c.track)
                list[#list + 1] = out
            end
            return {ok = true, tracks = list, note = note, missing_files = missing_files}
        end

        local function restore()
            for _, h in ipairs(helpers) do
                if reaper.ValidatePtr2(0, h, "MediaTrack*") then reaper.DeleteTrack(h) end
            end
            for _, e in ipairs(saved.tracks) do reaper.SetTrackSelected(e[1], e[2]) end
            reaper.SetTrackSelected(master, saved.master_selected)
            reaper.GetSet_LoopTimeRange2(0, true, false, saved.ts_start, saved.ts_end, false)
            reaper.GetSet_LoopTimeRange2(0, true, true, saved.loop_start, saved.loop_end, false)
            reaper.SetEditCurPos(saved.cursor, false, false)
        end

        reaper.PreventUIRefresh(1)
        local ok, result, rerr = pcall(run)
        restore()
        reaper.PreventUIRefresh(-1)
        reaper.UpdateArrange()
        if not ok then return fail("Measurement failed: " .. tostring(result)) end
        return result or rerr
    end

    local function AddRegions(list)
        if type(list) ~= "table" or #list == 0 then return fail("regions must list at least one region") end
        local planned = {}
        for k, r in ipairs(list) do
            if type(r) ~= "table" then return fail("Region " .. k .. " must be an object") end
            local start_t, end_t
            if r.start_bar ~= nil or r.end_bar ~= nil then
                if r.start ~= nil or r["end"] ~= nil then return fail("Region " .. k .. ": give bars or seconds, not both") end
                local err = check_bar(r.start_bar, "start_bar") or check_bar(r.end_bar, "end_bar")
                if err then return fail("Region " .. k .. ": " .. err) end
                if r.end_bar < r.start_bar then return fail("Region " .. k .. ": end_bar is before start_bar") end
                start_t = time_of_bar(r.start_bar)
                end_t = time_of_bar(r.end_bar + 1)
            else
                start_t, end_t = r.start, r["end"]
                if not finite(start_t) or not finite(end_t) or start_t < 0 or end_t <= start_t then
                    return fail("Region " .. k .. ": end must be later than start, and both 0 or more seconds")
                end
            end
            planned[k] = {name = r.name and tostring(r.name) or "", start = start_t, ["end"] = end_t,
                          color = whole(r.color) and r.color or 0, start_bar = r.start_bar, end_bar = r.end_bar}
        end
        local out = as_array({})
        for _, p in ipairs(planned) do
            local number = reaper.AddProjectMarker2(0, true, p.start, p["end"], p.name, -1, p.color)
            out[#out + 1] = {index = number, name = p.name, start = round_to(p.start, 6), ["end"] = round_to(p["end"], 6),
                             start_bar = p.start_bar, end_bar = p.end_bar}
        end
        reaper.UpdateTimeline()
        return {ok = true, regions = out}
    end

    local function pitch_name(p)
        return NOTE_NAMES[p % 12 + 1] .. tostring(math.floor(p / 12) - 1)
    end

    local function MidiByBar(track_index, s)
        s = settings_of(s)
        local item_index, start_bar, end_bar, drum_names = s.item_index, s.start_bar, s.end_bar, s.drum_names or "auto"
        local track = whole(track_index) and track_index >= 0 and reaper.GetTrack(0, track_index) or nil
        if not track then return fail("Track not found at index " .. tostring(track_index)) end
        if drum_names ~= "auto" and drum_names ~= "gm" and drum_names ~= "none" then
            return fail("drum_names must be auto, gm or none (got " .. tostring(drum_names) .. ")")
        end
        if start_bar ~= nil then local e = check_bar(start_bar, "start_bar") if e then return fail(e) end end
        if end_bar ~= nil then local e = check_bar(end_bar, "end_bar") if e then return fail(e) end end
        local items = {}
        if item_index ~= nil and item_index ~= -1 then
            local item = whole(item_index) and item_index >= 0 and reaper.GetTrackMediaItem(track, item_index) or nil
            if not item then return fail("Media item not found at index " .. tostring(item_index)) end
            local take = reaper.GetActiveTake(item)
            if not take or not reaper.TakeIsMIDI(take) then return fail("Item " .. item_index .. " is not a MIDI item") end
            items[1] = {item = item, take = take}
        else
            for i = 0, reaper.CountTrackMediaItems(track) - 1 do
                local item = reaper.GetTrackMediaItem(track, i)
                local take = reaper.GetActiveTake(item)
                if take and reaper.TakeIsMIDI(take) then items[#items + 1] = {item = item, take = take} end
            end
            if #items == 0 then return fail("Track " .. track_index .. " has no MIDI items") end
        end
        local offset = bar_offset()
        local bars, first, last, total = {}, nil, nil, 0
        local names = {}
        local function label(pitch, chan)
            if names[pitch] ~= nil then return names[pitch] or nil end
            local name
            if drum_names ~= "none" then
                local own = reaper.GetTrackMIDINoteNameEx(0, track, pitch, chan)
                if own and own ~= "" then name = own
                elseif drum_names == "gm" or chan == 9 then name = GM_DRUMS[pitch] end
            end
            names[pitch] = name or false
            return name
        end
        for _, e in ipairs(items) do
            local pos = reaper.GetMediaItemInfo_Value(e.item, "D_POSITION")
            local stop = pos + reaper.GetMediaItemInfo_Value(e.item, "D_LENGTH")
            local _, count = reaper.MIDI_CountEvts(e.take)
            for i = 0, count - 1 do
                local ok, _, muted, sppq, _, chan, pitch, vel = reaper.MIDI_GetNote(e.take, i)
                if ok and not muted then
                    local t = reaper.MIDI_GetProjTimeFromPPQPos(e.take, sppq)
                    if t >= pos - 1e-9 and t < stop - 1e-9 then
                        local _, measures = reaper.TimeMap2_timeToBeats(0, t)
                        local bar = math.floor(measures) + 1 + offset
                        if (start_bar == nil or bar >= start_bar) and (end_bar == nil or bar <= end_bar) then
                            local b = bars[bar]
                            if not b then
                                b = {notes = 0, vel = 0, pitches = {}}
                                bars[bar] = b
                            end
                            b.notes = b.notes + 1
                            b.vel = b.vel + vel
                            local p = b.pitches[pitch]
                            if not p then
                                p = {count = 0, name = label(pitch, chan)}
                                b.pitches[pitch] = p
                            end
                            p.count = p.count + 1
                            total = total + 1
                            if not first or bar < first then first = bar end
                            if not last or bar > last then last = bar end
                        end
                    end
                end
            end
        end
        local out, changes = as_array({}), as_array({})
        if not first then
            return {ok = true, track_index = track_index, notes = 0, bars = out, changes = changes}
        end
        local previous = nil
        for bar = first, last do
            local b = bars[bar]
            local entry = {bar = bar, notes = b and b.notes or 0}
            local set = {}
            if b then
                local list = as_array({})
                local lo, hi
                for pitch, p in pairs(b.pitches) do
                    list[#list + 1] = {pitch = pitch, name = p.name, count = p.count}
                    set[pitch] = p.name or pitch_name(pitch)
                    if not lo or pitch < lo then lo = pitch end
                    if not hi or pitch > hi then hi = pitch end
                end
                table.sort(list, function(x, y) return x.pitch < y.pitch end)
                entry.pitches = list
                entry.low, entry.high = lo, hi
                entry.low_name, entry.high_name = pitch_name(lo), pitch_name(hi)
                entry.velocity = math.floor(b.vel / b.notes + 0.5)
            end
            if previous then
                local added, removed = as_array({}), as_array({})
                for pitch, name in pairs(set) do if not previous[pitch] then added[#added + 1] = {pitch, name} end end
                for pitch, name in pairs(previous) do if not set[pitch] then removed[#removed + 1] = {pitch, name} end end
                if #added > 0 or #removed > 0 then
                    local function names_of(l)
                        table.sort(l, function(x, y) return x[1] < y[1] end)
                        local r = as_array({})
                        for _, v in ipairs(l) do r[#r + 1] = v[2] end
                        return r
                    end
                    changes[#changes + 1] = {bar = bar, added = names_of(added), removed = names_of(removed)}
                end
            end
            previous = set
            out[#out + 1] = entry
        end
        return {ok = true, track_index = track_index, notes = total, bars = out, changes = changes}
    end

    DSL_FUNCTIONS.AddTempoMarker = AddTempoMarker
    DSL_FUNCTIONS.SetTempoMarker = SetTempoMarker
    DSL_FUNCTIONS.DeleteTempoMarker = DeleteTempoMarker
    DSL_FUNCTIONS.ConvertPosition = ConvertPosition
    DSL_FUNCTIONS.SetMetronome = SetMetronome
    DSL_FUNCTIONS.SetRippleEditing = SetRippleEditing
    DSL_FUNCTIONS.RenderStems = RenderStems
    DSL_FUNCTIONS.RenderRegions = RenderRegions
    DSL_FUNCTIONS.GetRenderMetadata = GetRenderMetadata
    DSL_FUNCTIONS.SetRenderMetadata = SetRenderMetadata
    DSL_FUNCTIONS.SaveFXChain = SaveFXChain
    DSL_FUNCTIONS.LoadFXChain = LoadFXChain
    DSL_FUNCTIONS.ListFXChains = ListFXChains
    DSL_FUNCTIONS.SaveTrackTemplate = SaveTrackTemplate
    DSL_FUNCTIONS.ApplyTrackTemplate = ApplyTrackTemplate
    DSL_FUNCTIONS.ListTrackTemplates = ListTrackTemplates
    DSL_FUNCTIONS.MeasureTracks = MeasureTracks
    DSL_FUNCTIONS.AddRegions = AddRegions
    DSL_FUNCTIONS.MidiByBar = MidiByBar
    DSL_FUNCTIONS.TempoMap = function() return {ok = true, tempo_markers = tempo_list()} end
    end
    install()
end

-- MIDI controller events (1.14.0)

do
    local POLY, CC, PROGRAM, PRESSURE, BEND = 0xA0, 0xB0, 0xC0, 0xD0, 0xE0
    local BANK_MSB, BANK_LSB = 0, 32
    local BEND_CENTER, BEND_MAX = 8192, 16383
    local BEZIER = 5

    local function round(x)
        return math.floor(x + 0.5)
    end

    local function event_key(e)
        if e.status == CC or e.status == POLY then
            return e.status .. ":" .. e.chan .. ":" .. e.m2
        end
        return e.status .. ":" .. e.chan
    end

    local function spot_key(e)
        return event_key(e) .. "@" .. round(e.ppq)
    end

    local function read_events(take)
        local _, _, count = reaper.MIDI_CountEvts(take)
        local out = {}
        for i = 0, count - 1 do
            local ok, sel, mut, ppq, status, chan, m2, m3 = reaper.MIDI_GetCC(take, i)
            if ok then
                local shape, tension = 0, 0
                if reaper.MIDI_GetCCShape then
                    local _, s, t = reaper.MIDI_GetCCShape(take, i)
                    shape, tension = s or 0, t or 0
                end
                out[#out + 1] = {index = i, ppq = ppq, status = math.floor(status), chan = math.floor(chan),
                                 m2 = math.floor(m2), m3 = math.floor(m3), selected = sel, muted = mut,
                                 shape = math.floor(shape), tension = tension}
            end
        end
        return out
    end

    local function open_take(track_index, item_index)
        local take, err = resolve_midi_take(track_index, item_index)
        if not take then return nil, err end
        local item = reaper.GetMediaItemTake_Item(take)
        local ctx = midi_ctx(take, item)
        if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
            return nil, "Could not determine PPQ-per-quarter-note for take"
        end
        return take, nil, ctx
    end

    local function describe(take, ctx, e)
        local beat = reaper.MIDI_GetProjQNFromPPQPos(take, e.ppq) - ctx.item_start_qn
        return {index = e.index, status = e.status, channel = e.chan, m2 = e.m2, m3 = e.m3,
                beat = round(beat * 1e6) / 1e6, time = reaper.MIDI_GetProjTimeFromPPQPos(take, e.ppq),
                shape = e.shape, tension = e.shape == BEZIER and e.tension or nil,
                selected = e.selected, muted = e.muted}
    end

    local function describe_all(take, ctx, events)
        local out = as_array({})
        for _, e in ipairs(events) do out[#out + 1] = describe(take, ctx, e) end
        return out
    end

    local function matches(e, filt, ctx)
        if filt.statuses then
            local found = false
            for _, s in ipairs(filt.statuses) do found = found or s == e.status end
            if not found then return false end
        end
        if filt.cc and (e.status ~= CC or e.m2 ~= filt.cc) then return false end
        if filt.channel and e.chan ~= filt.channel then return false end
        local at = round(e.ppq)
        if filt.start_beat and at < round(ctx.item_start_ppq + filt.start_beat * ctx.ppq_per_qn) then return false end
        if filt.end_beat and at > round(ctx.item_start_ppq + filt.end_beat * ctx.ppq_per_qn) then return false end
        return true
    end

    local function shapes_missing(shape)
        if shape and shape ~= 0 and not reaper.MIDI_SetCCShape then
            return "This version of REAPER does not support CC curves. Update REAPER, or use shape \"square\"."
        end
    end

    local function edit_take(take, write)
        local got, before = reaper.MIDI_GetAllEvts(take, "")
        local ok, err = pcall(write)
        if ok then return true end
        if got then
            reaper.MIDI_SetAllEvts(take, before)
            reaper.MIDI_Sort(take)
        end
        return false, "REAPER did not accept the events, and the item was left as it was: " .. tostring(err)
    end

    local function delete_indices(take, indices)
        table.sort(indices, function(a, b) return a > b end)
        for _, i in ipairs(indices) do
            if not reaper.MIDI_DeleteCC(take, i) then error("could not delete event " .. i, 0) end
        end
    end

    local function keep_last_at_each_spot(targets)
        local last, kept = {}, {}
        for i, t in ipairs(targets) do last[spot_key(t)] = i end
        for i, t in ipairs(targets) do
            if last[spot_key(t)] == i then kept[#kept + 1] = t end
        end
        return kept
    end

    local function replaced_by(targets, existing, span)
        local spots, keys = {}, {}
        local lo, hi
        for _, t in ipairs(targets) do
            local at = round(t.ppq)
            spots[spot_key(t)] = true
            keys[event_key(t)] = true
            lo, hi = math.min(lo or at, at), math.max(hi or at, at)
            if t.status == PROGRAM then
                spots[spot_key({status = CC, chan = t.chan, m2 = BANK_MSB, ppq = t.ppq})] = true
                spots[spot_key({status = CC, chan = t.chan, m2 = BANK_LSB, ppq = t.ppq})] = true
            end
        end
        local doomed = {}
        for _, e in ipairs(existing) do
            local at = round(e.ppq)
            if spots[spot_key(e)] or (span and keys[event_key(e)] and at >= lo and at <= hi) then
                doomed[#doomed + 1] = e.index
            end
        end
        return doomed
    end

    function DSL_FUNCTIONS.AddMIDIEvents(track_index, item_index, events, replace, span)
        local take, err, ctx = open_take(track_index, item_index)
        if not take then return {ok = false, error = err} end
        local targets, past_end = {}, 0
        for _, e in ipairs(events or {}) do
            local missing = shapes_missing(e.shape)
            if missing then return {ok = false, error = missing} end
            targets[#targets + 1] = {status = e.status, chan = e.channel, m2 = e.m2, m3 = e.m3,
                                     shape = e.shape or 0, tension = e.tension or 0,
                                     ppq = round(ctx.item_start_ppq + e.beat * ctx.ppq_per_qn)}
        end
        local doomed = {}
        if replace ~= false then
            targets = keep_last_at_each_spot(targets)
            doomed = replaced_by(targets, read_events(take), span)
        end
        local written = {}
        local ok, why = edit_take(take, function()
            reaper.MIDI_DisableSort(take)
            delete_indices(take, doomed)
            for _, t in ipairs(targets) do
                if t.ppq > round(ctx.item_end_ppq) then past_end = past_end + 1 end
                if not reaper.MIDI_InsertCC(take, false, false, t.ppq, t.status, t.chan, t.m2, t.m3) then
                    error("an event was refused", 0)
                end
            end
            reaper.MIDI_Sort(take)
            local at_spot = {}
            for _, e in ipairs(read_events(take)) do
                local key = spot_key(e) .. "=" .. e.m2 .. "," .. e.m3
                at_spot[key] = at_spot[key] or {}
                table.insert(at_spot[key], e)
            end
            for _, t in ipairs(targets) do
                local e = table.remove(at_spot[spot_key(t) .. "=" .. t.m2 .. "," .. t.m3] or {})
                if not e then error("an event could not be read back", 0) end
                if reaper.MIDI_SetCCShape then
                    reaper.MIDI_SetCCShape(take, e.index, t.shape, t.tension, true)
                    e.shape, e.tension = t.shape, t.tension
                end
                written[#written + 1] = e
            end
            reaper.MIDI_Sort(take)
        end)
        if not ok then return {ok = false, error = why} end
        table.sort(written, function(a, b) return a.index < b.index end)
        return {ok = true, events_added = #targets, replaced = #doomed, past_item_end = past_end,
                events = describe_all(take, ctx, written)}
    end

    function DSL_FUNCTIONS.GetMIDIEvents(track_index, item_index, filt)
        local take, err, ctx = open_take(track_index, item_index)
        if not take then return {ok = false, error = err} end
        local found = {}
        for _, e in ipairs(read_events(take)) do
            if matches(e, filt or {}, ctx) then found[#found + 1] = e end
        end
        return {ok = true, events = describe_all(take, ctx, found)}
    end

    function DSL_FUNCTIONS.DeleteMIDIEvents(track_index, item_index, filt)
        local take, err, ctx = open_take(track_index, item_index)
        if not take then return {ok = false, error = err} end
        local doomed = {}
        for _, e in ipairs(read_events(take)) do
            if matches(e, filt or {}, ctx) then doomed[#doomed + 1] = e.index end
        end
        local ok, why = edit_take(take, function()
            delete_indices(take, doomed)
            if #doomed > 0 then reaper.MIDI_Sort(take) end
        end)
        if not ok then return {ok = false, error = why} end
        return {ok = true, events_deleted = #doomed}
    end

    local function apply_value(e, value, bend_range)
        if e.status == BEND then
            if math.abs(value) > bend_range then
                return "value is in semitones for a pitch bend and must be within bend_range (" .. bend_range .. ")"
            end
            local raw = math.min(round(value / bend_range * BEND_CENTER) + BEND_CENTER, BEND_MAX)
            e.m2, e.m3 = raw % 128, math.floor(raw / 128)
            return
        end
        if value ~= math.floor(value) or value < 0 or value > 127 then
            return "value must be a whole number from 0 to 127"
        end
        if e.status == CC or e.status == POLY then e.m3 = math.floor(value) else e.m2 = math.floor(value) end
    end

    function DSL_FUNCTIONS.SetMIDIEvent(track_index, item_index, event_index, edits, replace)
        local take, err, ctx = open_take(track_index, item_index)
        if not take then return {ok = false, error = err} end
        local events = read_events(take)
        local e
        for _, candidate in ipairs(events) do
            if candidate.index == event_index then e = candidate end
        end
        if not e then
            return {ok = false, error = "No event at index " .. tostring(event_index) .. " (the item has " .. #events .. ")"}
        end
        if edits.value then
            local bad = apply_value(e, edits.value, edits.bend_range)
            if bad then return {ok = false, error = bad} end
        end
        if edits.shape then
            local bad = e.status == PROGRAM and "A program change has no shape" or shapes_missing(edits.shape)
            if bad then return {ok = false, error = bad} end
            e.shape = edits.shape
        end
        if edits.tension then e.tension = edits.tension end
        if edits.channel then e.chan = edits.channel end
        if edits.beat then e.ppq = round(ctx.item_start_ppq + edits.beat * ctx.ppq_per_qn) end
        local doomed = {}
        if replace ~= false and (edits.beat or edits.channel) then
            for _, other in ipairs(events) do
                if other ~= e and spot_key(other) == spot_key(e) then doomed[#doomed + 1] = other.index end
            end
        end
        local result
        local ok, why = edit_take(take, function()
            if not reaper.MIDI_SetCC(take, e.index, nil, nil, e.ppq, e.status, e.chan, e.m2, e.m3, true) then
                error("the event was refused", 0)
            end
            if reaper.MIDI_SetCCShape then
                reaper.MIDI_SetCCShape(take, e.index, e.shape, e.tension, true)
            end
            delete_indices(take, doomed)
            reaper.MIDI_Sort(take)
            for _, now in ipairs(read_events(take)) do
                if spot_key(now) == spot_key(e) and now.m2 == e.m2 and now.m3 == e.m3 then result = now end
            end
        end)
        if not ok then return {ok = false, error = why} end
        return {ok = true, replaced = #doomed, past_item_end = e.ppq > round(ctx.item_end_ppq) and 1 or 0,
                events = describe_all(take, ctx, {result})}
    end
end

-- Scan the mailbox with ONE directory enumeration per tick: collect the request
-- slots that actually have a file on disk, plus every response file present (for
-- the reaper below). This replaced a fixed 1000-probe io.open scan that cost 26.8%
-- of a core while completely idle (#13, measured at 31.3 Hz).
--
-- History, because this exact change was reverted once (331d12f): enumeration makes
-- the per-tick cost O(files in the directory), and in 1.6.1 nothing bounded that
-- directory — orphaned response_N.json files from timed-out calls piled up across
-- sessions and round trips degraded 0.07s -> 0.53s with 60 stale files. Two bounds
-- now hold it down: the server sweeps aged responses at startup
-- (sweep_orphaned_responses), and this bridge reaps responses nobody claimed
-- (reap_abandoned_responses below), so the directory stays small even against a
-- pre-1.7.0 server that never sweeps.
local function scan_mailbox()
    reaper.EnumerateFiles(bridge_dir, -1) -- documented way to force a directory re-read
    local pending, responses = {}, {}
    local scan = 0
    local entry = reaper.EnumerateFiles(bridge_dir, scan)
    while entry do
        -- Keep the slot TEXT, not just its number. Running it through `tonumber` and
        -- then rebuilding the name loses zero padding, so request_007.json matched here,
        -- was looked for as request_7.json, and was never found: enumerated every tick
        -- forever, never answered, never deleted. Nothing removes such an entry (both
        -- cleanup paths only touch responses) and the poll's cost is linear in entry
        -- count, so one stranded name is a permanent tax. Confirmed live 2026-08-20.
        local slot = entry:match("^request_(%d+)%.json$")
        if slot then
            pending[#pending + 1] = {order = tonumber(slot), label = slot, name = entry}
        end
        if entry:match("^response_%d+%.json$") or entry:match("^response_%d+_%d+%.json$") then
            responses[#responses + 1] = entry
        end
        scan = scan + 1
        entry = reaper.EnumerateFiles(bridge_dir, scan)
    end
    -- Ascending slot order keeps multi-request ticks deterministic; the label breaks
    -- ties so request_7 and request_007 cannot swap places between ticks.
    table.sort(pending, function(a, b)
        if a.order ~= b.order then return a.order < b.order end
        return a.label < b.label
    end)
    return pending, responses
end

-- Reap abandoned responses. A server that times out abandons its response file; the
-- server-side startup sweep clears those, but only if the USER'S server half is new
-- enough to have it — the bridge is hand-deployed and outlives pip up/downgrades, so
-- a 1.7.0 bridge can face a pre-sweep server, and then nothing else bounds the
-- directory this bridge enumerates every tick (the exact 331d12f failure). So the
-- bridge bounds it itself: a response file continuously present for longer than
-- RESPONSE_ORPHAN_TTL has no live reader — every server gives up at FILE_TIMEOUT=5s
-- — and is deleted. Claimed responses vanish between sightings and are forgotten, so
-- the bookkeeping table stays as small as the directory.
local RESPONSE_ORPHAN_TTL = 30 -- seconds; far beyond any server's 5s transport timeout
local response_first_seen = {}
local function reap_abandoned_responses(responses)
    local now = os.time()
    local present = {}
    for _, name in ipairs(responses) do
        present[name] = true
        local first = response_first_seen[name]
        if not first then
            response_first_seen[name] = now
        elseif now - first > RESPONSE_ORPHAN_TTL then
            os.remove(bridge_dir .. name)
            response_first_seen[name] = nil
        end
    end
    for name in pairs(response_first_seen) do
        if not present[name] then response_first_seen[name] = nil end
    end
end

-- Main processing function
local function dispatch_call(fname, args)
    local response = {ok = false}
                    -- Handle all API functions
                                        if DSL_FUNCTIONS[fname] then
                        local result = DSL_FUNCTIONS[fname](table.unpack(args))
                        -- Copy all fields from result to response
                        for k, v in pairs(result) do
                            response[k] = v
                        end
                    
                    elseif fname == "InsertTrackAtIndex" then
                        if #args >= 2 then
                            reaper.InsertTrackAtIndex(args[1], args[2])
                            response.ok = true
                        else
                            response.error = "InsertTrackAtIndex requires 2 arguments"
                        end
                    
                    elseif fname == "CountTracks" then
                        local count = reaper.CountTracks(args[1] or 0)
                        response.ok = true
                        response.ret = count
                    
                    elseif fname == "GetAppVersion" then
                        local version = reaper.GetAppVersion()
                        response.ok = true
                        response.ret = version
                    
                    elseif fname == "GetTrack" then
                        if #args >= 2 then
                            local track = reaper.GetTrack(args[1], args[2])
                            response.ok = true
                            response.ret = track
                        else
                            response.error = "GetTrack requires 2 arguments"
                        end
                    
                    elseif fname == "CreateTrackSend" then
                        -- Create a send between two tracks
                        if #args >= 2 then
                            local src_track = nil
                            local dest_track = nil
                            
                            -- Handle source track
                            if type(args[1]) == "number" then
                                src_track = reaper.GetTrack(0, args[1])
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use source track pointer from previous call - use track index instead"
                                response.ok = false
                            elseif type(args[1]) == "userdata" then
                                src_track = args[1]
                            end
                            
                            -- Handle destination track
                            if src_track and type(args[2]) == "number" then
                                dest_track = reaper.GetTrack(0, args[2])
                            elseif src_track and type(args[2]) == "table" and args[2].__ptr then
                                response.error = "Cannot use destination track pointer from previous call - use track index instead"
                                response.ok = false
                                src_track = nil  -- Clear to prevent partial operation
                            elseif src_track and type(args[2]) == "userdata" then
                                dest_track = args[2]
                            end
                            
                            if src_track and dest_track then
                                local send_idx = reaper.CreateTrackSend(src_track, dest_track)
                                response.ok = send_idx >= 0
                                response.ret = send_idx
                                if response.ok then
                                    response.send_index = send_idx
                                    for key, value in pairs(type(args[3]) == "table" and args[3] or {}) do
                                        reaper.SetTrackSendInfo_Value(src_track, 0, send_idx, key, value)
                                    end
                                else
                                    response.error = "REAPER did not create the send"
                                end
                            elseif not src_track then
                                if not response.error then
                                    response.error = "Source track not found"
                                end
                                response.ok = false
                            else
                                if not response.error then
                                    response.error = "Destination track not found"
                                end
                                response.ok = false
                            end
                        else
                            response.error = "CreateTrackSend requires 2 arguments (source_track, dest_track)"
                            response.ok = false
                        end
                    
                    elseif fname == "SetTrackSendUIVol" then
                        -- Set track send UI volume
                        if #args >= 4 then
                            local track = nil
                            
                            -- Handle track parameter
                            if type(args[1]) == "number" then
                                track = reaper.GetTrack(0, args[1])
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call - use track index instead"
                                response.ok = false
                            elseif type(args[1]) == "userdata" then
                                track = args[1]
                            end
                            
                            if track then
                                local send_idx = args[2]
                                local volume = args[3]
                                local relative = args[4]
                                
                                local result = reaper.SetTrackSendUIVol(track, send_idx, volume, relative)
                                response.ok = true
                                response.ret = result
                            else
                                if not response.error then
                                    response.error = "Track not found"
                                end
                                response.ok = false
                            end
                        else
                            response.error = "SetTrackSendUIVol requires 4 arguments (track, send_index, volume, relative)"
                            response.ok = false
                        end
                    
                    elseif fname == "SetTrackSendUIPan" then
                        -- Set track send UI pan
                        if #args >= 4 then
                            local track = nil
                            
                            -- Handle track parameter
                            if type(args[1]) == "number" then
                                track = reaper.GetTrack(0, args[1])
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call - use track index instead"
                                response.ok = false
                            elseif type(args[1]) == "userdata" then
                                track = args[1]
                            end
                            
                            if track then
                                local send_idx = args[2]
                                local pan = args[3]
                                local relative = args[4]
                                
                                local result = reaper.SetTrackSendUIPan(track, send_idx, pan, relative)
                                response.ok = true
                                response.ret = result
                            else
                                if not response.error then
                                    response.error = "Track not found"
                                end
                                response.ok = false
                            end
                        else
                            response.error = "SetTrackSendUIPan requires 4 arguments (track, send_index, pan, relative)"
                            response.ok = false
                        end
                    
                    elseif fname == "SetTrackSendInfo_Value" then
                        -- Set track send info value
                        if #args >= 5 then
                            local track = nil
                            
                            -- Handle track parameter
                            if type(args[1]) == "number" then
                                track = reaper.GetTrack(0, args[1])
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call - use track index instead"
                                response.ok = false
                            elseif type(args[1]) == "userdata" then
                                track = args[1]
                            end
                            
                            if track then
                                local category = args[2]
                                local send_idx = args[3]
                                local param_name = args[4]
                                local value = args[5]
                                
                                local result = reaper.SetTrackSendInfo_Value(track, category, send_idx, param_name, value)
                                response.ok = result
                                response.ret = result
                            else
                                if not response.error then
                                    response.error = "Track not found"
                                end
                                response.ok = false
                            end
                        else
                            response.error = "SetTrackSendInfo_Value requires 5 arguments (track, category, send_index, param_name, value)"
                            response.ok = false
                        end

                    elseif fname == "RemoveTrackSend" then
                        -- Remove a track send
                        if #args >= 3 then
                            local track = nil
                            if type(args[1]) == "number" then
                                track = reaper.GetTrack(0, args[1])
                            end
                            if track then
                                local category = args[2]
                                local send_idx = args[3]
                                local result = reaper.RemoveTrackSend(track, category, send_idx)
                                response.ok = result
                                response.ret = result
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "RemoveTrackSend requires 3 arguments (track_index, category, send_index)"
                            response.ok = false
                        end

                    elseif fname == "GetTrackNumSends" then
                        -- Get number of sends from a track
                        if #args >= 2 then
                            local track = nil
                            if type(args[1]) == "number" then
                                track = reaper.GetTrack(0, args[1])
                            end
                            if track then
                                local category = args[2]
                                local result = reaper.GetTrackNumSends(track, category)
                                response.ok = true
                                response.ret = result
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "GetTrackNumSends requires 2 arguments (track_index, category)"
                            response.ok = false
                        end

                    elseif fname == "GetFXChunk" then
                        if #args >= 2 then
                            local track
                            if args[1] == -1 then
                                track = reaper.GetMasterTrack(0)
                            else
                                track = reaper.GetTrack(0, args[1])
                            end
                            if track then
                                local retval, chunk = reaper.GetTrackStateChunk(track, "", false)
                                if retval and chunk then
                                    local fx_chunk, err = track_fx_block(chunk, args[2])
                                    if fx_chunk then
                                        response.ok = true
                                        response.chunk = fx_chunk
                                        response.fx_index = args[2]
                                    else
                                        response.ok = false
                                        response.error = err
                                    end
                                else
                                    response.ok = false
                                    response.error = "Could not get track state chunk"
                                end
                            else
                                response.ok = false
                                response.error = "Track not found"
                            end
                        else
                            response.error = "GetFXChunk requires 2 arguments (track_index, fx_index)"
                            response.ok = false
                        end

                    elseif fname == "InsertEnvelopePoint" then
                        -- Insert envelope point.
                        -- Primary convention (what the server sends):
                        --   (track_index, envelope_name, time, value, shape, tension, selected, noSort)
                        -- Legacy convention kept for compatibility: (envelope_userdata, time, value, ...)
                        if type(args[1]) == "number" and type(args[2]) == "string" then
                            local env, err, track = resolve_envelope(args[1], args[2])
                            local created = false
                            local moved, note
                            if not env and track and TRACK_ENVELOPE_ACTIONS[args[2]] then
                                local refusal = refuse_envelope_value(
                                    VOLUME_ENVELOPE_NAMES[args[2]] or false, args[4], args[9])
                                if refusal then
                                    err = refusal
                                else
                                    local before = track_control(track, args[2])
                                    env = create_track_envelope(track, args[2])
                                    created = env ~= nil
                                    if not created then
                                        err = "REAPER did not create the " .. args[2] .. " envelope on track " .. tostring(args[1])
                                            .. (args[2]:find("^Width") and ". REAPER offers it only when the track's pan mode is Stereo pan" or "")
                                    else
                                        local at = tonumber(args[3]) or 0
                                        moved, note = describe_moved_control(track, env, args[2], before, at < 0.000001)
                                        reaper.DeleteEnvelopePointRange(env, at - 0.000001, at + 0.000001)
                                    end
                                end
                            end
                            if env then
                                local result = insert_track_envelope_point(track, env,
                                    args[3], args[4], args[9], args[5], args[6], args[7])
                                if created and result.ok then
                                    result.envelope_created = true
                                    result.moved_from_track = moved
                                    result.note = note
                                end
                                for k, v in pairs(result) do response[k] = v end
                            else
                                response.error = err
                                response.ok = false
                            end
                        elseif type(args[1]) == "userdata" and #args >= 7 then
                            local result = reaper.InsertEnvelopePoint(
                                args[1], args[2], args[3], args[4], args[5], args[6], args[7])
                            response.ok = result
                            response.ret = result
                        else
                            response.error = "InsertEnvelopePoint requires (track_index, envelope_name, time, value, shape)"
                            response.ok = false
                        end
                    
                    elseif fname == "SetTrackSelected" then
                        if #args >= 2 then
                            local track = reaper.GetTrack(0, args[1])
                            if track then
                                reaper.SetTrackSelected(track, args[2])
                                response.ok = true
                            else
                                response.error = "Track not found"
                            end
                        else
                            response.error = "SetTrackSelected requires 2 arguments"
                        end
                    
                    elseif fname == "GetTrackName" then
                        if #args >= 1 then
                            local track = args[1]
                            -- Handle track index or pointer object
                            if type(args[1]) == "number" then
                                -- It's a track index
                                if args[1] == -1 then
                                    -- Special case for master track
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                                if not track then
                                    response.error = "Track not found at index " .. tostring(args[1])
                                    response.ok = false
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer object - we can't use it
                                response.error = "Cannot use track pointer from previous call - use track index instead"
                                response.ok = false
                                track = nil
                            elseif type(args[1]) == "userdata" then
                                -- It's already a track object
                                track = args[1]
                            end
                            
                            if track then
                                local retval, name = reaper.GetTrackName(track)
                                response.ok = true
                                response.ret = name
                            end
                        else
                            response.error = "GetTrackName requires 1 argument"
                        end
                    
                    elseif fname == "SetTrackName" then
                        if #args >= 2 then
                            local track = reaper.GetTrack(0, args[1])
                            if track then
                                reaper.GetSetMediaTrackInfo_String(track, "P_NAME", args[2], true)
                                response.ok = true
                            else
                                response.error = "Track not found"
                            end
                        else
                            response.error = "SetTrackName requires 2 arguments"
                        end
                    
                    elseif fname == "GetMasterTrack" then
                        local track = reaper.GetMasterTrack(args[1] or 0)
                        response.ok = true
                        response.ret = track
                    
                    elseif fname == "DeleteTrack" then
                        if args[1] then
                            -- Check if it's a track index or a pointer object
                            local track = nil
                            if type(args[1]) == "number" then
                                -- It's a track index
                                track = reaper.GetTrack(0, args[1])
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer object - we can't use it directly
                                -- For now, return an error
                                response.error = "Cannot use track pointer from previous call - use DeleteTrackByIndex instead"
                                response.ok = false
                            else
                                track = args[1]  -- Assume it's already a track
                            end
                            
                            if track then
                                reaper.DeleteTrack(track)
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "DeleteTrack requires track pointer or index"
                        end
                    
                    elseif fname == "DeleteTrackByIndex" then
                        if args[1] then
                            local track = reaper.GetTrack(0, args[1])
                            if track then
                                reaper.DeleteTrack(track)
                                response.ok = true
                            else
                                response.error = "Track not found at index " .. tostring(args[1])
                                response.ok = false
                            end
                        else
                            response.error = "DeleteTrackByIndex requires track index"
                        end
                    
                    elseif fname == "GetMediaTrackInfo_Value" then
                        if #args >= 2 then
                            local track = args[1]
                            -- Handle track index or pointer object
                            if type(args[1]) == "number" then
                                -- It's a track index
                                if args[1] == -1 then
                                    -- Special case for master track
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                                if not track then
                                    response.error = "Track not found at index " .. tostring(args[1])
                                    response.ok = false
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer object - we can't use it
                                response.error = "Cannot use track pointer from previous call - use track index instead"
                                response.ok = false
                                track = nil
                            end
                            
                            if track then
                                local value = reaper.GetMediaTrackInfo_Value(track, args[2])
                                response.ok = true
                                response.ret = value
                            end
                        else
                            response.error = "GetMediaTrackInfo_Value requires 2 arguments"
                        end
                    
                    elseif fname == "SetMediaTrackInfo_Value" then
                        if #args >= 3 then
                            local track = args[1]
                            -- Handle track index or pointer object
                            if type(args[1]) == "number" then
                                -- It's a track index
                                if args[1] == -1 then
                                    -- Special case for master track
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                                if not track then
                                    response.error = "Track not found at index " .. tostring(args[1])
                                    response.ok = false
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer object - we can't use it
                                response.error = "Cannot use track pointer from previous call - use track index instead"
                                response.ok = false
                                track = nil
                            end
                            
                            if track then
                                reaper.SetMediaTrackInfo_Value(track, args[2], args[3])
                                response.ok = true
                            end
                        else
                            response.error = "SetMediaTrackInfo_Value requires 3 arguments"
                        end
                    
                    elseif fname == "GetSetMediaTrackInfo_String" then
                        if #args >= 4 then
                            local track = args[1]
                            local param = args[2]
                            local newvalue = args[3]
                            local setnewvalue = args[4]
                            -- Convert string to boolean if needed
                            if type(setnewvalue) == "string" then
                                setnewvalue = (setnewvalue == "true" or setnewvalue == "1")
                            end
                            
                            -- Handle track index or pointer object
                            if type(args[1]) == "number" then
                                -- It's a track index
                                if args[1] == -1 then
                                    -- Special case for master track
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                                if not track then
                                    response.error = "Track not found at index " .. tostring(args[1])
                                    response.ok = false
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer object - we can't use it
                                response.error = "Cannot use track pointer from previous call - use track index instead"
                                response.ok = false
                                track = nil
                            elseif type(args[1]) == "userdata" then
                                -- It's already a track object
                                track = args[1]
                            end
                            
                            if track then
                                local ok, strval = reaper.GetSetMediaTrackInfo_String(track, param, newvalue, setnewvalue)
                                response.ok = ok
                                response.ret = strval
                            end
                        else
                            response.error = "GetSetMediaTrackInfo_String requires 4 arguments"
                        end
                    
                    elseif fname == "AddMediaItemToTrack" then
                        if args[1] then
                            local track = nil
                            -- Check if it's a track index (number) or a track object
                            if type(args[1]) == "number" then
                                -- It's a track index, get the track
                                track = reaper.GetTrack(0, args[1])
                            elseif type(args[1]) == "userdata" then
                                -- It's already a track object
                                track = args[1]
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer reference from a previous call - we can't use it
                                response.error = "Cannot use track pointer from previous call - bridge limitation"
                                response.ok = false
                            end
                            
                            if track then
                                local item = reaper.AddMediaItemToTrack(track)
                                response.ok = true
                                response.ret = item
                            else
                                response.error = "Invalid track parameter - provide track index or valid track object"
                                response.ok = false
                            end
                        else
                            response.error = "AddMediaItemToTrack requires track index or track object"
                        end
                    
                    elseif fname == "CountMediaItems" then
                        local count = reaper.CountMediaItems(args[1] or 0)
                        response.ok = true
                        response.ret = count
                    
                    elseif fname == "AddTakeToMediaItem" then
                        if args[1] then
                            local item = nil
                            -- Handle item index or pointer
                            if type(args[1]) == "number" then
                                -- It's an item index
                                item = reaper.GetMediaItem(0, args[1])
                            elseif type(args[1]) == "userdata" then
                                -- It's already an item object
                                item = args[1]
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer reference from a previous call - we can't use it
                                response.error = "Cannot use item pointer from previous call - use item index instead"
                                response.ok = false
                            end
                            
                            if item then
                                local take = reaper.AddTakeToMediaItem(item)
                                response.ok = true
                                response.ret = take
                            else
                                response.error = "Invalid item parameter"
                                response.ok = false
                            end
                        else
                            response.error = "AddTakeToMediaItem requires item index or item object"
                        end
                    
                    elseif fname == "GetMediaItem" then
                        if #args >= 2 then
                            local item = reaper.GetMediaItem(args[1], args[2])
                            response.ok = true
                            response.ret = item
                        else
                            response.error = "GetMediaItem requires 2 arguments"
                        end
                    
                    elseif fname == "GetMediaItemTake" then
                        if #args >= 2 then
                            local item = nil
                            -- Handle item index or pointer
                            if type(args[1]) == "number" then
                                -- It's an item index
                                item = reaper.GetMediaItem(0, args[1])
                            elseif type(args[1]) == "userdata" then
                                -- It's already an item object
                                item = args[1]
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer reference
                                response.error = "Cannot use item pointer from previous call"
                                response.ok = false
                            end
                            
                            if item then
                                local take = reaper.GetMediaItemTake(item, args[2])
                                response.ok = true
                                response.ret = take
                            else
                                response.error = "Invalid item parameter"
                                response.ok = false
                            end
                        else
                            response.error = "GetMediaItemTake requires 2 arguments"
                        end
                    
                    elseif fname == "CountTakes" then
                        if #args >= 1 then
                            local item = nil
                            -- Handle item index or pointer
                            if type(args[1]) == "number" then
                                -- It's an item index
                                item = reaper.GetMediaItem(0, args[1])
                            elseif type(args[1]) == "userdata" then
                                -- It's already an item object
                                item = args[1]
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer reference
                                response.error = "Cannot use item pointer from previous call"
                                response.ok = false
                            end
                            
                            if item then
                                local count = reaper.CountTakes(item)
                                response.ok = true
                                response.ret = count
                            else
                                response.error = "Invalid item parameter"
                                response.ok = false
                            end
                        else
                            response.error = "CountTakes requires 1 argument"
                        end
                    
                    elseif fname == "GetTrackMediaItem" then
                        if #args >= 2 then
                            local item = reaper.GetTrackMediaItem(args[1], args[2])
                            response.ok = true
                            response.ret = item
                        else
                            response.error = "GetTrackMediaItem requires 2 arguments"
                        end
                    
                    elseif fname == "DeleteTrackMediaItem" then
                        if #args >= 2 then
                            local track_index = args[1]
                            local item_index = args[2]
                            
                            -- Get track by index
                            local track
                            if track_index == -1 then
                                track = reaper.GetMasterTrack(0)
                            else
                                track = reaper.GetTrack(0, track_index)
                            end
                            
                            if not track then
                                response.error = "Track not found at index " .. tostring(track_index)
                                response.ok = false
                            else
                                -- Get item on track
                                local item = reaper.GetTrackMediaItem(track, item_index)
                                if not item then
                                    response.error = "Media item not found at index " .. tostring(item_index) .. " on track"
                                    response.ok = false
                                else
                                    -- Delete the item
                                    local result = reaper.DeleteTrackMediaItem(track, item)
                                    response.ok = result
                                end
                            end
                        else
                            response.error = "DeleteTrackMediaItem requires 2 arguments"
                        end
                    
                    elseif fname == "GetMediaItemInfo_Value" then
                        if #args >= 2 then
                            local item = args[1]
                            -- Handle item index or pointer
                            if type(args[1]) == "number" then
                                -- It's an item index
                                item = reaper.GetMediaItem(0, args[1])
                                if not item then
                                    response.error = "Item not found at index " .. tostring(args[1])
                                    response.ok = false
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer reference from a previous call - we can't use it
                                response.error = "Cannot use item pointer from previous call - use item index instead"
                                response.ok = false
                                item = nil
                            elseif type(args[1]) == "userdata" then
                                -- It's already an item object
                                item = args[1]
                            end
                            
                            if item then
                                local value = reaper.GetMediaItemInfo_Value(item, args[2])
                                response.ok = true
                                response.ret = value
                            end
                        else
                            response.error = "GetMediaItemInfo_Value requires 2 arguments"
                        end
                    
                    elseif fname == "SetMediaItemLength" then
                        if #args >= 3 then
                            local item = args[1]
                            -- Handle item index or pointer
                            if type(args[1]) == "number" then
                                -- It's an item index
                                item = reaper.GetMediaItem(0, args[1])
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer reference from a previous call - we can't use it
                                response.error = "Cannot use item pointer from previous call - use item index instead"
                                response.ok = false
                                item = nil
                            end
                            
                            if item then
                                reaper.SetMediaItemLength(item, args[2], args[3])
                                response.ok = true
                            else
                                response.error = "Invalid item parameter"
                                response.ok = false
                            end
                        else
                            response.error = "SetMediaItemLength requires 3 arguments"
                        end
                    
                    elseif fname == "SetMediaItemPosition" then
                        if #args >= 3 then
                            local item = args[1]
                            -- Handle item index or pointer
                            if type(args[1]) == "number" then
                                -- It's an item index
                                item = reaper.GetMediaItem(0, args[1])
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer reference from a previous call - we can't use it
                                response.error = "Cannot use item pointer from previous call - use item index instead"
                                response.ok = false
                                item = nil
                            end
                            
                            if item then
                                reaper.SetMediaItemPosition(item, args[2], args[3])
                                response.ok = true
                            else
                                response.error = "Invalid item parameter"
                                response.ok = false
                            end
                        else
                            response.error = "SetMediaItemPosition requires 3 arguments"
                        end
                    
                    elseif fname == "SetMediaItemSelected" then
                        if #args >= 2 then
                            local item = args[1]
                            -- Handle item index or pointer
                            if type(args[1]) == "number" then
                                -- It's an item index
                                item = reaper.GetMediaItem(0, args[1])
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer reference from a previous call - we can't use it
                                response.error = "Cannot use item pointer from previous call - use item index instead"
                                response.ok = false
                                item = nil
                            end
                            
                            if item then
                                reaper.SetMediaItemSelected(item, args[2])
                                response.ok = true
                            else
                                response.error = "Invalid item parameter"
                                response.ok = false
                            end
                        else
                            response.error = "SetMediaItemSelected requires 2 arguments"
                        end
                    
                    elseif fname == "GetProjectName" then
                        -- GetProjectName writes into an out-buffer, so Lua returns the name
                        -- as the FIRST and only value. Unpacking it as the second return
                        -- left both fields empty for every caller, always. The neighboring
                        -- GetProjectPath handler below has always done this correctly.
                        local project_name = reaper.GetProjectName(args[1] or 0, "")
                        if type(project_name) ~= "string" then project_name = "" end
                        response.ok = true
                        response.ret = project_name
                        response.name = project_name
                    
                    elseif fname == "GetProjectPath" then
                        local path = reaper.GetProjectPath("", 2048)
                        response.ok = true
                        response.ret = path
                    
                    elseif fname == "GetProjectFileName" then
                        local _, project_file = reaper.EnumProjects(-1, "")
                        response.ok = true
                        response.ret = project_file or ""

                    elseif fname == "Main_SaveProject" then
                        reaper.Main_SaveProject(args[1] or 0, args[2] or false)
                        response.ok = true
                    
                    elseif fname == "SetEditCurPos" then
                        if #args >= 1 then
                            reaper.SetEditCurPos(args[1], args[2] or true, args[3] or false)
                            response.ok = true
                        else
                            response.error = "SetEditCurPos requires at least 1 argument"
                        end
                    
                    elseif fname == "GetPlayState" then
                        local state = reaper.GetPlayState()
                        response.ok = true
                        response.ret = state
                    
                    elseif fname == "Main_OnCommand" then
                        if #args >= 2 then
                            reaper.Main_OnCommand(args[1], args[2])
                            response.ok = true
                        else
                            response.error = "Main_OnCommand requires 2 arguments"
                        end
                    
                    elseif fname == "SetPlayState" then
                        if #args >= 3 then
                            local play = args[1] and 1 or 0
                            local pause = args[2] and 2 or 0
                            local rec = args[3] and 4 or 0
                            -- Use Main_OnCommand instead of CSurf_SetPlayState
                            -- Play = 1007, Pause = 1008, Stop = 1016, Record = 1013
                            if rec > 0 then
                                reaper.Main_OnCommand(1013, 0)  -- Record
                            elseif play > 0 then
                                reaper.Main_OnCommand(1007, 0)  -- Play
                            elseif pause > 0 then
                                reaper.Main_OnCommand(1008, 0)  -- Pause
                            else
                                reaper.Main_OnCommand(1016, 0)  -- Stop
                            end
                            response.ok = true
                        else
                            response.error = "SetPlayState requires 3 arguments"
                        end
                    
                    elseif fname == "GetSetRepeat" then
                        if #args >= 1 then
                            local prev = reaper.GetSetRepeat(args[1])
                            response.ok = true
                            response.ret = prev
                        else
                            response.error = "GetSetRepeat requires 1 argument"
                        end
                    
                    elseif fname == "Undo_BeginBlock" then
                        reaper.Undo_BeginBlock()
                        response.ok = true
                    
                    elseif fname == "Undo_EndBlock" then
                        if #args >= 1 then
                            reaper.Undo_EndBlock(args[1], args[2] or -1)
                            response.ok = true
                        else
                            response.error = "Undo_EndBlock requires at least 1 argument"
                        end
                    
                    elseif fname == "UpdateArrange" then
                        reaper.UpdateArrange()
                        response.ok = true
                    
                    elseif fname == "UpdateTimeline" then
                        reaper.UpdateTimeline()
                        response.ok = true
                    
                    elseif fname == "AddProjectMarker" then
                        if #args >= 5 then
                            local index = reaper.AddProjectMarker(args[1], args[2], args[3], args[4], args[5], args[6] or -1)
                            response.ok = true
                            response.ret = index
                        else
                            response.error = "AddProjectMarker requires at least 5 arguments"
                        end
                    
                    elseif fname == "DeleteProjectMarker" then
                        if #args >= 3 then
                            local result = reaper.DeleteProjectMarker(args[1], args[2], args[3])
                            response.ok = result
                        else
                            response.error = "DeleteProjectMarker requires 3 arguments"
                        end
                    
                    elseif fname == "CountProjectMarkers" then
                        local ret, num_markers, num_regions = reaper.CountProjectMarkers(args[1] or 0)
                        response.ok = true
                        response.ret = {num_markers, num_regions}
                    
                    elseif fname == "EnumProjectMarkers" then
                        if #args >= 1 then
                            local ret, is_region, pos, region_end, name, idx = reaper.EnumProjectMarkers(args[1])
                            if ret then
                                response.ok = true
                                response.ret = {ret, is_region, pos, region_end, name, idx}
                            else
                                response.ok = true
                                response.ret = as_array({})
                            end
                        else
                            response.error = "EnumProjectMarkers requires 1 argument"
                        end

                    elseif fname == "GetProjectMarkers" then
                        -- Get all markers (not regions) in the project
                        local markers = as_array({})
                        local ret, num_markers, num_regions = reaper.CountProjectMarkers(0)
                        for i = 0, num_markers + num_regions - 1 do
                            local retval, isrgn, pos, rgnend, name, markrgnindexnumber = reaper.EnumProjectMarkers(i)
                            if retval and not isrgn then
                                table.insert(markers, {
                                    index = markrgnindexnumber,
                                    position = pos,
                                    name = name
                                })
                            end
                        end
                        response.ok = true
                        response.markers = markers

                    elseif fname == "GetProjectRegions" then
                        -- Get all regions in the project
                        local regions = as_array({})
                        local ret, num_markers, num_regions = reaper.CountProjectMarkers(0)
                        for i = 0, num_markers + num_regions - 1 do
                            local retval, isrgn, pos, rgnend, name, markrgnindexnumber = reaper.EnumProjectMarkers(i)
                            if retval and isrgn then
                                table.insert(regions, {
                                    index = markrgnindexnumber,
                                    start = pos,
                                    ["end"] = rgnend,
                                    name = name
                                })
                            end
                        end
                        response.ok = true
                        response.regions = regions
                    
                    elseif fname == "GetSet_LoopTimeRange" then
                        if #args >= 2 then
                            if args[1] then  -- Set mode
                                if #args >= 5 then
                                    reaper.GetSet_LoopTimeRange(true, args[2], args[3], args[4], args[5])
                                    response.ok = true
                                else
                                    response.error = "GetSet_LoopTimeRange set mode requires 5 arguments"
                                end
                            else  -- Get mode
                                local start_time, end_time = reaper.GetSet_LoopTimeRange(false, args[2], 0, 0, false)
                                response.ok = true
                                response.ret = {start_time, end_time}
                            end
                        else
                            response.error = "GetSet_LoopTimeRange requires at least 2 arguments"
                        end
                    
                    elseif fname == "MIDI_CountEvts" then
                        if #args >= 1 then
                            local take = args[1]
                            -- Handle take object or pointer
                            if type(args[1]) == "table" and args[1].__ptr then
                                -- It's a pointer reference - we can't use it
                                response.error = "Cannot use take pointer from previous call"
                                response.ok = false
                            else
                                local retval, notes, cc, text = reaper.MIDI_CountEvts(take)
                                response.ok = true
                                response.retval = retval
                                response.notes = notes
                                response.cc = cc
                                response.text = text
                            end
                        else
                            response.error = "MIDI_CountEvts requires 1 argument (take)"
                        end
                    
                    elseif fname == "GetItemTakeAndCountMIDI" then
                        -- Combined function to get item, take and count MIDI events
                        if #args >= 2 then
                            local item_index = args[1]
                            local take_index = args[2]
                            
                            -- Get item
                            local item = reaper.GetMediaItem(0, item_index)
                            if not item then
                                response.error = "Failed to find media item at index " .. tostring(item_index)
                                response.ok = false
                            else
                                -- Get take
                                local take = reaper.GetMediaItemTake(item, take_index)
                                if not take then
                                    response.error = "Failed to find take at index " .. tostring(take_index)
                                    response.ok = false
                                else
                                    -- Count MIDI events
                                    local retval, notes, cc, text = reaper.MIDI_CountEvts(take)
                                    response.ok = true
                                    response.retval = retval
                                    response.notes = notes
                                    response.cc = cc
                                    response.text = text
                                end
                            end
                        else
                            response.error = "GetItemTakeAndCountMIDI requires 2 arguments (item_index, take_index)"
                        end
                    
                    elseif fname == "InsertMIDINoteToItemTake" then
                        -- Combined function to insert MIDI note
                        if #args >= 11 then
                            local item_index = args[1]
                            local take_index = args[2]
                            local pitch = args[3]
                            local velocity = args[4]
                            local start_time = args[5]
                            local duration = args[6]
                            local channel = args[7]
                            local selected = args[8]
                            local muted = args[9]
                            -- args[10] reserved for future use
                            -- args[11] reserved for future use
                            
                            -- Get item
                            local item = reaper.GetMediaItem(0, item_index)
                            if not item then
                                response.error = "Failed to find media item at index " .. tostring(item_index)
                                response.ok = false
                            else
                                -- Get take
                                local take = reaper.GetMediaItemTake(item, take_index)
                                if not take then
                                    response.error = "Failed to find take at index " .. tostring(take_index)
                                    response.ok = false
                                else
                                    -- Convert time to PPQ
                                    local ppq_start = reaper.MIDI_GetPPQPosFromProjTime(take, start_time)
                                    local ppq_end = reaper.MIDI_GetPPQPosFromProjTime(take, start_time + duration)
                                    
                                    -- Insert note
                                    local result = reaper.MIDI_InsertNote(take, selected, muted, ppq_start, ppq_end, channel, pitch, velocity, true)
                                    response.ok = result
                                    if not result then
                                        response.error = "Failed to insert MIDI note"
                                    end
                                end
                            end
                        else
                            response.error = "InsertMIDINoteToItemTake requires 11 arguments"
                        end
                    
                    elseif fname == "GetMIDIScaleFromItemTake" then
                        -- Combined function to get MIDI scale
                        if #args >= 2 then
                            local item_index = args[1]
                            local take_index = args[2]
                            
                            -- Get item
                            local item = reaper.GetMediaItem(0, item_index)
                            if not item then
                                response.error = "Failed to find media item at index " .. tostring(item_index)
                                response.ok = false
                            else
                                -- Get take
                                local take = reaper.GetMediaItemTake(item, take_index)
                                if not take then
                                    response.error = "Failed to find take at index " .. tostring(take_index)
                                    response.ok = false
                                else
                                    -- Get scale
                                    local root, scale, name = reaper.MIDI_GetScale(take)
                                    response.ok = true
                                    response.root = root
                                    response.scale = scale
                                    response.name = name or ""
                                end
                            end
                        else
                            response.error = "GetMIDIScaleFromItemTake requires 2 arguments (item_index, take_index)"
                        end
                    
                    elseif fname == "SortMIDIInItemTake" then
                        -- Combined function to sort MIDI
                        if #args >= 2 then
                            local item_index = args[1]
                            local take_index = args[2]
                            
                            -- Get item
                            local item = reaper.GetMediaItem(0, item_index)
                            if not item then
                                response.error = "Failed to find media item at index " .. tostring(item_index)
                                response.ok = false
                            else
                                -- Get take
                                local take = reaper.GetMediaItemTake(item, take_index)
                                if not take then
                                    response.error = "Failed to find take at index " .. tostring(take_index)
                                    response.ok = false
                                else
                                    -- Sort MIDI
                                    reaper.MIDI_Sort(take)
                                    response.ok = true
                                end
                            end
                        else
                            response.error = "SortMIDIInItemTake requires 2 arguments (item_index, take_index)"
                        end
                    
                    elseif fname == "InsertMIDICCToItemTake" then
                        -- Combined function to insert MIDI CC
                        if #args >= 7 then
                            local item_index = args[1]
                            local take_index = args[2]
                            local time = args[3]
                            local channel = args[4]
                            local cc_number = args[5]
                            local value = args[6]
                            local selected = args[7]
                            
                            -- Get item
                            local item = reaper.GetMediaItem(0, item_index)
                            if not item then
                                response.error = "Failed to find media item at index " .. tostring(item_index)
                                response.ok = false
                            else
                                -- Get take
                                local take = reaper.GetMediaItemTake(item, take_index)
                                if not take then
                                    response.error = "Failed to find take at index " .. tostring(take_index)
                                    response.ok = false
                                else
                                    -- Convert time to PPQ
                                    local ppq_pos = reaper.MIDI_GetPPQPosFromProjTime(take, time)
                                    
                                    -- Insert CC event
                                    local inserted = reaper.MIDI_InsertCC(take, selected, false, ppq_pos, 0xB0, channel, cc_number, value)
                                    if inserted then
                                        response.ok = true
                                    else
                                        response.ok = false
                                        response.error = "Failed to insert MIDI CC"
                                    end
                                end
                            end
                        else
                            response.error = "InsertMIDICCToItemTake requires 7 arguments"
                        end
                    
                    elseif fname == "SetMIDIScaleToItemTake" then
                        -- Combined function to set MIDI scale
                        if #args >= 5 then
                            local item_index = args[1]
                            local take_index = args[2]
                            local root = args[3]
                            local scale = args[4]
                            local name = args[5] or ""
                            
                            -- Get item
                            local item = reaper.GetMediaItem(0, item_index)
                            if not item then
                                response.error = "Failed to find media item at index " .. tostring(item_index)
                                response.ok = false
                            else
                                -- Get take
                                local take = reaper.GetMediaItemTake(item, take_index)
                                if not take then
                                    response.error = "Failed to find take at index " .. tostring(take_index)
                                    response.ok = false
                                else
                                    -- Set scale
                                    local result = reaper.MIDI_SetScale(take, root, scale, name)
                                    response.ok = result
                                    if not result then
                                        response.error = "Failed to set MIDI scale"
                                    end
                                end
                            end
                        else
                            response.error = "SetMIDIScaleToItemTake requires 5 arguments"
                        end
                    
                    elseif fname == "SelectAllMIDIInItemTake" then
                        -- Combined function to select all MIDI events
                        if #args >= 2 then
                            local item_index = args[1]
                            local take_index = args[2]
                            
                            -- Get item
                            local item = reaper.GetMediaItem(0, item_index)
                            if not item then
                                response.error = "Failed to find media item at index " .. tostring(item_index)
                                response.ok = false
                            else
                                -- Get take
                                local take = reaper.GetMediaItemTake(item, take_index)
                                if not take then
                                    response.error = "Failed to find take at index " .. tostring(take_index)
                                    response.ok = false
                                else
                                    -- Select all MIDI events
                                    reaper.MIDI_SelectAll(take, true)
                                    response.ok = true
                                end
                            end
                        else
                            response.error = "SelectAllMIDIInItemTake requires 2 arguments"
                        end
                    
                    elseif fname == "GetAllMIDIEventsFromItemTake" then
                        -- Combined function to get all MIDI events
                        if #args >= 2 then
                            local item_index = args[1]
                            local take_index = args[2]
                            
                            -- Get item
                            local item = reaper.GetMediaItem(0, item_index)
                            if not item then
                                response.error = "Failed to find media item at index " .. tostring(item_index)
                                response.ok = false
                            else
                                -- Get take
                                local take = reaper.GetMediaItemTake(item, take_index)
                                if not take then
                                    response.error = "Failed to find take at index " .. tostring(take_index)
                                    response.ok = false
                                else
                                    -- Get all events
                                    local retval, events = reaper.MIDI_GetAllEvts(take, "")
                                    response.ok = retval
                                    response.ret = events
                                    if not retval then
                                        response.error = "Failed to get MIDI events"
                                    end
                                end
                            end
                        else
                            response.error = "GetAllMIDIEventsFromItemTake requires 2 arguments"
                        end
                    
                    elseif fname == "TrackFX_AddByName" then
                        -- Add FX to track by name
                        if #args >= 3 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                local count_before = reaper.TrackFX_GetCount(track)
                                local fx_index = reaper.TrackFX_AddByName(track, args[2], args[3] or false, args[4] or -1)
                                if args[5] and fx_index >= 0 and reaper.TrackFX_GetCount(track) > count_before then
                                    reaper.TrackFX_SetPresetByIndex(track, fx_index, FACTORY_PRESET)
                                end
                                response.ok = true
                                response.ret = fx_index
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_AddByName requires at least 3 arguments"
                        end
                    
                    elseif fname == "TrackFX_GetCount" then
                        -- Get FX count for track
                        if #args >= 1 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    -- Master track
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                local count = reaper.TrackFX_GetCount(track)
                                response.ok = true
                                response.ret = count
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetCount requires 1 argument"
                        end
                    
                    elseif fname == "GetTrackEnvelopeByName" then
                        -- Get envelope by name
                        if #args >= 2 then
                            local track = nil
                            local track_index = args[1]
                            
                            -- Handle case where args[1] might be a table with a numeric value
                            if type(track_index) == "table" then
                                -- Try multiple ways to extract numeric value from table
                                -- Check for direct numeric index
                                if track_index[1] and type(track_index[1]) == "number" then
                                    track_index = track_index[1]
                                -- Check for 'value' key
                                elseif track_index.value and type(track_index.value) == "number" then
                                    track_index = track_index.value
                                -- Check for 'track_index' key
                                elseif track_index.track_index and type(track_index.track_index) == "number" then
                                    track_index = track_index.track_index
                                else
                                    -- Try to find any numeric value in table
                                    for k, v in pairs(track_index) do
                                        if type(v) == "number" then
                                            track_index = v
                                            break
                                        end
                                    end
                                end
                            end
                            
                            if type(track_index) == "number" then
                                if track_index == -1 then
                                    -- Master track
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, track_index)
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                response.error = "Invalid track index type: " .. type(args[1]) .. " (could not extract number from table)"
                                response.ok = false
                            end
                            
                            if track then
                                local envelope = reaper.GetTrackEnvelopeByName(track, args[2])
                                response.ok = true
                                response.ret = envelope
                            elseif response.ok ~= false then
                                -- Only set error if not already set
                                local track_count = reaper.CountTracks(0)
                                response.error = "Track not found at index " .. tostring(track_index) .. " (project has " .. track_count .. " tracks)"
                                response.ok = false
                            end
                        else
                            response.error = "GetTrackEnvelopeByName requires 2 arguments"
                        end
                    
                    elseif fname == "GetTrackAutomationMode" then
                        -- Get track automation mode
                        if #args >= 1 then
                            local track = nil
                            local track_index = args[1]
                            
                            -- Handle case where args[1] might be a table with a numeric value
                            if type(track_index) == "table" then
                                -- Try multiple ways to extract numeric value from table
                                if track_index[1] and type(track_index[1]) == "number" then
                                    track_index = track_index[1]
                                elseif track_index.value and type(track_index.value) == "number" then
                                    track_index = track_index.value
                                elseif track_index.track_index and type(track_index.track_index) == "number" then
                                    track_index = track_index.track_index
                                else
                                    -- Try to find any numeric value in table
                                    for k, v in pairs(track_index) do
                                        if type(v) == "number" then
                                            track_index = v
                                            break
                                        end
                                    end
                                end
                            end
                            
                            if type(track_index) == "number" then
                                track = reaper.GetTrack(0, track_index)
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                local mode = reaper.GetTrackAutomationMode(track)
                                response.ok = true
                                response.ret = mode
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "GetTrackAutomationMode requires 1 argument"
                        end
                    
                    elseif fname == "SetTrackAutomationMode" then
                        -- Set track automation mode
                        if #args >= 2 then
                            local track = nil
                            local track_index = args[1]
                            
                            -- Handle case where args[1] might be a table with a numeric value
                            if type(track_index) == "table" then
                                -- Try multiple ways to extract numeric value from table
                                if track_index[1] and type(track_index[1]) == "number" then
                                    track_index = track_index[1]
                                elseif track_index.value and type(track_index.value) == "number" then
                                    track_index = track_index.value
                                elseif track_index.track_index and type(track_index.track_index) == "number" then
                                    track_index = track_index.track_index
                                else
                                    -- Try to find any numeric value in table
                                    for k, v in pairs(track_index) do
                                        if type(v) == "number" then
                                            track_index = v
                                            break
                                        end
                                    end
                                end
                            end
                            
                            if type(track_index) == "number" then
                                track = reaper.GetTrack(0, track_index)
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                reaper.SetTrackAutomationMode(track, args[2])
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "SetTrackAutomationMode requires 2 arguments"
                        end
                    
                    elseif fname == "TrackFX_Delete" then
                        -- Delete FX from track
                        if #args >= 2 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                reaper.TrackFX_Delete(track, args[2])
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_Delete requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_GetEnabled" then
                        -- Get FX enabled state
                        if #args >= 2 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                response.ret = reaper.TrackFX_GetEnabled(track, args[2])
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetEnabled requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_SetEnabled" then
                        -- Set FX enabled state
                        if #args >= 3 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                reaper.TrackFX_SetEnabled(track, args[2], args[3])
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_SetEnabled requires 3 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_GetFXName" then
                        -- Get FX name
                        if #args >= 2 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                local retval, name = reaper.TrackFX_GetFXName(track, args[2], "", args[4] or 256)
                                if retval then
                                    response.ret = name
                                    response.ok = true
                                else
                                    response.error = "Failed to get FX name"
                                    response.ok = false
                                end
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetFXName requires at least 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_GetNumParams" then
                        -- Get FX parameter count
                        if #args >= 2 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                response.ret = reaper.TrackFX_GetNumParams(track, args[2])
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetNumParams requires 2 arguments"
                            response.ok = false
                        end

                    elseif fname == "TrackFX_GetEQParam" then
                        -- Get ReaEQ band parameter (per-param query: track, fxidx, paramidx)
                        if #args >= 3 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end

                            if track then
                                local retval, bandtype, bandidx, paramtype, normval = reaper.TrackFX_GetEQParam(track, args[2], args[3])
                                response.ok = retval
                                response.ret = retval
                                response.bandtype = bandtype
                                response.bandidx = bandidx
                                response.paramtype = paramtype
                                response.normval = normval
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetEQParam requires 3 arguments"
                            response.ok = false
                        end

                    elseif fname == "TrackFX_SetEQParam" then
                        -- Set ReaEQ band parameter (track, fxidx, bandtype, bandidx, paramtype, val, isnorm)
                        if #args >= 7 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end

                            if track then
                                local retval = reaper.TrackFX_SetEQParam(track, args[2], args[3], args[4], args[5], args[6], args[7])
                                response.ok = retval
                                response.ret = retval
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_SetEQParam requires 7 arguments"
                            response.ok = false
                        end

                    elseif fname == "TrackFX_GetEQ" then
                        -- Locate (or instantiate) ReaEQ in track FX chain (track, instantiate)
                        if #args >= 2 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end

                            if track then
                                local count_before = reaper.TrackFX_GetCount(track)
                                response.ret = reaper.TrackFX_GetEQ(track, args[2])
                                if args[2] and response.ret >= 0 and reaper.TrackFX_GetCount(track) > count_before then
                                    reaper.TrackFX_SetPresetByIndex(track, response.ret, FACTORY_PRESET)
                                end
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetEQ requires 2 arguments"
                            response.ok = false
                        end

                    elseif fname == "TrackFX_GetEQBandEnabled" then
                        -- Query whether a ReaEQ band is enabled (track, fxidx, bandtype, bandidx)
                        if #args >= 4 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end

                            if track then
                                response.ret = reaper.TrackFX_GetEQBandEnabled(track, args[2], args[3], args[4])
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetEQBandEnabled requires 4 arguments"
                            response.ok = false
                        end

                    elseif fname == "TrackFX_SetEQBandEnabled" then
                        -- Enable/disable a ReaEQ band (track, fxidx, bandtype, bandidx, enable)
                        if #args >= 5 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end

                            if track then
                                local retval = reaper.TrackFX_SetEQBandEnabled(track, args[2], args[3], args[4], args[5])
                                response.ok = retval
                                response.ret = retval
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_SetEQBandEnabled requires 5 arguments"
                            response.ok = false
                        end

                    elseif fname == "TrackFX_GetFormattedParamValue" then
                        -- Get human-readable formatted FX parameter value (track, fxidx, paramidx)
                        if #args >= 3 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end

                            if track then
                                local retval, buf = reaper.TrackFX_GetFormattedParamValue(track, args[2], args[3], "")
                                response.ok = retval
                                response.ret = buf
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetFormattedParamValue requires 3 arguments"
                            response.ok = false
                        end

                    elseif fname == "TrackFX_GetParam" then
                        -- Get FX parameter value
                        if #args >= 3 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                local retval, minval, maxval = reaper.TrackFX_GetParam(track, args[2], args[3])
                                response.value = retval
                                response.min = minval
                                response.max = maxval
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetParam requires 3 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_SetParam" then
                        -- Set FX parameter value
                        if #args >= 4 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                response.ret = reaper.TrackFX_SetParam(track, args[2], args[3], args[4])
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_SetParam requires 4 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_GetParamName" then
                        -- Get FX parameter name
                        if #args >= 4 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                local retval, name = reaper.TrackFX_GetParamName(track, args[2], args[3], "", args[4] or 256)
                                if retval then
                                    response.ret = name
                                    response.ok = true
                                else
                                    response.error = "Failed to get parameter name"
                                    response.ok = false
                                end
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetParamName requires at least 3 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_GetPreset" then
                        -- Get FX preset name
                        if #args >= 3 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                local retval, name = reaper.TrackFX_GetPreset(track, args[2], "", args[3] or 256)
                                if retval then
                                    response.ret = name
                                    response.ok = true
                                else
                                    response.error = "Failed to get preset name"
                                    response.ok = false
                                end
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetPreset requires at least 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_SetPreset" then
                        -- Set FX preset
                        if #args >= 3 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                response.ret = reaper.TrackFX_SetPreset(track, args[2], args[3])
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_SetPreset requires 3 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_Show" then
                        -- Show/hide FX window
                        if #args >= 3 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                reaper.TrackFX_Show(track, args[2], args[3])
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_Show requires 3 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_GetOpen" then
                        -- Get FX window open state
                        if #args >= 2 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                response.ret = reaper.TrackFX_GetOpen(track, args[2])
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetOpen requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_SetOpen" then
                        -- Set FX window open state
                        if #args >= 3 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                reaper.TrackFX_SetOpen(track, args[2], args[3])
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_SetOpen requires 3 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_GetChainVisible" then
                        -- Get FX chain visibility
                        if #args >= 1 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                response.ret = reaper.TrackFX_GetChainVisible(track)
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetChainVisible requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_CopyToTrack" then
                        -- Copy/move FX between tracks
                        if #args >= 5 then
                            local src_track = nil
                            local dest_track = nil

                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    src_track = reaper.GetMasterTrack(0)
                                else
                                    src_track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use source track pointer from previous call"
                                response.ok = false
                            else
                                src_track = args[1]
                            end

                            if type(args[3]) == "number" then
                                if args[3] == -1 then
                                    dest_track = reaper.GetMasterTrack(0)
                                else
                                    dest_track = reaper.GetTrack(0, args[3])
                                end
                            elseif type(args[3]) == "table" and args[3].__ptr then
                                response.error = "Cannot use destination track pointer from previous call"
                                response.ok = false
                            else
                                dest_track = args[3]
                            end
                            
                            if src_track and dest_track then
                                reaper.TrackFX_CopyToTrack(src_track, args[2], dest_track, args[4], args[5])
                                response.ok = true
                            else
                                if not src_track then
                                    response.error = "Source track not found"
                                else
                                    response.error = "Destination track not found"
                                end
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_CopyToTrack requires 5 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_GetOffline" then
                        -- Get FX offline state
                        if #args >= 2 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                response.ret = reaper.TrackFX_GetOffline(track, args[2])
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetOffline requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "TrackFX_SetOffline" then
                        -- Set FX offline state
                        if #args >= 3 then
                            local track = nil
                            if type(args[1]) == "number" then
                                if args[1] == -1 then
                                    track = reaper.GetMasterTrack(0)
                                else
                                    track = reaper.GetTrack(0, args[1])
                                end
                            elseif type(args[1]) == "table" and args[1].__ptr then
                                response.error = "Cannot use track pointer from previous call"
                                response.ok = false
                            else
                                track = args[1]
                            end
                            
                            if track then
                                reaper.TrackFX_SetOffline(track, args[2], args[3])
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_SetOffline requires 3 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "GetGlobalAutomationOverride" then
                        -- Get global automation override
                        local mode = reaper.GetGlobalAutomationOverride()
                        response.ok = true
                        response.ret = mode
                    
                    elseif fname == "SetGlobalAutomationOverride" then
                        -- Set global automation override
                        if #args >= 1 then
                            reaper.SetGlobalAutomationOverride(args[1])
                            response.ok = true
                        else
                            response.error = "SetGlobalAutomationOverride requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "GetMainHwnd" then
                        -- Get main window handle
                        local hwnd = reaper.GetMainHwnd()
                        response.ok = true
                        response.ret = hwnd
                    
                    elseif fname == "GetMousePosition" then
                        -- Get current mouse position
                        local x, y = reaper.GetMousePosition()
                        response.ok = true
                        response.ret = {x, y}
                    
                    elseif fname == "GetCursorContext" then
                        -- Get cursor context
                        local context = reaper.GetCursorContext()
                        response.ok = true
                        response.ret = context
                    
                    elseif fname == "ShowMessageBox" then
                        -- Show message box
                        if #args >= 3 then
                            local result = reaper.ShowMessageBox(args[1], args[2], args[3])
                            response.ok = true
                            response.ret = result
                        else
                            response.error = "ShowMessageBox requires 3 arguments (message, title, type)"
                            response.ok = false
                        end
                    
                    elseif fname == "ShowConsoleMsg" then
                        -- Show console message
                        if #args >= 1 then
                            reaper.ShowConsoleMsg(args[1])
                            response.ok = true
                        else
                            response.error = "ShowConsoleMsg requires 1 argument (message)"
                            response.ok = false
                        end
                    
                    elseif fname == "ClearConsole" then
                        -- Clear console
                        reaper.ClearConsole()
                        response.ok = true
                    
                    elseif fname == "PCM_Source_CreateFromFile" then
                        -- Create PCM source from file
                        if #args >= 1 then
                            local source = reaper.PCM_Source_CreateFromFile(args[1])
                            response.ok = true
                            response.ret = source
                        else
                            response.error = "PCM_Source_CreateFromFile requires 1 argument (filename)"
                            response.ok = false
                        end
                    
                    elseif fname == "SetMediaItemTake_Source" then
                        -- Set media source on take
                        if #args >= 2 then
                            local retval = reaper.SetMediaItemTake_Source(args[1], args[2])
                            response.ok = true
                            response.ret = retval
                        else
                            response.error = "SetMediaItemTake_Source requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "GetMediaItemTake_Source" then
                        -- Get media source from take
                        if #args >= 1 then
                            local source = reaper.GetMediaItemTake_Source(args[1])
                            response.ok = true
                            response.ret = source
                        else
                            response.error = "GetMediaItemTake_Source requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "GetMediaSourceSampleRate" then
                        -- Get sample rate from media source
                        if #args >= 1 then
                            local samplerate = reaper.GetMediaSourceSampleRate(args[1])
                            response.ok = true
                            response.ret = samplerate
                        else
                            response.error = "GetMediaSourceSampleRate requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "GetMediaSourceNumChannels" then
                        -- Get channel count from media source
                        if #args >= 1 then
                            local channels = reaper.GetMediaSourceNumChannels(args[1])
                            response.ok = true
                            response.ret = channels
                        else
                            response.error = "GetMediaSourceNumChannels requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "DB2SLIDER" then
                        -- Convert dB to slider value
                        if #args >= 1 then
                            local slider = reaper.DB2SLIDER(args[1])
                            response.ok = true
                            response.ret = slider
                        else
                            response.error = "DB2SLIDER requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "SLIDER2DB" then
                        -- Convert slider value to dB
                        if #args >= 1 then
                            local db = reaper.SLIDER2DB(args[1])
                            response.ok = true
                            response.ret = db
                        else
                            response.error = "SLIDER2DB requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "GetTake" then
                        -- Get take from item by indices
                        if #args >= 2 then
                            local item = reaper.GetMediaItem(0, args[1])
                            if item then
                                local take = reaper.GetMediaItemTake(item, args[2])
                                response.ok = true
                                response.ret = take
                            else
                                response.error = "Item not found"
                                response.ok = false
                            end
                        else
                            response.error = "GetTake requires 2 arguments"
                            response.ok = false
                        end

                    -- ===== Take FX (v1.3.0) =====
                    -- All take-addressed by (track_index, item_index, take_index) via resolve_take.
                    elseif fname == "TakeFX_GetCount" then
                        if #args >= 3 then
                            local take, err = resolve_take(args[1], args[2], args[3])
                            if take then
                                response.ret = reaper.TakeFX_GetCount(take)
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "TakeFX_GetCount requires 3 arguments (track, item, take)"
                            response.ok = false
                        end

                    elseif fname == "TakeFX_GetList" then
                        -- List all FX on a take: index, name, enabled
                        if #args >= 3 then
                            local take, err = resolve_take(args[1], args[2], args[3])
                            if take then
                                local fx = as_array({})
                                local count = reaper.TakeFX_GetCount(take)
                                for f = 0, count - 1 do
                                    local _, fx_name = reaper.TakeFX_GetFXName(take, f, "")
                                    fx[#fx + 1] = {
                                        index = f,
                                        name = fx_name,
                                        enabled = reaper.TakeFX_GetEnabled(take, f)
                                    }
                                end
                                response.fx = fx
                                response.ret = count
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "TakeFX_GetList requires 3 arguments (track, item, take)"
                            response.ok = false
                        end

                    elseif fname == "TakeFX_AddByName" then
                        -- args: track, item, take, fx_name
                        if #args >= 4 then
                            local take, err = resolve_take(args[1], args[2], args[3])
                            if take then
                                local count_before = reaper.TakeFX_GetCount(take)
                                response.ret = reaper.TakeFX_AddByName(take, args[4], -1)
                                if args[5] and response.ret >= 0 and reaper.TakeFX_GetCount(take) > count_before then
                                    reaper.TakeFX_SetPresetByIndex(take, response.ret, FACTORY_PRESET)
                                end
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "TakeFX_AddByName requires 4 arguments (track, item, take, fx_name)"
                            response.ok = false
                        end

                    elseif fname == "TakeFX_Delete" then
                        -- args: track, item, take, fx_index
                        if #args >= 4 then
                            local take, err = resolve_take(args[1], args[2], args[3])
                            if take then
                                response.ret = reaper.TakeFX_Delete(take, args[4])
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "TakeFX_Delete requires 4 arguments (track, item, take, fx_index)"
                            response.ok = false
                        end

                    elseif fname == "TakeFX_GetFXName" then
                        -- args: track, item, take, fx_index
                        if #args >= 4 then
                            local take, err = resolve_take(args[1], args[2], args[3])
                            if take then
                                local _, fx_name = reaper.TakeFX_GetFXName(take, args[4], "")
                                response.ret = fx_name
                                response.value = fx_name
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "TakeFX_GetFXName requires 4 arguments (track, item, take, fx_index)"
                            response.ok = false
                        end

                    elseif fname == "TakeFX_GetEnabled" then
                        -- args: track, item, take, fx_index
                        if #args >= 4 then
                            local take, err = resolve_take(args[1], args[2], args[3])
                            if take then
                                response.ret = reaper.TakeFX_GetEnabled(take, args[4])
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "TakeFX_GetEnabled requires 4 arguments (track, item, take, fx_index)"
                            response.ok = false
                        end

                    elseif fname == "TakeFX_SetEnabled" then
                        -- args: track, item, take, fx_index, enabled
                        if #args >= 5 then
                            local take, err = resolve_take(args[1], args[2], args[3])
                            if take then
                                reaper.TakeFX_SetEnabled(take, args[4], args[5])
                                response.ret = true
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "TakeFX_SetEnabled requires 5 arguments (track, item, take, fx_index, enabled)"
                            response.ok = false
                        end

                    elseif fname == "TakeFX_GetNumParams" then
                        -- args: track, item, take, fx_index
                        if #args >= 4 then
                            local take, err = resolve_take(args[1], args[2], args[3])
                            if take then
                                response.ret = reaper.TakeFX_GetNumParams(take, args[4])
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "TakeFX_GetNumParams requires 4 arguments (track, item, take, fx_index)"
                            response.ok = false
                        end

                    elseif fname == "TakeFX_GetParamName" then
                        -- args: track, item, take, fx_index, param_index
                        if #args >= 5 then
                            local take, err = resolve_take(args[1], args[2], args[3])
                            if take then
                                local _, p_name = reaper.TakeFX_GetParamName(take, args[4], args[5], "")
                                response.ret = p_name
                                response.value = p_name
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "TakeFX_GetParamName requires 5 arguments (track, item, take, fx_index, param_index)"
                            response.ok = false
                        end

                    elseif fname == "TakeFX_GetParam" then
                        -- args: track, item, take, fx_index, param_index
                        if #args >= 5 then
                            local take, err = resolve_take(args[1], args[2], args[3])
                            if take then
                                local val, minval, maxval = reaper.TakeFX_GetParam(take, args[4], args[5])
                                response.value = val
                                response.min = minval
                                response.max = maxval
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "TakeFX_GetParam requires 5 arguments (track, item, take, fx_index, param_index)"
                            response.ok = false
                        end

                    elseif fname == "TakeFX_SetParam" then
                        -- args: track, item, take, fx_index, param_index, value
                        if #args >= 6 then
                            local take, err = resolve_take(args[1], args[2], args[3])
                            if take then
                                response.ret = reaper.TakeFX_SetParam(take, args[4], args[5], args[6])
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "TakeFX_SetParam requires 6 arguments (track, item, take, fx_index, param_index, value)"
                            response.ok = false
                        end

                    -- ===== Takes & comping (v1.3.0 Phase B) =====
                    elseif fname == "GetTakes" then
                        -- args: track, item -> list takes with name + active flag
                        if #args >= 2 then
                            local track = reaper.GetTrack(0, args[1])
                            local item = track and reaper.GetTrackMediaItem(track, args[2])
                            if item then
                                local active = reaper.GetActiveTake(item)
                                local takes = as_array({})
                                local count = reaper.CountTakes(item)
                                for t = 0, count - 1 do
                                    local take = reaper.GetTake(item, t)
                                    if take then
                                        -- GetTakeName returns a single string (not retval, name)
                                        takes[#takes + 1] = {
                                            index = t,
                                            name = reaper.GetTakeName(take),
                                            is_active = (take == active)
                                        }
                                    end
                                end
                                response.takes = takes
                                response.ret = count
                                response.ok = true
                            else
                                response.error = track and ("Media item not found at index " .. tostring(args[2]))
                                    or ("Track not found at index " .. tostring(args[1]))
                                response.ok = false
                            end
                        else
                            response.error = "GetTakes requires 2 arguments (track, item)"
                            response.ok = false
                        end

                    elseif fname == "GetActiveTakeIndex" then
                        -- args: track, item -> index of the active take (-1 if none)
                        if #args >= 2 then
                            local track = reaper.GetTrack(0, args[1])
                            local item = track and reaper.GetTrackMediaItem(track, args[2])
                            if item then
                                local active = reaper.GetActiveTake(item)
                                local idx = -1
                                if active then
                                    for t = 0, reaper.CountTakes(item) - 1 do
                                        if reaper.GetTake(item, t) == active then
                                            idx = t
                                            break
                                        end
                                    end
                                end
                                response.ret = idx
                                response.ok = true
                            else
                                response.error = track and ("Media item not found at index " .. tostring(args[2]))
                                    or ("Track not found at index " .. tostring(args[1]))
                                response.ok = false
                            end
                        else
                            response.error = "GetActiveTakeIndex requires 2 arguments (track, item)"
                            response.ok = false
                        end

                    elseif fname == "SetActiveTakeByIndex" then
                        -- args: track, item, take
                        if #args >= 3 then
                            local take, err = resolve_take(args[1], args[2], args[3])
                            if take then
                                reaper.SetActiveTake(take)
                                reaper.UpdateArrange()
                                response.ret = true
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "SetActiveTakeByIndex requires 3 arguments (track, item, take)"
                            response.ok = false
                        end

                    elseif fname == "ExplodeTakes" then
                        -- args: track, item -> action 40642 "Take: Explode takes of items in place"
                        if #args >= 2 then
                            local ok2, err = run_item_action(args[1], args[2], 40642)
                            response.ok = ok2
                            response.ret = ok2
                            if not ok2 then response.error = err end
                        else
                            response.error = "ExplodeTakes requires 2 arguments (track, item)"
                            response.ok = false
                        end

                    elseif fname == "CropToActiveTake" then
                        -- args: track, item -> action 40131 "Take: Crop to active take in items"
                        if #args >= 2 then
                            local ok2, err = run_item_action(args[1], args[2], 40131)
                            response.ok = ok2
                            response.ret = ok2
                            if not ok2 then response.error = err end
                        else
                            response.error = "CropToActiveTake requires 2 arguments (track, item)"
                            response.ok = false
                        end

                    elseif fname == "DeleteTakeByIndex" then
                        -- args: track, item, take -> activate that take, then action 40129
                        -- "Take: Delete active take from items"
                        if #args >= 3 then
                            local take, err = resolve_take(args[1], args[2], args[3])
                            if take then
                                reaper.SetActiveTake(take)
                                local ok2, err2 = run_item_action(args[1], args[2], 40129)
                                response.ok = ok2
                                response.ret = ok2
                                if not ok2 then response.error = err2 end
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "DeleteTakeByIndex requires 3 arguments (track, item, take)"
                            response.ok = false
                        end

                    elseif fname == "SelectCompLane" then
                        -- args: track, lane -> C_LANEPLAYS:lane = 1 (lane plays exclusively).
                        -- Requires the track to be in fixed-lane mode (I_FREEMODE == 2).
                        if #args >= 2 then
                            local track = reaper.GetTrack(0, args[1])
                            if track then
                                local mode = reaper.GetMediaTrackInfo_Value(track, "I_FREEMODE")
                                local lanes = reaper.GetMediaTrackInfo_Value(track, "I_NUMFIXEDLANES")
                                if mode ~= 2 then
                                    response.error = "Track " .. tostring(args[1])
                                        .. " is not in fixed-lane mode (enable track lanes first)"
                                    response.ok = false
                                elseif args[2] < 0 or args[2] >= lanes then
                                    response.error = "Lane " .. tostring(args[2])
                                        .. " out of range (track has " .. tostring(math.floor(lanes)) .. " lanes)"
                                    response.ok = false
                                else
                                    reaper.SetMediaTrackInfo_Value(track, "C_LANEPLAYS:" .. math.floor(args[2]), 1)
                                    reaper.UpdateArrange()
                                    response.ret = true
                                    response.ok = true
                                end
                            else
                                response.error = "Track not found at index " .. tostring(args[1])
                                response.ok = false
                            end
                        else
                            response.error = "SelectCompLane requires 2 arguments (track, lane)"
                            response.ok = false
                        end

                    -- ===== v1.3.1 fixes & additions (ported from PR #1, credit @nuxero) =====
                    elseif fname == "SetMediaItemInfo_Value" then
                        -- args: track_index, item_index, param_name, value
                        if #args >= 4 then
                            local track
                            if args[1] == -1 then
                                track = reaper.GetMasterTrack(0)
                            else
                                track = reaper.GetTrack(0, args[1])
                            end
                            if not track then
                                response.error = "Track not found at index " .. tostring(args[1])
                                response.ok = false
                            else
                                local item = reaper.GetTrackMediaItem(track, args[2])
                                if not item then
                                    response.error = "Media item not found at index " .. tostring(args[2])
                                        .. " on track " .. tostring(args[1])
                                    response.ok = false
                                else
                                    reaper.SetMediaItemInfo_Value(item, args[3], args[4])
                                    reaper.UpdateArrange()
                                    response.ret = true
                                    response.ok = true
                                end
                            end
                        else
                            response.error = "SetMediaItemInfo_Value requires 4 arguments (track, item, param, value)"
                            response.ok = false
                        end

                    elseif fname == "GetItemInfo" then
                        -- args: track_index, item_index
                        if #args >= 2 then
                            local track = reaper.GetTrack(0, args[1])
                            local item = track and reaper.GetTrackMediaItem(track, args[2])
                            if item then
                                local take = reaper.GetActiveTake(item)
                                local is_midi = false
                                local take_name = ""
                                if take then
                                    is_midi = reaper.TakeIsMIDI(take)
                                    -- GetTakeName returns a single string
                                    take_name = reaper.GetTakeName(take) or ""
                                end
                                response.ok = true
                                response.info = add_take_source({
                                    position = reaper.GetMediaItemInfo_Value(item, "D_POSITION"),
                                    length = reaper.GetMediaItemInfo_Value(item, "D_LENGTH"),
                                    volume = reaper.GetMediaItemInfo_Value(item, "D_VOL"),
                                    mute = reaper.GetMediaItemInfo_Value(item, "B_MUTE") == 1,
                                    loop_source = reaper.GetMediaItemInfo_Value(item, "B_LOOPSRC") == 1,
                                    fade_in = reaper.GetMediaItemInfo_Value(item, "D_FADEINLEN"),
                                    fade_out = reaper.GetMediaItemInfo_Value(item, "D_FADEOUTLEN"),
                                    is_midi = is_midi,
                                    take_name = take_name
                                }, take)
                            else
                                response.error = track and ("Media item not found at index " .. tostring(args[2]))
                                    or ("Track not found at index " .. tostring(args[1]))
                                response.ok = false
                            end
                        else
                            response.error = "GetItemInfo requires 2 arguments (track, item)"
                            response.ok = false
                        end

                    elseif fname == "SetMIDINoteVelocity" then
                        -- args: track_index, item_index, note_index, velocity
                        if #args >= 4 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if take then
                                local ok = reaper.MIDI_SetNote(take, args[3], nil, nil, nil, nil, nil, nil, args[4], false)
                                response.ok = ok
                                response.ret = ok
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "SetMIDINoteVelocity requires 4 arguments (track, item, note, velocity)"
                            response.ok = false
                        end

                    elseif fname == "GetMIDINotes" then
                        -- args: track_index, item_index -> notes from the active MIDI take
                        if #args >= 2 then
                            local track = reaper.GetTrack(0, args[1])
                            local item = track and reaper.GetTrackMediaItem(track, args[2])
                            if not item then
                                response.error = track and ("Media item not found at index " .. tostring(args[2]))
                                    or ("Track not found at index " .. tostring(args[1]))
                                response.ok = false
                            else
                                local take = reaper.GetActiveTake(item)
                                if not take or not reaper.TakeIsMIDI(take) then
                                    response.error = "Active take is not MIDI"
                                    response.ok = false
                                else
                                    local notes, note_count = midi_note_list(take, item)
                                    response.notes = notes
                                    response.ret = note_count
                                    response.ok = true
                                end
                            end
                        else
                            response.error = "GetMIDINotes requires 2 arguments (track, item)"
                            response.ok = false
                        end

                    elseif fname == "TransposeMIDINotes" then
                        -- args: track_index, item_index, semitones, filter{}  (v1.6.0)
                        if #args >= 3 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local ctx = midi_ctx(take, item)
                                if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
                                    response.error = "Could not determine PPQ-per-quarter-note for take"
                                    response.ok = false
                                else
                                    local semitones = args[3]
                                    local filt = args[4] or {}
                                    local res = transpose_notes_pure(midi_read_notes(take), semitones, filt, ctx)
                                    reaper.Undo_BeginBlock()
                                    local wok, werr = pcall(function()
                                        for _, ch in ipairs(res.changes) do
                                            reaper.MIDI_SetNote(take, ch.index, nil, nil, nil, nil, nil, ch.new_pitch, nil, true)
                                        end
                                        reaper.MIDI_Sort(take)
                                    end)
                                    reaper.Undo_EndBlock("Transpose MIDI notes", 4)
                                    if wok then
                                        response.notes = midi_note_list(take, item)
                                        response.notes_changed = res.notes_changed
                                        response.clamped = 0
                                        response.skipped = res.skipped
                                        response.out_of_bounds = 0
                                        response.ok = true
                                    else
                                        response.error = "Transpose failed: " .. tostring(werr)
                                        response.ok = false
                                    end
                                end
                            end
                        else
                            response.error = "TransposeMIDINotes requires track_index, item_index, semitones"
                            response.ok = false
                        end

                    elseif fname == "NudgeMIDINotes" then
                        -- args: track_index, item_index, amount_beats, filter{}  (v1.6.0)
                        if #args >= 3 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local ctx = midi_ctx(take, item)
                                if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
                                    response.error = "Could not determine PPQ-per-quarter-note for take"
                                    response.ok = false
                                else
                                    local filt = args[4] or {}
                                    local delta_ppq = math.floor(args[3] * ctx.ppq_per_qn + 0.5)
                                    local res = nudge_notes_pure(midi_read_notes(take), delta_ppq, filt, ctx)
                                    if res.notes_changed > 0 then
                                        reaper.Undo_BeginBlock()
                                        local wok, werr = pcall(function()
                                            for _, ch in ipairs(res.changes) do
                                                reaper.MIDI_SetNote(take, ch.index, nil, nil, ch.new_start, ch.new_end, nil, nil, nil, true)
                                            end
                                            reaper.MIDI_Sort(take)
                                        end)
                                        reaper.Undo_EndBlock("Nudge MIDI notes", 4)
                                        if not wok then
                                            response.error = "Nudge failed: " .. tostring(werr)
                                            response.ok = false
                                        end
                                    end
                                    if not response.error then
                                        response.notes = midi_note_list(take, item)
                                        response.notes_changed = res.notes_changed
                                        response.clamped = 0
                                        response.skipped = 0
                                        response.out_of_bounds = res.out_of_bounds
                                        response.ok = true
                                    end
                                end
                            end
                        else
                            response.error = "NudgeMIDINotes requires track_index, item_index, amount_beats"
                            response.ok = false
                        end

                    elseif fname == "GetSelectedMIDINotes" then
                        -- args: track_index, item_index -> only the notes selected in REAPER (v1.6.0, read-only, D2)
                        if #args >= 2 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local sel = as_array(filter_selected((midi_note_list(take, item))))
                                response.notes = sel
                                response.ret = #sel
                                response.ok = true
                            end
                        else
                            response.error = "GetSelectedMIDINotes requires 2 arguments (track, item)"
                            response.ok = false
                        end

                    elseif fname == "SelectAllMIDINotes" then
                        -- TEST-ONLY helper (v1.6.0). No public @mcp.tool() wraps this: the
                        -- selection *writer* tool is deferred to v1.7.0 (S2). It exists solely so
                        -- the get_selected_midi_notes live test can arrange a non-empty selection
                        -- (freshly inserted notes come in unselected), proving the selected=true
                        -- value flows through and a selected note carries Shape H. Uses the proper
                        -- resolve_midi_take addressing, not the orphan GetMediaItem+take_index path.
                        -- args: track_index, item_index, select (bool, default true)
                        if #args >= 2 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local want = args[3]
                                if want == nil then want = true end
                                reaper.MIDI_SelectAll(take, want)   -- flips flags only; no sort needed
                                response.ok = true
                            end
                        else
                            response.error = "SelectAllMIDINotes requires track_index, item_index"
                            response.ok = false
                        end

                    elseif fname == "InsertMIDINoteBeats" then
                        if #args >= 5 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local item_pos = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
                                local start_qn = reaper.MIDI_GetProjQNFromPPQPos(take,
                                    reaper.MIDI_GetPPQPosFromProjTime(take, item_pos)) + args[4]
                                local ppq_start = reaper.MIDI_GetPPQPosFromProjQN(take, start_qn)
                                local ppq_end = reaper.MIDI_GetPPQPosFromProjQN(take, start_qn + args[5])
                                reaper.MIDI_InsertNote(take, false, false, ppq_start, ppq_end,
                                    args[7] or 0, args[3], args[6] or 100, false)
                                reaper.MIDI_Sort(take)
                                response.ok = true
                            end
                        else
                            response.error = "InsertMIDINoteBeats requires track_index, item_index, pitch, start_beat, length_beats"
                            response.ok = false
                        end

                    elseif fname == "GetTempoMap" then
                        local _, _, start_bpm = reaper.TimeMap_GetTimeSigAtTime(0, 0)
                        local markers = as_array({})
                        local measure_offset = 0
                        if reaper.get_config_var_string then
                            local known, value = reaper.get_config_var_string("projmeasoffs")
                            if known then measure_offset = math.floor(tonumber(value) or 0) end
                        end
                        for i = 0, reaper.CountTempoTimeSigMarkers(0) - 1 do
                            local ok, timepos, measure, beat, bpm, num, den, linear = reaper.GetTempoTimeSigMarker(0, i)
                            if ok then
                                local entry = {index = i, time = timepos, position = timepos, bpm = bpm, linear = linear,
                                               ramp = linear and true or false,
                                               bar = math.floor(measure) + 1 + measure_offset,
                                               beat = math.floor((beat + 1) * 10000 + 0.5) / 10000}
                                if num and num > 0 then
                                    entry.numerator = num
                                    entry.denominator = den
                                end
                                markers[#markers + 1] = entry
                            end
                        end
                        response.ret = start_bpm
                        response.tempo_markers = markers
                        response.ok = true

                    elseif fname == "SelectMIDINotes" then
                        if #args >= 2 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local ctx = midi_ctx(take, item)
                                if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
                                    response.error = "Could not determine PPQ-per-quarter-note for take"
                                    response.ok = false
                                else
                                    local filt = args[3] or {}
                                    local res = select_notes_pure(midi_read_notes(take), filt, ctx,
                                        args[4] ~= false, args[5] ~= false)
                                    local wok, werr = pcall(function()
                                        for _, ch in ipairs(res.changes) do
                                            reaper.MIDI_SetNote(take, ch.index, ch.selected, nil, nil, nil, nil, nil, nil, true)
                                        end
                                        if res.notes_changed > 0 then reaper.MIDI_Sort(take) end
                                    end)
                                    if wok then
                                        response.notes = midi_note_list(take, item)
                                        response.notes_changed = res.notes_changed
                                        response.clamped = 0
                                        response.skipped = 0
                                        response.out_of_bounds = 0
                                        response.ok = true
                                    else
                                        response.error = "Select failed: " .. tostring(werr)
                                        response.ok = false
                                    end
                                end
                            end
                        else
                            response.error = "SelectMIDINotes requires track_index, item_index"
                            response.ok = false
                        end

                    elseif fname == "SetMIDINote" then
                        -- args: track_index, item_index, note_index, edits{pitch?, start_beat?, length_beats?, channel?}
                        if #args >= 3 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            local note_index = args[3]
                            local edits = args[4] or {}
                            local ok0, _sel, _mut, sppq, eppq = false, nil, nil, nil, nil
                            if take then ok0, _sel, _mut, sppq, eppq = reaper.MIDI_GetNote(take, note_index) end
                            if not take then
                                response.error = err
                                response.ok = false
                            elseif not ok0 then
                                response.error = "Note not found at index " .. tostring(note_index)
                                response.ok = false
                            elseif edits.pitch == nil and edits.start_beat == nil and edits.length_beats == nil and edits.channel == nil then
                                response.error = "set_midi_note requires at least one of pitch/start_beat/length_beats/channel"
                                response.ok = false
                            elseif edits.pitch ~= nil and not valid_pitch(edits.pitch) then
                                response.error = "pitch must be an integer 0-127"
                                response.ok = false
                            elseif edits.channel ~= nil and not valid_channel(edits.channel) then
                                response.error = "channel must be an integer 0-15"
                                response.ok = false
                            elseif edits.length_beats ~= nil and not valid_length(edits.length_beats) then
                                response.error = "length_beats must be > 0"
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local ctx = midi_ctx(take, item)
                                if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
                                    response.error = "Could not determine PPQ-per-quarter-note for take"
                                    response.ok = false
                                else
                                    local timing = (edits.start_beat ~= nil or edits.length_beats ~= nil)
                                    local startIn, endIn, oob = nil, nil, false
                                    if timing then
                                        local nsp = edits.start_beat ~= nil and beats_to_take_ppq(edits.start_beat, ctx.item_start_ppq, ctx.ppq_per_qn) or nil
                                        local nlp = edits.length_beats ~= nil and len_beats_to_ppq(edits.length_beats, ctx.ppq_per_qn) or nil
                                        local fs, fe = compute_note_span(sppq, eppq, nsp, nlp)
                                        oob = note_out_of_bounds(fs, fe, ctx.item_start_ppq, ctx.item_end_ppq)
                                        if fs < ctx.item_start_ppq then     -- REAPER floors at item start; clamp, keep length
                                            fe = fe + (ctx.item_start_ppq - fs)
                                            fs = ctx.item_start_ppq
                                        end
                                        startIn, endIn = fs, fe
                                    end
                                    reaper.Undo_BeginBlock()
                                    local wok, werr = pcall(function()
                                        reaper.MIDI_SetNote(take, note_index, nil, nil, startIn, endIn, edits.channel, edits.pitch, nil, true)
                                        reaper.MIDI_Sort(take)
                                    end)
                                    reaper.Undo_EndBlock("Set MIDI note", 4)
                                    if wok then
                                        response.notes = midi_note_list(take, item)
                                        response.notes_changed = 1
                                        response.clamped = 0
                                        response.skipped = 0
                                        response.out_of_bounds = oob and 1 or 0
                                        response.ok = true
                                    else
                                        response.error = "Set note failed: " .. tostring(werr)
                                        response.ok = false
                                    end
                                end
                            end
                        else
                            response.error = "SetMIDINote requires track_index, item_index, note_index"
                            response.ok = false
                        end

                    elseif fname == "RampMIDINoteVelocities" then
                        -- args: track_index, item_index, start_velocity, end_velocity, filter{}
                        if #args >= 4 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local ctx = midi_ctx(take, item)
                                if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
                                    response.error = "Could not determine PPQ-per-quarter-note for take"
                                    response.ok = false
                                else
                                    local filt = args[5] or {}
                                    local res = midi_ramp_velocities(midi_read_notes(take), filt, ctx, args[3], args[4])
                                    if res.notes_changed > 0 then
                                        reaper.Undo_BeginBlock()
                                        local wok, werr = pcall(function()
                                            for _, ch in ipairs(res.changes) do
                                                reaper.MIDI_SetNote(take, ch.index, nil, nil, nil, nil, nil, nil, ch.new_vel, true)
                                            end
                                            reaper.MIDI_Sort(take)
                                        end)
                                        reaper.Undo_EndBlock("Ramp MIDI note velocities", 4)
                                        if not wok then
                                            response.error = "Ramp failed: " .. tostring(werr)
                                            response.ok = false
                                        end
                                    end
                                    if not response.error then
                                        response.notes = midi_note_list(take, item)
                                        response.notes_changed = res.notes_changed
                                        response.clamped = res.clamped
                                        response.skipped = 0
                                        response.out_of_bounds = 0
                                        response.ok = true
                                    end
                                end
                            end
                        else
                            response.error = "RampMIDINoteVelocities requires track, item, start_velocity, end_velocity"
                            response.ok = false
                        end

                    elseif fname == "ScaleMIDINoteVelocities" then
                        -- args: track, item, mode, ratio, value, pivot, filter{}  (validation done server-side)
                        if #args >= 6 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local ctx = midi_ctx(take, item)
                                if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
                                    response.error = "Could not determine PPQ-per-quarter-note for take"
                                    response.ok = false
                                else
                                    local opts = {mode = args[3], ratio = args[4], value = args[5], pivot = args[6]}
                                    local filt = args[7] or {}
                                    local out, stats = compute_scaled_velocities(midi_read_notes(take), opts, filt, ctx)
                                    if stats.notes_changed > 0 then
                                        reaper.Undo_BeginBlock()
                                        local wok, werr = pcall(function()
                                            for _, ch in ipairs(out) do
                                                if ch.changed then
                                                    reaper.MIDI_SetNote(take, ch.index, nil, nil, nil, nil, nil, nil, ch.new_vel, true)
                                                end
                                            end
                                            reaper.MIDI_Sort(take)
                                        end)
                                        reaper.Undo_EndBlock("Scale MIDI note velocities", 4)
                                        if not wok then
                                            response.error = "Scale velocities failed: " .. tostring(werr)
                                            response.ok = false
                                        end
                                    end
                                    if not response.error then
                                        response.notes = midi_note_list(take, item)
                                        response.notes_changed = stats.notes_changed
                                        response.clamped = stats.clamped
                                        response.skipped = 0
                                        response.out_of_bounds = 0
                                        response.pivot_used = stats.pivot_used
                                        response.ok = true
                                    end
                                end
                            end
                        else
                            response.error = "ScaleMIDINoteVelocities requires track, item, mode, ratio, value, pivot"
                            response.ok = false
                        end

                    elseif fname == "StrumMIDINotes" then
                        -- args: track, item, spread_beats, direction, chord_window_beats, filter{}
                        if #args >= 5 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local ctx = midi_ctx(take, item)
                                if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
                                    response.error = "Could not determine PPQ-per-quarter-note for take"
                                    response.ok = false
                                else
                                    local opts = {
                                        spread_ppq = args[3] * ctx.ppq_per_qn,
                                        direction = args[4],
                                        chord_window_ppq = args[5] * ctx.ppq_per_qn,
                                    }
                                    local filt = args[6] or {}
                                    local res = strum_notes_pure(midi_read_notes(take), opts, filt, ctx)
                                    if res.notes_changed > 0 then
                                        reaper.Undo_BeginBlock()
                                        local wok, werr = pcall(function()
                                            for _, ch in ipairs(res.changes) do
                                                reaper.MIDI_SetNote(take, ch.index, nil, nil, ch.new_start, ch.new_end, nil, nil, nil, true)
                                            end
                                            reaper.MIDI_Sort(take)
                                        end)
                                        reaper.Undo_EndBlock("Strum MIDI", 4)
                                        if not wok then
                                            response.error = "Strum failed: " .. tostring(werr)
                                            response.ok = false
                                        end
                                    end
                                    if not response.error then
                                        response.notes = midi_note_list(take, item)
                                        response.notes_changed = res.notes_changed
                                        response.clamped = 0
                                        response.skipped = 0
                                        response.out_of_bounds = res.out_of_bounds
                                        response.ok = true
                                    end
                                end
                            end
                        else
                            response.error = "StrumMIDINotes requires track, item, spread_beats, direction, chord_window_beats"
                            response.ok = false
                        end

                    elseif fname == "SnapMIDINotesToScale" then
                        -- args: track, item, root, mode, direction, filter{}  (v1.6.0)
                        if #args >= 5 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                -- mode: a name from MODE_INTERVALS, or a custom interval list
                                local intervals = resolve_mode_intervals(args[4])
                                if not intervals or #intervals == 0 then
                                    response.error = "Unknown scale mode: " .. tostring(args[4])
                                    response.ok = false
                                else
                                    local item = reaper.GetMediaItemTake_Item(take)
                                    local ctx = midi_ctx(take, item)
                                    if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
                                        response.error = "Could not determine PPQ-per-quarter-note for take"
                                        response.ok = false
                                    else
                                        local scale_pcs = scale_pitch_classes(args[3], intervals)
                                        local filt = args[6] or {}
                                        local res = snap_notes_to_scale_pure(midi_read_notes(take), filt, ctx,
                                                                             scale_pcs, args[5])
                                        reaper.Undo_BeginBlock()
                                        local wok, werr = pcall(function()
                                            for _, ch in ipairs(res.changes) do
                                                reaper.MIDI_SetNote(take, ch.index, nil, nil, nil, nil, nil, ch.new_pitch, nil, true)
                                            end
                                            reaper.MIDI_Sort(take)
                                        end)
                                        reaper.Undo_EndBlock("Snap MIDI notes to scale", 4)
                                        if wok then
                                            response.notes = midi_note_list(take, item)
                                            response.notes_changed = res.notes_changed
                                            response.clamped = 0
                                            response.skipped = res.skipped
                                            response.out_of_bounds = 0
                                            response.ok = true
                                        else
                                            response.error = "Snap to scale failed: " .. tostring(werr)
                                            response.ok = false
                                        end
                                    end
                                end
                            end
                        else
                            response.error = "SnapMIDINotesToScale requires track_index, item_index, root, mode, direction"
                            response.ok = false
                        end

                    elseif fname == "QuantizeMIDINotes" then
                        -- args: track, item, grid, strength, swing, filter{}  (v1.6.0)
                        if #args >= 5 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local ctx = midi_ctx(take, item)
                                if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
                                    response.error = "Could not determine PPQ-per-quarter-note for take"
                                    response.ok = false
                                elseif not (args[3] and args[3] > 0) then
                                    response.error = "grid must be > 0"
                                    response.ok = false
                                else
                                    -- give each note its PROJECT QN + length-in-QN; the grid math is
                                    -- QN-native (tempo-safe) while the filter still runs on PPQ
                                    local notes = midi_read_notes(take)
                                    for _, n in ipairs(notes) do
                                        n.qn = reaper.MIDI_GetProjQNFromPPQPos(take, n.startppq)
                                        n.len_qn = reaper.MIDI_GetProjQNFromPPQPos(take, n.endppq) - n.qn
                                    end
                                    local filt = args[6] or {}
                                    local res = quantize_notes(notes, args[3], args[4], args[5], filt, ctx)
                                    reaper.Undo_BeginBlock()
                                    local wok, werr = pcall(function()
                                        for _, ch in ipairs(res.changes) do
                                            -- a start clamped to the item edge uses the exact item_start_ppq:
                                            -- round-tripping it through QN could land a hair early, and REAPER
                                            -- refuses any note before the item start outright [D10].
                                            local ns = ch.at_item_start and ctx.item_start_ppq
                                                       or reaper.MIDI_GetPPQPosFromProjQN(take, ch.new_qn)
                                            local ne = reaper.MIDI_GetPPQPosFromProjQN(take, ch.new_end_qn)
                                            reaper.MIDI_SetNote(take, ch.index, nil, nil, ns, ne, nil, nil, nil, true)
                                        end
                                        reaper.MIDI_Sort(take)
                                    end)
                                    reaper.Undo_EndBlock("Quantize MIDI notes", 4)
                                    if wok then
                                        response.notes = midi_note_list(take, item)
                                        response.notes_changed = res.notes_changed
                                        response.clamped = 0
                                        response.skipped = 0
                                        response.out_of_bounds = res.out_of_bounds
                                        response.ok = true
                                    else
                                        response.error = "Quantize failed: " .. tostring(werr)
                                        response.ok = false
                                    end
                                end
                            end
                        else
                            response.error = "QuantizeMIDINotes requires track_index, item_index, grid, strength, swing"
                            response.ok = false
                        end

                    elseif fname == "StretchMIDINotes" then
                        -- args: track, item, factor, opts{pivot_beat?, + the 5 filter keys}  (v1.6.0)
                        if #args >= 4 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local ctx = midi_ctx(take, item)
                                if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
                                    response.error = "Could not determine PPQ-per-quarter-note for take"
                                    response.ok = false
                                elseif not (args[3] and args[3] > 0) then
                                    response.error = "factor must be > 0"
                                    response.ok = false
                                else
                                    -- opts doubles as the filter: note_in_filter reads only its own 5
                                    -- keys and ignores the extra pivot_beat, so one object serves both
                                    local opts = args[4] or {}
                                    local pivot_ppq = nil
                                    if opts.pivot_beat ~= nil then
                                        pivot_ppq = ctx.item_start_ppq + opts.pivot_beat * ctx.ppq_per_qn
                                    end
                                    local res = stretch_notes(midi_read_notes(take), args[3], pivot_ppq, opts, ctx)
                                    reaper.Undo_BeginBlock()
                                    local wok, werr = pcall(function()
                                        for _, ch in ipairs(res.changes) do
                                            reaper.MIDI_SetNote(take, ch.index, nil, nil, ch.new_start, ch.new_end, nil, nil, nil, true)
                                        end
                                        reaper.MIDI_Sort(take)
                                    end)
                                    reaper.Undo_EndBlock("Stretch MIDI notes", 4)
                                    if wok then
                                        response.notes = midi_note_list(take, item)
                                        response.notes_changed = res.notes_changed
                                        response.clamped = 0
                                        response.skipped = 0
                                        response.out_of_bounds = res.out_of_bounds
                                        response.ok = true
                                    else
                                        response.error = "Stretch failed: " .. tostring(werr)
                                        response.ok = false
                                    end
                                end
                            end
                        else
                            response.error = "StretchMIDINotes requires track_index, item_index, factor"
                            response.ok = false
                        end

                    elseif fname == "LegatoMIDINotes" then
                        -- args: track, item, mode, voice, max_gap_beats, length_beats, filter{}
                        if #args >= 6 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local ctx = midi_ctx(take, item)
                                if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
                                    response.error = "Could not determine PPQ-per-quarter-note for take"
                                    response.ok = false
                                else
                                    local opts = {
                                        mode = args[3],
                                        voice = args[4],
                                        max_gap_ppq = args[5] * ctx.ppq_per_qn,
                                        length_ppq = args[6] * ctx.ppq_per_qn,
                                    }
                                    local filt = args[7] or {}
                                    local res = legato_pure(midi_read_notes(take), opts, filt, ctx)
                                    reaper.Undo_BeginBlock()
                                    local wok, werr = pcall(function()
                                        for _, ch in ipairs(res.changes) do
                                            -- end only: legato never moves a start
                                            reaper.MIDI_SetNote(take, ch.index, nil, nil, nil, ch.new_end, nil, nil, nil, true)
                                        end
                                        reaper.MIDI_Sort(take)
                                    end)
                                    reaper.Undo_EndBlock("Legato MIDI", 4)
                                    if wok then
                                        response.notes = midi_note_list(take, item)
                                        response.notes_changed = res.notes_changed
                                        response.clamped = 0
                                        response.skipped = 0
                                        response.out_of_bounds = res.out_of_bounds
                                        response.gaps_preserved = res.gaps_preserved
                                        response.ok = true
                                    else
                                        response.error = "Legato failed: " .. tostring(werr)
                                        response.ok = false
                                    end
                                end
                            end
                        else
                            response.error = "LegatoMIDINotes requires track, item, mode, voice, max_gap_beats, length_beats"
                            response.ok = false
                        end

                    elseif fname == "HumanizeMIDINotes" then
                        -- args: track, item, timing_offsets[] (beats), velocity_offsets[], filter{}
                        -- Offsets arrive PRE-DRAWN from Python's seeded RNG: no dice here (D8).
                        if #args >= 4 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local ctx = midi_ctx(take, item)
                                if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
                                    response.error = "Could not determine PPQ-per-quarter-note for take"
                                    response.ok = false
                                else
                                    local toff_beats = args[3] or {}
                                    local voff = args[4] or {}
                                    local filt = args[5] or {}
                                    local toff_ppq = {}
                                    for i = 1, #toff_beats do
                                        toff_ppq[i] = math.floor(toff_beats[i] * ctx.ppq_per_qn + 0.5)
                                    end
                                    local recs, stats = humanize_midi_notes_pure(midi_read_notes(take),
                                                                                 filt, ctx, toff_ppq, voff)
                                    reaper.Undo_BeginBlock()
                                    local wok, werr = pcall(function()
                                        for _, r in ipairs(recs) do
                                            -- nil for every facet not being changed, so an
                                            -- untouched start/velocity is left exactly as it was
                                            reaper.MIDI_SetNote(take, r.index, nil, nil,
                                                r.timing_changed and r.new_start or nil,
                                                r.timing_changed and r.new_end or nil,
                                                nil, nil,
                                                r.vel_changed and r.new_vel or nil, true)
                                        end
                                        reaper.MIDI_Sort(take)
                                    end)
                                    reaper.Undo_EndBlock("Humanize MIDI", 4)
                                    if wok then
                                        response.notes = midi_note_list(take, item)
                                        response.notes_changed = stats.notes_changed
                                        response.clamped = stats.clamped
                                        response.skipped = 0
                                        response.out_of_bounds = stats.out_of_bounds
                                        response.ok = true
                                    else
                                        response.error = "Humanize failed: " .. tostring(werr)
                                        response.ok = false
                                    end
                                end
                            end
                        else
                            response.error = "HumanizeMIDINotes requires track, item, timing_offsets, velocity_offsets"
                            response.ok = false
                        end

                    elseif fname == "RemoveOverlappingMIDINotes" then
                        -- args: track, item, mode, min_length_beats, filter{}   (v1.6.0)
                        -- The only count-CHANGING tool: it deletes notes. Deletes run descending.
                        if args[1] ~= nil and args[2] ~= nil then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if not take then
                                response.error = err
                                response.ok = false
                            else
                                local item = reaper.GetMediaItemTake_Item(take)
                                local ctx = midi_ctx(take, item)
                                local mode = args[3] or "trim"
                                if not (ctx.ppq_per_qn and ctx.ppq_per_qn > 0) then
                                    response.error = "Could not determine PPQ-per-quarter-note for take"
                                    response.ok = false
                                elseif mode ~= "trim" and mode ~= "delete" then
                                    response.error = "mode must be 'trim' or 'delete'"
                                    response.ok = false
                                else
                                    local filt = args[5] or {}
                                    -- scope FIRST: an out-of-scope note must be invisible to overlap
                                    -- detection, not merely spared from the edit
                                    local scoped = {}
                                    for _, n in ipairs(midi_read_notes(take)) do
                                        if note_in_filter(n, filt, ctx) then scoped[#scoped + 1] = n end
                                    end
                                    local res = remove_overlaps_pure(scoped, {
                                        mode = mode,
                                        min_length_ppq = (args[4] or 0) * ctx.ppq_per_qn,
                                    })
                                    reaper.Undo_BeginBlock()
                                    local wok, werr = pcall(function()
                                        for _, e in ipairs(res.edits) do        -- trims first...
                                            reaper.MIDI_SetNote(take, e.index, nil, nil, nil, e.new_end, nil, nil, nil, true)
                                        end
                                        for _, idx in ipairs(res.removals) do   -- ...then deletes, descending
                                            reaper.MIDI_DeleteNote(take, idx)
                                        end
                                        reaper.MIDI_Sort(take)
                                    end)
                                    reaper.Undo_EndBlock("Remove overlapping MIDI notes", 4)
                                    if wok then
                                        response.notes = midi_note_list(take, item)
                                        response.mode = mode
                                        response.notes_changed = res.trimmed   -- 0 in delete mode
                                        response.clamped = 0
                                        response.skipped = 0
                                        response.out_of_bounds = 0
                                        response.trimmed = res.trimmed
                                        response.deduped = res.deduped
                                        response.deleted = res.deleted
                                        response.notes_removed = res.deduped + res.deleted
                                        response.ok = true
                                    else
                                        response.error = "Remove overlapping failed: " .. tostring(werr)
                                        response.ok = false
                                    end
                                end
                            end
                        else
                            response.error = "RemoveOverlappingMIDINotes requires track_index, item_index"
                            response.ok = false
                        end

                    elseif fname == "Track_GetPeakInfo" then
                        -- args: track_index, channel -> current peak in dB
                        if #args >= 2 then
                            local track
                            if args[1] == -1 then
                                track = reaper.GetMasterTrack(0)
                            else
                                track = reaper.GetTrack(0, args[1])
                            end
                            if track then
                                local peak = reaper.Track_GetPeakInfo(track, args[2])
                                local peak_db = -150
                                if peak > 0 then
                                    peak_db = 20 * math.log(peak, 10)
                                end
                                response.ret = peak_db
                                response.ok = true
                            else
                                response.error = "Track not found at index " .. tostring(args[1])
                                response.ok = false
                            end
                        else
                            response.error = "Track_GetPeakInfo requires 2 arguments (track, channel)"
                            response.ok = false
                        end

                    elseif fname == "Track_GetPeakHoldDB" then
                        -- args: track_index, channel -> held peak (dB) since last meter reset
                        if #args >= 2 then
                            local track
                            if args[1] == -1 then
                                track = reaper.GetMasterTrack(0)
                            else
                                track = reaper.GetTrack(0, args[1])
                            end
                            if track then
                                -- API returns dB/100 (0.01 == 1 dB)
                                response.ret = reaper.Track_GetPeakHoldDB(track, args[2], false) * 100
                                response.ok = true
                            else
                                response.error = "Track not found at index " .. tostring(args[1])
                                response.ok = false
                            end
                        else
                            response.error = "Track_GetPeakHoldDB requires 2 arguments (track, channel)"
                            response.ok = false
                        end

                    elseif fname == "ClearAllPeakIndicators" then
                        -- reset peak hold on master + all tracks (clearOnRead flag)
                        local master = reaper.GetMasterTrack(0)
                        if master then
                            reaper.Track_GetPeakHoldDB(master, 0, true)
                            reaper.Track_GetPeakHoldDB(master, 1, true)
                        end
                        for i = 0, reaper.CountTracks(0) - 1 do
                            local tr = reaper.GetTrack(0, i)
                            if tr then
                                reaper.Track_GetPeakHoldDB(tr, 0, true)
                                reaper.Track_GetPeakHoldDB(tr, 1, true)
                            end
                        end
                        response.ret = true
                        response.ok = true

                    elseif fname == "MIDI_DeleteNote" then
                        -- args: track, item, note_index
                        if #args >= 3 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if take then
                                local ok2 = reaper.MIDI_DeleteNote(take, args[3])
                                reaper.MIDI_Sort(take)
                                response.ret = ok2
                                response.ok = ok2
                                if not ok2 then response.error = "Note not found at index " .. tostring(args[3]) end
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "MIDI_DeleteNote requires 3 arguments (track, item, note_index)"
                            response.ok = false
                        end

                    elseif fname == "SplitMediaItem" then
                        -- args: track, item, position (project seconds). Returns right-half item index.
                        if #args >= 3 then
                            local track = reaper.GetTrack(0, args[1])
                            local item = track and reaper.GetTrackMediaItem(track, args[2])
                            if item then
                                local right = reaper.SplitMediaItem(item, args[3])
                                if right then
                                    local right_index = -1
                                    for i = 0, reaper.CountTrackMediaItems(track) - 1 do
                                        if reaper.GetTrackMediaItem(track, i) == right then
                                            right_index = i
                                            break
                                        end
                                    end
                                    reaper.UpdateArrange()
                                    response.ret = right_index
                                    response.ok = true
                                else
                                    response.error = "Split failed (position outside the item?)"
                                    response.ok = false
                                end
                            else
                                response.error = track and ("Media item not found at index " .. tostring(args[2]))
                                    or ("Track not found at index " .. tostring(args[1]))
                                response.ok = false
                            end
                        else
                            response.error = "SplitMediaItem requires 3 arguments (track, item, position)"
                            response.ok = false
                        end

                    elseif fname == "DuplicateItem" then
                        -- args: track, item -> action 41295 "Item: Duplicate items"
                        if #args >= 2 then
                            local ok2, err = run_item_action(args[1], args[2], 41295)
                            response.ok = ok2
                            response.ret = ok2
                            if not ok2 then response.error = err end
                        else
                            response.error = "DuplicateItem requires 2 arguments (track, item)"
                            response.ok = false
                        end

                    elseif fname == "GetMIDIItemInfo" then
                        -- args: track, item
                        if #args >= 2 then
                            local track = reaper.GetTrack(0, args[1])
                            local item = track and reaper.GetTrackMediaItem(track, args[2])
                            if item then
                                local take = reaper.GetActiveTake(item)
                                local is_midi = take and reaper.TakeIsMIDI(take) or false
                                local note_count = 0
                                if is_midi then
                                    local _, notes = reaper.MIDI_CountEvts(take)
                                    note_count = notes
                                end
                                response.ok = true
                                response.info = {
                                    position = reaper.GetMediaItemInfo_Value(item, "D_POSITION"),
                                    length = reaper.GetMediaItemInfo_Value(item, "D_LENGTH"),
                                    is_midi = is_midi,
                                    note_count = note_count
                                }
                            else
                                response.error = track and ("Media item not found at index " .. tostring(args[2]))
                                    or ("Track not found at index " .. tostring(args[1]))
                                response.ok = false
                            end
                        else
                            response.error = "GetMIDIItemInfo requires 2 arguments (track, item)"
                            response.ok = false
                        end

                    elseif fname == "ClearMIDIItem" then
                        -- args: track, item -> remove all MIDI events from the active take
                        if #args >= 2 then
                            local take, err = resolve_midi_take(args[1], args[2])
                            if take then
                                reaper.MIDI_SetAllEvts(take, "")
                                reaper.MIDI_Sort(take)
                                response.ret = true
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "ClearMIDIItem requires 2 arguments (track, item)"
                            response.ok = false
                        end

                    elseif fname == "TrackFX_GetPresetList" then
                        -- args: track, fx. REAPER's API cannot enumerate preset NAMES;
                        -- return the count plus the current preset name/index.
                        if #args >= 2 then
                            local track
                            if args[1] == -1 then track = reaper.GetMasterTrack(0)
                            else track = reaper.GetTrack(0, args[1]) end
                            if track then
                                local idx, count = reaper.TrackFX_GetPresetIndex(track, args[2])
                                local _, cur = reaper.TrackFX_GetPreset(track, args[2], "")
                                response.ok = true
                                response.preset_count = count
                                response.current_index = idx
                                response.current_preset = cur
                                response.note = "REAPER's API cannot list preset names; use set_fx_preset with a known name"
                            else
                                response.error = "Track not found at index " .. tostring(args[1])
                                response.ok = false
                            end
                        else
                            response.error = "TrackFX_GetPresetList requires 2 arguments (track, fx)"
                            response.ok = false
                        end

                    elseif fname == "TrackFX_SavePreset" then
                        -- Honest unsupported: vanilla ReaScript has no API to save a named FX preset.
                        response.ok = false
                        response.error = "Not supported: REAPER's API cannot save named FX presets. "
                            .. "Save manually via the FX window's preset menu (+ button), or use "
                            .. "get_track_fx_chunk to capture the current FX state instead."

                    elseif fname == "CountEnvelopePoints" then
                        -- args: track, envelope_name
                        if #args >= 2 then
                            local env, err = resolve_envelope(args[1], args[2])
                            if env then
                                response.ret = reaper.CountEnvelopePoints(env)
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "CountEnvelopePoints requires 2 arguments (track, envelope_name)"
                            response.ok = false
                        end

                    elseif fname == "GetEnvelopePoints" then
                        -- args: track, envelope_name
                        if #args >= 2 then
                            local env, err, track = resolve_envelope(args[1], args[2])
                            if env then
                                local volume = is_volume_envelope(track, env)
                                local points = as_array({})
                                local count = reaper.CountEnvelopePoints(env)
                                for p = 0, count - 1 do
                                    local ok2, time, value, shape, tension, selected =
                                        reaper.GetEnvelopePoint(env, p)
                                    if ok2 then
                                        points[#points + 1] = describe_envelope_point(env, volume, {
                                            index = p, time = time, value = value,
                                            shape = shape, tension = tension, selected = selected
                                        })
                                    end
                                end
                                response.points = points
                                response.ret = count
                                if volume then response.scaling = envelope_scaling(env) end
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "GetEnvelopePoints requires 2 arguments (track, envelope_name)"
                            response.ok = false
                        end

                    elseif fname == "DeleteEnvelopePoint" then
                        -- args: track, envelope_name, point_index
                        if #args >= 3 then
                            local env, err = resolve_envelope(args[1], args[2])
                            if env then
                                local ok2 = reaper.DeleteEnvelopePointEx(env, -1, args[3])
                                reaper.Envelope_SortPoints(env)
                                reaper.UpdateArrange()
                                response.ret = ok2
                                response.ok = ok2
                                if not ok2 then response.error = "Point not found at index " .. tostring(args[3]) end
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "DeleteEnvelopePoint requires 3 arguments (track, envelope_name, point_index)"
                            response.ok = false
                        end

                    elseif fname == "ClearEnvelope" then
                        -- args: track, envelope_name -> delete all points (explicit loop;
                        -- DeleteEnvelopePointRange can leave a point behind)
                        if #args >= 2 then
                            local env, err = resolve_envelope(args[1], args[2])
                            if env then
                                local count = reaper.CountEnvelopePoints(env)
                                for p = count - 1, 0, -1 do
                                    reaper.DeleteEnvelopePointEx(env, -1, p)
                                end
                                reaper.Envelope_SortPoints(env)
                                reaper.UpdateArrange()
                                response.remaining = reaper.CountEnvelopePoints(env)
                                response.ret = true
                                response.ok = true
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "ClearEnvelope requires 2 arguments (track, envelope_name)"
                            response.ok = false
                        end

                    elseif fname == "SetEnvelopeArm" then
                        -- args: track, envelope_name, arm. No direct API; edit the state chunk's ARM flag.
                        if #args >= 3 then
                            local env, err = resolve_envelope(args[1], args[2])
                            if env then
                                local ok2, chunk = reaper.GetEnvelopeStateChunk(env, "", false)
                                if ok2 and chunk then
                                    local flag = args[3] and "1" or "0"
                                    local new_chunk, n = chunk:gsub("\nARM %d", "\nARM " .. flag, 1)
                                    if n > 0 then
                                        reaper.SetEnvelopeStateChunk(env, new_chunk, false)
                                        response.ret = true
                                        response.ok = true
                                    else
                                        response.error = "ARM flag not found in envelope state"
                                        response.ok = false
                                    end
                                else
                                    response.error = "Could not read envelope state"
                                    response.ok = false
                                end
                            else
                                response.error = err
                                response.ok = false
                            end
                        else
                            response.error = "SetEnvelopeArm requires 3 arguments (track, envelope_name, arm)"
                            response.ok = false
                        end

                    elseif fname == "GetUndoState" then
                        -- next undo/redo action labels (nil-safe)
                        response.can_undo = reaper.Undo_CanUndo2(0)
                        response.can_redo = reaper.Undo_CanRedo2(0)
                        response.ok = true

                    elseif fname == "SetTimeSignature" then
                        -- args: numerator, denominator -> tempo/time-sig marker at project start
                        if #args >= 2 then
                            local _, _, bpm = reaper.TimeMap_GetTimeSigAtTime(0, 0)
                            local ok2 = reaper.SetTempoTimeSigMarker(0, -1, 0, -1, -1, bpm, args[1], args[2], false)
                            reaper.UpdateTimeline()
                            response.ret = ok2
                            response.ok = ok2
                            if not ok2 then response.error = "SetTempoTimeSigMarker failed" end
                        else
                            response.error = "SetTimeSignature requires 2 arguments (numerator, denominator)"
                            response.ok = false
                        end

                    elseif fname == "RenderProject" then
                        if #args >= 1 and type(args[1]) == "string" and args[1] ~= "" then
                            local result = RenderProject(args[1], tonumber(args[2]) or -1,
                                                         tonumber(args[3]) or -1,
                                                         tonumber(args[4]) or 0, args[5],
                                                         args[6] == true, tonumber(args[7]), args[8])
                            for k, v in pairs(result) do
                                response[k] = v
                            end
                        else
                            response.error = "RenderProject requires output_path (string)"
                            response.ok = false
                        end

                    elseif fname == "IsTrackVisible" then
                        -- Check if track is visible in TCP/MCP
                        if #args >= 2 then
                            local visible = reaper.IsTrackVisible(args[1], args[2])
                            response.ok = true
                            response.ret = visible
                        else
                            response.error = "IsTrackVisible requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "SetOnlyTrackSelected" then
                        -- Set only one track selected
                        if #args >= 1 then
                            local track = args[1]
                            -- Handle track index
                            if type(track) == "number" then
                                track = reaper.GetTrack(0, track)
                            end
                            if track then
                                reaper.SetOnlyTrackSelected(track)
                                response.ok = true
                            else
                                response.error = "Track not found"
                                response.ok = false
                            end
                        else
                            response.error = "SetOnlyTrackSelected requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "NamedCommandLookup" then
                        -- Look up named command
                        if #args >= 1 then
                            local cmd_id = reaper.NamedCommandLookup(args[1])
                            response.ok = true
                            response.ret = cmd_id
                        else
                            response.error = "NamedCommandLookup requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "ReverseNamedCommandLookup" then
                        -- Reverse command lookup
                        if #args >= 2 then
                            local name = reaper.ReverseNamedCommandLookup(args[1], args[2])
                            response.ok = true
                            response.ret = name or ""
                        else
                            response.error = "ReverseNamedCommandLookup requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "GetToggleCommandStateEx" then
                        -- Get toggle command state for section
                        if #args >= 2 then
                            local state = reaper.GetToggleCommandStateEx(args[1], args[2])
                            response.ok = true
                            response.ret = state
                        else
                            response.error = "GetToggleCommandStateEx requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "RefreshToolbar" then
                        -- Refresh toolbar
                        if #args >= 1 then
                            reaper.RefreshToolbar(args[1])
                            response.ok = true
                        else
                            response.error = "RefreshToolbar requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "EnumerateFiles" then
                        -- Enumerate files
                        if #args >= 2 then
                            local file = reaper.EnumerateFiles(args[1], args[2])
                            response.ok = true
                            response.ret = file or ""
                        else
                            response.error = "EnumerateFiles requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "EnumerateSubdirectories" then
                        -- Enumerate subdirectories
                        if #args >= 2 then
                            local dir = reaper.EnumerateSubdirectories(args[1], args[2])
                            response.ok = true
                            response.ret = dir or ""
                        else
                            response.error = "EnumerateSubdirectories requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "IsProjectDirty" then
                        -- Check if project is dirty
                        if #args >= 1 then
                            local dirty = reaper.IsProjectDirty(args[1])
                            response.ok = true
                            response.ret = dirty
                        else
                            response.error = "IsProjectDirty requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "GetResourcePath" then
                        -- Get resource path
                        local path = reaper.GetResourcePath()
                        response.ok = true
                        response.ret = path
                    
                    elseif fname == "GetExePath" then
                        -- Get exe path
                        local path = reaper.GetExePath()
                        response.ok = true
                        response.ret = path
                    
                    elseif fname == "GetExtState" then
                        -- Get extended state
                        if #args >= 2 then
                            local value = reaper.GetExtState(args[1], args[2])
                            response.ok = true
                            response.ret = value or ""
                        else
                            response.error = "GetExtState requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "SetExtState" then
                        -- Set extended state
                        if #args >= 4 then
                            reaper.SetExtState(args[1], args[2], args[3], args[4])
                            response.ok = true
                        else
                            response.error = "SetExtState requires 4 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "HasExtState" then
                        -- Check if extended state exists
                        if #args >= 2 then
                            local exists = reaper.HasExtState(args[1], args[2])
                            response.ok = true
                            response.ret = exists
                        else
                            response.error = "HasExtState requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "DeleteExtState" then
                        -- Delete extended state
                        if #args >= 3 then
                            reaper.DeleteExtState(args[1], args[2], args[3])
                            response.ok = true
                        else
                            response.error = "DeleteExtState requires 3 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "DockWindowActivate" then
                        -- Activate docker window
                        if #args >= 1 then
                            reaper.DockWindowActivate(args[1])
                            response.ok = true
                        else
                            response.error = "DockWindowActivate requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "DockWindowAddEx" then
                        -- Add window to docker
                        if #args >= 4 then
                            reaper.DockWindowAddEx(args[1], args[2], args[3], args[4])
                            response.ok = true
                        else
                            response.error = "DockWindowAddEx requires 4 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "DockWindowRefresh" then
                        -- Refresh docker windows
                        reaper.DockWindowRefresh()
                        response.ok = true
                    
                    elseif fname == "DockWindowRefreshByName" then
                        -- Refresh docker window by name
                        if #args >= 1 then
                            reaper.DockWindowRefreshByName(args[1])
                            response.ok = true
                        else
                            response.error = "DockWindowRefreshByName requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "DockGetPosition" then
                        -- Get docker position
                        if #args >= 1 then
                            local pos = reaper.DockGetPosition(args[1])
                            response.ok = true
                            response.ret = pos
                        else
                            response.error = "DockGetPosition requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "DeleteTakeFromMediaItem" then
                        -- Delete take from item
                        if #args >= 1 then
                            local result = reaper.DeleteTakeFromMediaItem(args[1])
                            response.ok = result
                        else
                            response.error = "DeleteTakeFromMediaItem requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "GetNumTakeMarkers" then
                        -- Get number of take markers
                        if #args >= 1 then
                            local count = reaper.GetNumTakeMarkers(args[1])
                            response.ok = true
                            response.ret = count
                        else
                            response.error = "GetNumTakeMarkers requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "GetTakeMarker" then
                        -- Get take marker info
                        if #args >= 2 then
                            local position, name, color = reaper.GetTakeMarker(args[1], args[2])
                            response.ok = true
                            response.position = position
                            response.name = name or ""
                            response.color = color or 0
                        else
                            response.error = "GetTakeMarker requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "SetTakeMarker" then
                        -- Set/add take marker
                        if #args >= 5 then
                            local idx = reaper.SetTakeMarker(args[1], args[2], args[3], args[4], args[5])
                            response.ok = true
                            response.ret = idx
                        else
                            response.error = "SetTakeMarker requires 5 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "DeleteTakeMarker" then
                        -- Delete take marker
                        if #args >= 2 then
                            local result = reaper.DeleteTakeMarker(args[1], args[2])
                            response.ok = result
                        else
                            response.error = "DeleteTakeMarker requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "CountTakeEnvelopes" then
                        -- Count take envelopes
                        if #args >= 1 then
                            local count = reaper.CountTakeEnvelopes(args[1])
                            response.ok = true
                            response.ret = count
                        else
                            response.error = "CountTakeEnvelopes requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "GetTakeEnvelopeByName" then
                        -- Get take envelope by name
                        if #args >= 2 then
                            local env = reaper.GetTakeEnvelopeByName(args[1], args[2])
                            response.ok = true
                            response.ret = env
                        else
                            response.error = "GetTakeEnvelopeByName requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "EnumProjectMarkers3" then
                        -- Enumerate project markers with color
                        if #args >= 2 then
                            local retval, isrgn, pos, rgnend, name, markrgnindexnumber, color = reaper.EnumProjectMarkers3(args[1], args[2])
                            response.ok = retval > 0
                            response.isrgn = isrgn
                            response.pos = pos
                            response.rgnend = rgnend
                            response.name = name or ""
                            response.markrgnindexnumber = markrgnindexnumber
                            response.color = color
                        else
                            response.error = "EnumProjectMarkers3 requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "SetProjectMarker" then
                        -- Set project marker
                        if #args >= 5 then
                            local result = reaper.SetProjectMarker(args[1], args[2], args[3], args[4], args[5])
                            response.ok = result
                        else
                            response.error = "SetProjectMarker requires 5 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "SetProjectMarker3" then
                        -- Set project marker with color
                        if #args >= 7 then
                            local result = reaper.SetProjectMarker3(args[1], args[2], args[3], args[4], args[5], args[6], args[7])
                            response.ok = result
                        else
                            response.error = "SetProjectMarker3 requires 7 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "GoToMarker" then
                        -- Go to marker
                        if #args >= 3 then
                            reaper.GoToMarker(args[1], args[2], args[3])
                            response.ok = true
                        else
                            response.error = "GoToMarker requires 3 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "CountTrackEnvelopes" then
                        -- Count track envelopes
                        if #args >= 1 then
                            local count = reaper.CountTrackEnvelopes(args[1])
                            response.ok = true
                            response.ret = count
                        else
                            response.error = "CountTrackEnvelopes requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "GetMediaItem_Track" then
                        -- Get item's track
                        if #args >= 1 then
                            local track = reaper.GetMediaItem_Track(args[1])
                            response.ok = true
                            response.ret = track
                        else
                            response.error = "GetMediaItem_Track requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "TakeIsMIDI" then
                        -- Check if take is MIDI
                        if #args >= 1 then
                            local ismidi = reaper.TakeIsMIDI(args[1])
                            response.ok = true
                            response.ret = ismidi
                        else
                            response.error = "TakeIsMIDI requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "MIDI_GetNote" then
                        -- Get MIDI note
                        if #args >= 2 then
                            local retval, selected, muted, startppqpos, endppqpos, chan, pitch, vel = reaper.MIDI_GetNote(args[1], args[2])
                            response.ok = retval
                            response.selected = selected
                            response.muted = muted
                            response.startppqpos = startppqpos
                            response.endppqpos = endppqpos
                            response.chan = chan
                            response.pitch = pitch
                            response.vel = vel
                        else
                            response.error = "MIDI_GetNote requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "GenerateMIDIChordSequence" then
                        -- Generate MIDI chord sequence by item/take indices
                        if #args >= 4 then
                            local item_index = args[1]
                            local take_index = args[2]
                            local chord_progression = args[3]  -- Table of chord names
                            local duration = args[4]
                            
                            -- Get item
                            local item = reaper.GetMediaItem(0, item_index)
                            if not item then
                                response.error = "Item not found"
                                response.ok = false
                            else
                                -- Get take
                                local take = reaper.GetMediaItemTake(item, take_index)
                                if not take then
                                    response.error = "Take not found"
                                    response.ok = false
                                else
                                    -- Check if MIDI
                                    if not reaper.TakeIsMIDI(take) then
                                        response.error = "Take is not MIDI"
                                        response.ok = false
                                    else
                                        -- Chord definitions (simplified)
                                        local chord_types = {
                                            maj = {0, 4, 7},
                                            min = {0, 3, 7},
                                            ["7"] = {0, 4, 7, 10},
                                            maj7 = {0, 4, 7, 11},
                                            min7 = {0, 3, 7, 10},
                                            dim = {0, 3, 6},
                                            aug = {0, 4, 8}
                                        }
                                        
                                        -- Note name to MIDI mapping
                                        local note_map = {C = 0, D = 2, E = 4, F = 5, G = 7, A = 9, B = 11}
                                        
                                        local ppq_per_quarter = 960
                                        local current_pos = 0
                                        local chords_added = 0
                                        
                                        for _, chord_name in ipairs(chord_progression) do
                                            -- Parse chord (e.g., "Cmaj", "Am7")
                                            local root_note = nil
                                            local chord_type = nil
                                            
                                            -- Find root note
                                            for note, value in pairs(note_map) do
                                                if string.sub(chord_name, 1, #note) == note then
                                                    root_note = value + 60  -- Middle octave
                                                    local rest = string.sub(chord_name, #note + 1)
                                                    
                                                    -- Handle sharps/flats
                                                    if string.sub(rest, 1, 1) == "#" then
                                                        root_note = root_note + 1
                                                        rest = string.sub(rest, 2)
                                                    elseif string.sub(rest, 1, 1) == "b" then
                                                        root_note = root_note - 1
                                                        rest = string.sub(rest, 2)
                                                    end
                                                    
                                                    -- Find chord type
                                                    chord_type = chord_types[rest] or chord_types.maj
                                                    break
                                                end
                                            end
                                            
                                            if root_note then
                                                -- Insert chord notes
                                                for _, interval in ipairs(chord_type) do
                                                    local pitch = root_note + interval
                                                    reaper.MIDI_InsertNote(take, false, false, current_pos, 
                                                                          current_pos + (duration * ppq_per_quarter),
                                                                          0, pitch, 80, false)
                                                end
                                                chords_added = chords_added + 1
                                                current_pos = current_pos + (duration * ppq_per_quarter)
                                            end
                                        end
                                        
                                        -- Sort notes
                                        reaper.MIDI_Sort(take)
                                        
                                        response.ok = true
                                        response.chords_added = chords_added
                                        response.progression = table.concat(chord_progression, " → ")
                                    end
                                end
                            end
                        else
                            response.error = "GenerateMIDIChordSequence requires 4 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "DetectMIDIChordProgressions" then
                        -- Detect chord progressions by item/take indices
                        if #args >= 2 then
                            local item_index = args[1]
                            local take_index = args[2]
                            
                            -- Get item
                            local item = reaper.GetMediaItem(0, item_index)
                            if not item then
                                response.error = "Item not found"
                                response.ok = false
                            else
                                -- Get take
                                local take = reaper.GetMediaItemTake(item, take_index)
                                if not take then
                                    response.error = "Take not found"
                                    response.ok = false
                                else
                                    -- Check if MIDI
                                    if not reaper.TakeIsMIDI(take) then
                                        response.error = "Take is not MIDI"
                                        response.ok = false
                                    else
                                        -- Get all notes
                                        local retval, notes = reaper.MIDI_CountEvts(take)
                                        
                                        -- Group notes by time to find chords
                                        local time_groups = {}
                                        
                                        for i = 0, notes - 1 do
                                            local retval, selected, muted, startppqpos, endppqpos, chan, pitch, vel = reaper.MIDI_GetNote(take, i)
                                            if retval then
                                                -- Quantize time to group simultaneous notes
                                                local time_key = math.floor(startppqpos / 240) * 240  -- Quarter note quantization
                                                
                                                if not time_groups[time_key] then
                                                    time_groups[time_key] = {}
                                                end
                                                table.insert(time_groups[time_key], pitch)
                                            end
                                        end
                                        
                                        -- Analyze chords
                                        local chords = {}
                                        local sorted_times = {}
                                        for time, _ in pairs(time_groups) do
                                            table.insert(sorted_times, time)
                                        end
                                        table.sort(sorted_times)
                                        
                                        local count = 0
                                        for _, time in ipairs(sorted_times) do
                                            if count >= 10 then break end  -- First 10 chords
                                            
                                            local pitches = time_groups[time]
                                            if #pitches >= 3 then  -- At least 3 notes for a chord
                                                -- Sort pitches
                                                table.sort(pitches)
                                                
                                                -- Basic chord detection
                                                local root = pitches[1] % 12
                                                local note_names = {"C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"}
                                                local chord_name = note_names[root + 1]
                                                
                                                -- Check for major/minor (simplified)
                                                if #pitches >= 3 then
                                                    local third = (pitches[2] - pitches[1]) % 12
                                                    if third == 4 then
                                                        chord_name = chord_name .. " major"
                                                    elseif third == 3 then
                                                        chord_name = chord_name .. " minor"
                                                    end
                                                end
                                                
                                                table.insert(chords, chord_name)
                                                count = count + 1
                                            end
                                        end
                                        
                                        if #chords > 0 then
                                            response.ok = true
                                            response.progression = table.concat(chords, " → ")
                                        else
                                            response.ok = true
                                            response.progression = "No clear chord progression detected"
                                        end
                                    end
                                end
                            end
                        else
                            response.error = "DetectMIDIChordProgressions requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "GetMIDINoteDistribution" then
                        -- Get MIDI note distribution by item/take indices
                        if #args >= 2 then
                            local item_index = args[1]
                            local take_index = args[2]
                            
                            -- Get item
                            local item = reaper.GetMediaItem(0, item_index)
                            if not item then
                                response.error = "Item not found"
                                response.ok = false
                            else
                                -- Get take
                                local take = reaper.GetMediaItemTake(item, take_index)
                                if not take then
                                    response.error = "Take not found"
                                    response.ok = false
                                else
                                    -- Check if MIDI
                                    if not reaper.TakeIsMIDI(take) then
                                        response.error = "Take is not MIDI"
                                        response.ok = false
                                    else
                                        -- Get all notes
                                        local retval, notes = reaper.MIDI_CountEvts(take)
                                        
                                        -- Count note occurrences
                                        local pitch_counts = {}
                                        local total_velocity = 0
                                        
                                        for i = 0, notes - 1 do
                                            local retval, selected, muted, startppqpos, endppqpos, chan, pitch, vel = reaper.MIDI_GetNote(take, i)
                                            if retval then
                                                pitch_counts[pitch] = (pitch_counts[pitch] or 0) + 1
                                                total_velocity = total_velocity + vel
                                            end
                                        end
                                        
                                        -- Build distribution info
                                        local distribution = as_array({})
                                        for pitch, count in pairs(pitch_counts) do
                                            table.insert(distribution, {pitch=pitch, count=count})
                                        end
                                        
                                        -- Sort by count
                                        table.sort(distribution, function(a, b) return a.count > b.count end)
                                        
                                        response.ok = true
                                        response.notes_total = notes
                                        response.distribution = distribution
                                        response.avg_velocity = notes > 0 and (total_velocity / notes) or 0
                                    end
                                end
                            end
                        else
                            response.error = "GetMIDINoteDistribution requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "DetectMIDIKeySignature" then
                        -- Detect key signature by item/take indices
                        if #args >= 2 then
                            local item_index = args[1]
                            local take_index = args[2]
                            
                            -- Get item
                            local item = reaper.GetMediaItem(0, item_index)
                            if not item then
                                response.error = "Item not found"
                                response.ok = false
                            else
                                -- Get take
                                local take = reaper.GetMediaItemTake(item, take_index)
                                if not take then
                                    response.error = "Take not found"
                                    response.ok = false
                                else
                                    -- Check if MIDI
                                    if not reaper.TakeIsMIDI(take) then
                                        response.error = "Take is not MIDI"
                                        response.ok = false
                                    else
                                        -- Get all notes
                                        local retval, notes = reaper.MIDI_CountEvts(take)
                                        
                                        -- Count pitch classes
                                        local pitch_classes = {}
                                        for i = 0, 11 do
                                            pitch_classes[i] = 0
                                        end
                                        
                                        for i = 0, notes - 1 do
                                            local retval, selected, muted, startppqpos, endppqpos, chan, pitch, vel = reaper.MIDI_GetNote(take, i)
                                            if retval then
                                                local pitch_class = pitch % 12
                                                pitch_classes[pitch_class] = pitch_classes[pitch_class] + 1
                                            end
                                        end
                                        
                                        -- Key profiles (simplified)
                                        local major_profile = {6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88}
                                        local minor_profile = {6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17}
                                        
                                        local note_names = {"C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"}
                                        
                                        -- Calculate correlation with each key
                                        local best_major_key = nil
                                        local best_major_score = -1
                                        local best_minor_key = nil
                                        local best_minor_score = -1
                                        
                                        for root = 0, 11 do
                                            -- Calculate major correlation
                                            local major_score = 0
                                            local minor_score = 0
                                            
                                            for i = 0, 11 do
                                                local shifted_idx = (i + root) % 12
                                                major_score = major_score + pitch_classes[shifted_idx] * major_profile[i + 1]
                                                minor_score = minor_score + pitch_classes[shifted_idx] * minor_profile[i + 1]
                                            end
                                            
                                            if major_score > best_major_score then
                                                best_major_score = major_score
                                                best_major_key = root
                                            end
                                            
                                            if minor_score > best_minor_score then
                                                best_minor_score = minor_score
                                                best_minor_key = root
                                            end
                                        end
                                        
                                        -- Determine major or minor
                                        local key, confidence
                                        if best_major_score > best_minor_score then
                                            key = note_names[best_major_key + 1] .. " major"
                                            confidence = (best_major_score / (best_major_score + best_minor_score)) * 100
                                        else
                                            key = note_names[best_minor_key + 1] .. " minor"
                                            confidence = (best_minor_score / (best_major_score + best_minor_score)) * 100
                                        end
                                        
                                        response.ok = true
                                        response.key = key
                                        response.confidence = confidence
                                        response.notes_analyzed = notes
                                    end
                                end
                            end
                        else
                            response.error = "DetectMIDIKeySignature requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "Master_GetTempo" then
                        -- Get master tempo
                        local tempo = reaper.Master_GetTempo()
                        response.ok = true
                        response.ret = tempo
                    
                    elseif fname == "CountTempoTimeSigMarkers" then
                        -- Count tempo/time sig markers
                        if #args >= 1 then
                            local count = reaper.CountTempoTimeSigMarkers(args[1])
                            response.ok = true
                            response.ret = count
                        else
                            response.error = "CountTempoTimeSigMarkers requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "PCM_Source_GetSectionInfo" then
                        -- Get PCM source section info
                        if #args >= 2 then
                            local source = args[1]
                            local offset = args[2]
                            -- Note: This is a simplified version - real API has more params
                            -- For video detection, we'll check file extension
                            local filename_result = reaper.GetMediaSourceFileName(source, "")
                            local has_video = false
                            if filename_result and filename_result ~= "" then
                                local ext = filename_result:match("%.([^%.]+)$")
                                if ext then
                                    ext = ext:lower()
                                    has_video = (ext == "mp4" or ext == "mov" or ext == "avi" or 
                                               ext == "mkv" or ext == "webm" or ext == "wmv")
                                end
                            end
                            response.ok = true
                            response.has_video = has_video
                            response.ret = true
                        else
                            response.error = "PCM_Source_GetSectionInfo requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "GetMediaSourceFileName" then
                        -- Get media source filename
                        if #args >= 2 then
                            local filename = reaper.GetMediaSourceFileName(args[1], args[2])
                            response.ok = true
                            response.ret = filename
                        else
                            response.error = "GetMediaSourceFileName requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "GetProjectInfo" then
                        -- Get project info (simplified)
                        if #args >= 2 then
                            local proj = args[1]
                            local param = args[2]
                            if param == "PROJECT_FRAMERATE" then
                                -- Get project frame rate (default 30)
                                local fps = 30.0  -- Default
                                response.ok = true
                                response.ret = fps
                            else
                                response.error = "Unknown project info parameter: " .. param
                                response.ok = false
                            end
                        else
                            response.error = "GetProjectInfo requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "PCM_Source_BuildPeaks" then
                        -- Build peaks for PCM source
                        if #args >= 2 then
                            local ret = reaper.PCM_Source_BuildPeaks(args[1], args[2])
                            response.ok = true
                            response.ret = ret
                        else
                            response.error = "PCM_Source_BuildPeaks requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "UpdateItemInProject" then
                        -- Update item in project
                        if #args >= 1 then
                            reaper.UpdateItemInProject(args[1])
                            response.ok = true
                            response.ret = true
                        else
                            response.error = "UpdateItemInProject requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "GetSet_ArrangeView2" then
                        -- Get/set arrange view
                        if #args >= 4 then
                            local screen_x_start, screen_x_end = reaper.GetSet_ArrangeView2(args[1], args[2], args[3], args[4])
                            response.ok = true
                            response.start_time = screen_x_start
                            response.end_time = screen_x_end
                            response.ret = true
                        else
                            response.error = "GetSet_ArrangeView2 requires 4 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "GetMediaItemTakeInfo_Value" then
                        -- Get take info value
                        if #args >= 2 then
                            local value = reaper.GetMediaItemTakeInfo_Value(args[1], args[2])
                            response.ok = true
                            response.ret = value
                        else
                            response.error = "GetMediaItemTakeInfo_Value requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "ValidatePtr" then
                        -- Validate pointer
                        if #args >= 2 then
                            local ptr = reaper.ValidatePtr(args[1], args[2])
                            response.ok = true
                            response.ret = ptr
                        else
                            response.error = "ValidatePtr requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "GetCurrentProjectInLoadSave" then
                        -- Get current project
                        local proj = reaper.GetCurrentProjectInLoadSave()
                        response.ok = true
                        response.ret = proj
                    
                    elseif fname == "Main_openProject" then
                        -- Open project
                        if #args >= 1 then
                            reaper.Main_openProject(args[1])
                            response.ok = true
                            response.ret = true
                        else
                            response.error = "Main_openProject requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "GetProjectNotes" then
                        -- Get project notes
                        if #args >= 1 then
                            local notes = reaper.GetProjectNotes(args[1])
                            response.ok = true
                            response.ret = notes
                        else
                            response.error = "GetProjectNotes requires 1 argument"
                            response.ok = false
                        end
                    
                    elseif fname == "SetProjectNotes" then
                        -- Set project notes
                        if #args >= 2 then
                            reaper.SetProjectNotes(args[1], args[2])
                            response.ok = true
                            response.ret = true
                        else
                            response.error = "SetProjectNotes requires 2 arguments"
                            response.ok = false
                        end
                    
                    elseif fname == "MIDI_SetNote" then
                        -- Set MIDI note properties
                        if #args >= 9 then
                            local retval = reaper.MIDI_SetNote(args[1], args[2], args[3], args[4], args[5], args[6], args[7], args[8], args[9])
                            response.ok = retval
                            response.ret = retval
                        else
                            response.error = "MIDI_SetNote requires 9 arguments"
                            response.ok = false
                        end
                    
                    else
                        -- Try generic function call
                        if reaper[fname] then
                            local ok, result = pcall(reaper[fname], table.unpack(args))
                            if ok then
                                response.ok = true
                                response.ret = result
                            else
                                response.error = "Error calling " .. fname .. ": " .. tostring(result)
                            end
                        else
                            response.error = "Unknown function: " .. fname
                        end
                    end
    return response
end

local function process_request()
    local pending, responses = scan_mailbox()
    reap_abandoned_responses(responses)
    for _, req in ipairs(pending) do
        -- `i` is the slot TEXT exactly as it appeared on disk, so the request is opened
        -- under the name that was actually enumerated and the response mirrors its
        -- padding -- the caller finds the answer where it is waiting for it.
        local i = req.label
        local numbered_request_file = bridge_dir .. req.name
        local numbered_response_file = bridge_dir .. 'response_' .. i .. '.json'
        
        if file_exists(numbered_request_file) then
            -- Echoed back on every exit path so the server can prove the answer in a
            -- slot is the answer to ITS question. Declared out here because the error
            -- handler below lives outside the pcall closure and needs it too.
            local request_id = nil
            local undo_label = nil
            local waiting = false
            -- Wrap in pcall to catch any errors
            local ok, err = pcall(function()
                -- Read and process request
                local request_data = read_file(numbered_request_file)
                -- An empty request is the server mid-claim, not a bad request. It
                -- claims its slot with O_CREAT|O_EXCL, which makes request_N.json
                -- visible here at zero bytes, then clears any stale response_N, and
                -- only then writes the payload. That order is forced: unlinking the
                -- stale response after writing the payload would race the answer we
                -- are about to produce and delete it. So the empty window is real and
                -- must be waited out. Answering it would hand the caller a false
                -- "Malformed request JSON" for a request it was still writing.
                if request_data and request_data:match("^%s*$") then request_data = nil; waiting = true end
                if request_data then
                    log("Processing request " .. i .. ": " .. request_data .. "\n")
                    
                    -- Parse the request
                    local request = decode_json(request_data)
                    if request then request_id = request.id end
                    if request and (request.func or request.calls) then
                    local response
                    local wrong_project = nil
                    if type(request.project) == "string" then
                        local check = DSL_FUNCTIONS.CheckProject(request.project)
                        if not check.ok then wrong_project = check end
                    end
                    if not wrong_project and type(request.undo) == "string" and request.undo ~= "" then
                        undo_label = request.undo
                        reaper.Undo_BeginBlock()
                    end
                    
                    if wrong_project then
                        response = wrong_project
                    elseif type(request.calls) == "table" then
                        response = {ok = true, results = as_array({})}
                        for n, call in ipairs(request.calls) do
                            local result = dispatch_call(call.func, call.args or {})
                            response.results[n] = result
                            if not result.ok then
                                response.ok = false
                                response.failed_at = n - 1
                                response.error = result.error
                                break
                            end
                        end
                    else
                        response = dispatch_call(request.func, request.args or {})
                    end

                    if undo_label then
                        reaper.Undo_EndBlock(undo_label, -1)
                        undo_label = nil
                    end

                    -- Write response
                    response.id = request_id
                    local response_json = encode_json(response)
                    log("Sending response " .. i .. ": " .. response_json .. "\n")
                    write_file(numbered_response_file, response_json)
                else
                    -- The request did not decode. This path used to write nothing at
                    -- all, so the server sat out its whole timeout and then blamed the
                    -- bridge script for not running, which was never the problem.
                    -- Answer immediately and name the real cause.
                    write_file(numbered_response_file, encode_json({
                        ok = false,
                        error = "Malformed request JSON (the bridge could not decode it)",
                        bridge_version = BRIDGE_VERSION,
                        id = request_id
                    }))
                end
            end
            end)
            
            if not ok then
                -- Error occurred, write error response
                reaper.ShowConsoleMsg("ERROR processing request " .. i .. ": " .. tostring(err) .. "\n")
                if undo_label then
                    reaper.Undo_EndBlock(undo_label, -1)
                end
                local error_response = {ok = false, error = "Bridge error: " .. tostring(err),
                                       id = request_id}
                write_file(numbered_response_file, encode_json(error_response))
            end
            
            if not waiting then delete_file(numbered_request_file) end
        end
    end
end

-- Main loop
local beat_at = 0
-- Reverse reverb

;(function()
    local HP_BAND, LP_BAND, HP_TYPE, LP_TYPE = 4, 3, 4, 3
    local SWEEP_POINTS = 8
    local TOGGLE_TAKE_VOLUME_ENVELOPE = 40693
    local HOP_S, LOUD_S, LINE_S, LAST_S = 0.002, 0.05, 1.0, 0.25
    local PRINT_MARGIN_S, EDGE_FADE_S = 0.3, 0.005
    local COMB_S, COMB_BASE, COMB_SPAN = 0.0317, 0.7, 0.28

    local function amp_of(db)
        if not finite(db) then return 0 end
        return 10 ^ (db / 20)
    end

    local function track_index_of(track)
        return math.floor(reaper.GetMediaTrackInfo_Value(track, "IP_TRACKNUMBER")) - 1
    end

    local function wav_levels(path)
        local f = io.open(path, "rb")
        if not f then return nil, "Could not read " .. tostring(path) end
        local data = f:read("a")
        f:close()
        if #data < 12 or data:sub(9, 12) ~= "WAVE" then return nil, "Not a WAV file: " .. tostring(path) end
        local at, kind, channels, rate, bits, first, size = 13, nil, nil, nil, nil, nil, nil
        while at + 8 <= #data do
            local id, len = data:sub(at, at + 3), string.unpack("<I4", data, at + 4)
            if id == "fmt " then
                kind, channels, rate = string.unpack("<I2I2I4", data, at + 8)
                bits = string.unpack("<I2", data, at + 22)
                if kind == 0xFFFE then kind = string.unpack("<I2", data, at + 32) end
            elseif id == "data" then
                first, size = at + 8, math.min(len, #data - at - 7)
                break
            end
            at = at + 8 + len + len % 2
        end
        local code = kind == 3 and ({[32] = "f", [64] = "d"})[bits] or kind == 1 and ({[16] = "i2", [24] = "i3", [32] = "i4"})[bits]
        if not first or not code then return nil, "REAPER wrote a WAV this tool cannot read: " .. tostring(path) end
        local scale = kind == 3 and 1 or 2 ^ (1 - bits)
        local frames = math.floor(rate * HOP_S + 0.5)
        local values = frames * channels
        local step = values * bits // 8
        local pattern = "<" .. code:rep(values)
        local lv = {n = size // step, hop = frames / rate, peak = {}, sum = {[0] = 0}}
        for i = 1, lv.n do
            local v = {string.unpack(pattern, data, first + (i - 1) * step)}
            local top, energy = 0, 0
            for k = 1, values do
                local x = v[k] * scale
                energy = energy + x * x
                if x < 0 then x = -x end
                if x > top then top = x end
            end
            lv.peak[i] = top
            lv.sum[i] = lv.sum[i - 1] + energy / values
        end
        return lv
    end

    local function hops(lv, seconds) return math.floor(seconds / lv.hop + 0.5) end

    local function level(lv, from, count)
        local a, b = math.max(0, from), math.min(lv.n, from + count)
        if b <= a then return -math.huge end
        local mean = (lv.sum[b] - lv.sum[a]) / (b - a)
        return mean > 1e-15 and 10 * math.log(mean, 10) or -math.huge
    end

    local function loudest(lv, from, to, count)
        local best, where = -math.huge, from
        for i = from, math.max(from, to) do
            local db = level(lv, i, count)
            if db > best then best, where = db, i end
        end
        return best, where
    end

    local function find_word(lv, start, asked, s)
        local line = hops(lv, LINE_S)
        local lo = math.max(0, hops(lv, asked - s.snap_s - start))
        local hi = math.min(lv.n - 1, hops(lv, asked + s.snap_s - start))
        local voice = loudest(lv, lo, math.min(hi, lv.n - line), line)
        if voice == -math.huge then return nil end
        local limit = amp_of(s.threshold_db or voice - s.quiet_db)
        local gap, short = hops(lv, s.min_silence_s), hops(lv, LOUD_S)
        local best, best_gap, last_end = nil, -1, 0
        local i = 0
        while i < lv.n do
            if lv.peak[i + 1] > limit then
                local from, last = i, i
                while i < lv.n and i - last <= gap do
                    if lv.peak[i + 1] > limit then last = i end
                    i = i + 1
                end
                if loudest(lv, from, last + 1 - short, short) >= voice + s.opening_db then
                    if from >= lo and from <= hi and from - last_end > best_gap then best, best_gap = from, from - last_end end
                    last_end = last + 1
                end
                i = last + 1
            else
                i = i + 1
            end
        end
        if not best then return nil end
        local phrase = hops(lv, s.phrase_s)
        local _, body = loudest(lv, best, best + hops(lv, s.search_s), phrase)
        return {word = start + best * lv.hop, body = body * lv.hop, voice_db = level(lv, best, line)}
    end

    local function add_item(track, file, position, length, offset, fade_in, fade_out)
        local item = reaper.AddMediaItemToTrack(track)
        local take = reaper.AddTakeToMediaItem(item)
        reaper.SetMediaItemTake_Source(take, reaper.PCM_Source_CreateFromFile(file))
        for key, value in pairs({D_POSITION = position, D_LENGTH = length, D_FADEINLEN = 0, D_FADEOUTLEN = 0,
                                 D_FADEINLEN_AUTO = 0, D_FADEOUTLEN_AUTO = 0, B_LOOPSRC = 0}) do
            reaper.SetMediaItemInfo_Value(item, key, value)
        end
        reaper.SetMediaItemTakeInfo_Value(take, "D_STARTOFFS", offset)
        return item, function()
            reaper.SetMediaItemInfo_Value(item, "D_FADEINLEN", fade_in or 0)
            reaper.SetMediaItemInfo_Value(item, "D_FADEOUTLEN", fade_out or 0)
            reaper.UpdateItemInProject(item)
        end
    end

    local function reverse(track, items)
        local wanted, indices = {}, {}
        for _, item in ipairs(items) do wanted[item] = true end
        for i = 0, reaper.CountTrackMediaItems(track) - 1 do
            if wanted[reaper.GetTrackMediaItem(track, i)] then indices[#indices + 1] = i end
        end
        local r = DSL_FUNCTIONS.ReverseItems(track_index_of(track), indices, true)
        if not r.ok then error({say = "Reversing the audio failed: " .. tostring(r.error)}) end
    end

    local function with_only_selected(items, fn)
        local before = {}
        for i = 0, reaper.CountSelectedMediaItems(0) - 1 do before[#before + 1] = reaper.GetSelectedMediaItem(0, i) end
        reaper.SelectAllMediaItems(0, false)
        for _, item in ipairs(items) do reaper.SetMediaItemSelected(item, true) end
        fn()
        reaper.SelectAllMediaItems(0, false)
        for _, item in ipairs(before) do
            if reaper.ValidatePtr2(0, item, "MediaItem*") then reaper.SetMediaItemSelected(item, true) end
        end
    end

    local function raw_value(track, fx, param, set)
        local was = reaper.TrackFX_GetParamNormalized(track, fx, param)
        set()
        local value = reaper.TrackFX_GetParam(track, fx, param)
        reaper.TrackFX_SetParamNormalized(track, fx, param, was)
        return value
    end

    local function point(env, time, value)
        reaper.InsertEnvelopePoint(env, time, value, 0, 0, false, true)
    end

    local function shape_item(item, length, points)
        local take = reaper.GetActiveTake(item)
        local env = reaper.GetTakeEnvelopeByName(take, "Volume")
        if not env then
            with_only_selected({item}, function() reaper.Main_OnCommand(TOGGLE_TAKE_VOLUME_ENVELOPE, 0) end)
            env = reaper.GetTakeEnvelopeByName(take, "Volume")
        end
        if not env then error({say = "REAPER did not create the swell's volume envelope"}) end
        reaper.DeleteEnvelopePointRange(env, -1, length + 1)
        local mode = reaper.GetEnvelopeScalingMode(env)
        for _, p in ipairs(points) do point(env, p[1], reaper.ScaleToEnvelopeMode(mode, amp_of(p[2]))) end
        reaper.Envelope_SortPoints(env)
    end

    local function check_settings(s)
        if type(s) ~= "table" then return "settings must be an object" end
        if type(s.words) ~= "table" or #s.words == 0 then return "words must list at least one time in seconds" end
        for k, t in ipairs(s.words) do
            if not finite(t) or t < 0 then return "words[" .. k .. "] must be a time in seconds, 0 or later" end
        end
        for _, key in ipairs({"phrase_s", "phrase_fade_s", "snap_s", "min_silence_s", "center_fall_s", "lowpass_curve",
                              "search_s", "rise_db", "quiet_db"}) do
            if not finite(s[key]) or s[key] <= 0 then return key .. " must be a positive number" end
        end
        for _, key in ipairs({"lead_in_s", "length_s"}) do
            if s[key] ~= nil and (not finite(s[key]) or s[key] <= 0) then return key .. " must be a positive number" end
        end
        for _, key in ipairs({"dampening", "highpass_hz", "lowpass_from_hz", "lowpass_to_hz", "center_db", "level_db",
                              "opening_db"}) do
            if not finite(s[key]) then return key .. " must be a number" end
        end
        for _, key in ipairs({"threshold_db", "room_size", "fade_in_s"}) do
            if s[key] ~= nil and not finite(s[key]) then return key .. " must be a number" end
        end
        if s.lead_in_s and s.length_s and s.lead_in_s >= s.length_s then return "lead_in_s must be shorter than length_s" end
        local listed = s.handoff or s.handoff_shape
        if type(listed) ~= "table" or #listed == 0 then return "handoff must list [seconds, dB] points" end
        for k, p in ipairs(listed) do
            if type(p) ~= "table" or not finite(p[1]) or not (finite(p[2]) or p[2] == nil) then
                return "handoff[" .. k .. "] must be [seconds after the word, dB]"
            end
            if s.handoff and s.lead_in_s and (p[1] < -s.lead_in_s or s.length_s and p[1] > s.length_s - s.lead_in_s) then
                return "handoff[" .. k .. "] falls outside the swell"
            end
        end
    end

    local function bar_at(t)
        local _, bar = reaper.TimeMap2_timeToBeats(0, t)
        return reaper.TimeMap2_beatsToTime(0, 0, bar + 1) - reaper.TimeMap2_beatsToTime(0, 0, bar)
    end

    local function handoff_points(s, lead)
        local points = {}
        for k, p in ipairs(s.handoff or s.handoff_shape) do
            points[k] = {s.handoff and p[1] or p[1] * lead, p[2]}
        end
        table.sort(points, function(a, b) return a[1] < b[1] end)
        return points
    end

    local function split_handoff(points)
        local before, after = {}, {}
        local join
        for k, p in ipairs(points) do
            local q = points[k + 1]
            if p[1] <= 0 and (not q or q[1] > 0) then
                local from = finite(p[2]) and p[2] or -150
                local to = q and (finite(q[2]) and q[2] or -150) or from
                join = q and p[1] < 0 and from + (to - from) * (0 - p[1]) / (q[1] - p[1]) or p[2]
            end
            if p[1] < 0 then before[#before + 1] = p elseif p[1] > 0 then after[#after + 1] = p end
        end
        if #before == 0 and points[1][1] > 0 then join = points[1][2] end
        table.insert(after, 1, {0, join})
        return before, after, join
    end

    local function build(s, vocal, folder, made)
        local asked = {}
        for k, t in ipairs(s.words) do asked[k] = t end
        table.sort(asked)
        local lead = s.lead_in_s or bar_at(asked[1])
        local points = handoff_points(s, lead)
        local tail = s.length_s and s.length_s - lead or points[#points][1]
        if tail <= 0 then error({say = "length_s must be longer than the lead-in (" .. round_to(lead, 3) .. " s)"}) end
        for k, p in ipairs(points) do
            if p[1] < -lead or p[1] > tail + 1e-9 then error({say = "handoff[" .. k .. "] falls outside the swell"}) end
        end
        local before, after, join = split_handoff(points)
        local stamp = os.date("%Y%m%d-%H%M%S")

        local function print_track(track, name, from, to, what)
            local r = DSL_FUNCTIONS.RenderStems({tracks = {track_index_of(track)}, folder = folder, pattern = name,
                start_time = from, end_time = to, skip_postprocessing = true})
            for _, stem in ipairs(r.stems or {}) do made.files[#made.files + 1] = stem.file end
            if not r.ok or not r.stems or not r.stems[1] then
                error({say = "Rendering " .. what .. " failed: " .. tostring(r.error)})
            end
            return r.stems[1].file, r.stems[1].silent
        end
        local function levels_of(file)
            local lv, err = wav_levels(file)
            if not lv then error({say = err}) end
            return lv
        end

        local lines = {}
        for k, t in ipairs(asked) do
            local from = math.max(0, t - s.snap_s - PRINT_MARGIN_S)
            local to = t + s.snap_s + s.search_s + s.phrase_s + LINE_S
            local file, silent = print_track(vocal, s.voice_name .. " " .. stamp .. " " .. k, from, to, "the track")
            if silent then
                error({say = "The track plays nothing around " .. round_to(t, 3)
                    .. " s. Check that it is not muted, that no other track is soloed, and the time"})
            end
            local line = find_word(levels_of(file), from, t, s)
            if not line then
                error({say = "No word starts within " .. s.snap_s .. " s of " .. tostring(t) .. " s (word " .. k
                    .. "); give the time the line starts singing"})
            end
            line.asked, line.from, line.voice_file, line.rise = t, from, file, math.min(lead, line.word)
            lines[k] = line
            local last = lines[k - 1]
            if last and line.word - last.word < lead + tail then
                error({say = "Words at " .. round_to(last.word, 3) .. " s and " .. round_to(line.word, 3) .. " s are closer than the swell is long ("
                    .. round_to(lead + tail, 3) .. " s); their swells would overlap. A shorter lead_in_s makes room"})
            end
        end

        local function new_track(after_track, name, main_send)
            local at = track_index_of(after_track) + 1
            reaper.InsertTrackAtIndex(at, true)
            local track = reaper.GetTrack(0, at)
            made.tracks[#made.tracks + 1] = track
            reaper.GetSetMediaTrackInfo_String(track, "P_NAME", name, true)
            reaper.SetMediaTrackInfo_Value(track, "B_MAINSEND", main_send and 1 or 0)
            local depth = reaper.GetMediaTrackInfo_Value(after_track, "I_FOLDERDEPTH")
            if depth < 0 then
                made.depths[#made.depths + 1] = {after_track, depth}
                reaper.SetMediaTrackInfo_Value(after_track, "I_FOLDERDEPTH", 0)
                reaper.SetMediaTrackInfo_Value(track, "I_FOLDERDEPTH", depth)
            end
            return track
        end

        local source = new_track(vocal, s.source_name, false)
        local phrases, finish = {}, {}
        for k, line in ipairs(lines) do
            phrases[k], finish[k] = add_item(source, line.voice_file, line.word, s.phrase_s, line.body, s.phrase_fade_s, EDGE_FADE_S)
        end
        reverse(source, phrases)
        for _, fn in ipairs(finish) do fn() end

        local feedback = 10 ^ (-(s.rise_db / lead) * COMB_S / 20)
        local room = s.room_size or math.max(0, math.min(100, 100 * (feedback - COMB_BASE) / COMB_SPAN))
        local verb = reaper.TrackFX_AddByName(source, "ReaVerbate", false, -1)
        if verb < 0 then error({say = "REAPER could not add ReaVerbate"}) end
        reaper.TrackFX_SetPresetByIndex(source, verb, -2)
        for _, set in ipairs({{0, "0 dB"}, {1, "-inf dB"}, {2, room}, {3, s.dampening}, {7, s.highpass_hz}}) do
            local r = DSL_FUNCTIONS.SetFXParam(track_index_of(source), verb, -1, -1, set[1], set[2])
            if not r.ok then error({say = "Setting ReaVerbate failed: " .. tostring(r.error)}) end
        end
        for k, line in ipairs(lines) do
            local silent
            line.file, silent = print_track(source, s.source_name .. " " .. stamp .. " " .. k, line.word,
                line.word + s.phrase_s + math.max(lead, tail) + PRINT_MARGIN_S, "the reverb")
            if silent then error({say = "The reverb render is silent: " .. tostring(line.file)}) end
        end

        local swell = new_track(source, s.track_name, true)
        local fade = s.fade_in_s or lead / 4
        local rises = {}
        finish = {}
        for k, line in ipairs(lines) do
            line.rise_item, finish[#finish + 1] = add_item(swell, line.file, line.word - line.rise, line.rise, s.phrase_s,
                math.min(fade, line.rise), 0)
            rises[k] = line.rise_item
        end
        reverse(swell, rises)
        for _, line in ipairs(lines) do
            line.tail_item, finish[#finish + 1] = add_item(swell, line.file, line.word, tail, s.phrase_s, 0, math.min(EDGE_FADE_S, tail))
        end
        for _, fn in ipairs(finish) do fn() end
        for _, line in ipairs(lines) do
            if #before > 0 then
                local list = {}
                for i, p in ipairs(before) do list[i] = {line.rise + p[1], p[2]} end
                list[#list + 1] = {line.rise, join}
                shape_item(line.rise_item, line.rise, list)
            end
            shape_item(line.tail_item, tail, after)
        end

        local swell_index = track_index_of(swell)
        local eq = reaper.TrackFX_AddByName(swell, "ReaEQ", false, -1)
        reaper.TrackFX_SetPresetByIndex(swell, eq, -2)
        local hp = DSL_FUNCTIONS.SetEQBandType(swell_index, eq, HP_BAND, HP_TYPE, true)
        local lp = DSL_FUNCTIONS.SetEQBandType(swell_index, eq, LP_BAND, LP_TYPE, true)
        if not (hp.ok and lp.ok) then error({say = "Setting up ReaEQ failed: " .. tostring(hp.error or lp.error)}) end
        reaper.TrackFX_SetEQParam(swell, eq, hp.bandtype, hp.bandidx, 0, s.highpass_hz, false)
        local lp_param = LP_BAND * 3
        local function lp_value(hz)
            return raw_value(swell, eq, lp_param, function()
                reaper.TrackFX_SetEQParam(swell, eq, lp.bandtype, lp.bandidx, 0, hz, false)
            end)
        end
        reaper.TrackFX_SetEQParam(swell, eq, lp.bandtype, lp.bandidx, 0, s.lowpass_from_hz, false)
        local lp_env = reaper.GetFXEnvelope(swell, eq, lp_param, true)
        reaper.DeleteEnvelopePointRange(lp_env, -1, math.huge)
        local from_log, to_log = math.log(s.lowpass_from_hz), math.log(s.lowpass_to_hz)
        for _, line in ipairs(lines) do
            for k = 0, SWEEP_POINTS do
                local u = k / SWEEP_POINTS
                local hz = math.exp(from_log + (to_log - from_log) * u ^ s.lowpass_curve)
                point(lp_env, line.word - line.rise * (1 - u), lp_value(hz))
            end
            point(lp_env, line.word + tail, lp_value(s.lowpass_to_hz))
        end
        reaper.Envelope_SortPoints(lp_env)

        local enc = reaper.TrackFX_AddByName(swell, "JS: Mid/Side Encoder", false, -1)
        local dec = reaper.TrackFX_AddByName(swell, "JS: Mid/Side Decoder", false, -1)
        if enc < 0 or dec < 0 then error({say = "REAPER could not add its Mid/Side Encoder and Decoder"}) end
        local center = reaper.GetFXEnvelope(swell, dec, 0, true)
        reaper.DeleteEnvelopePointRange(center, -1, math.huge)
        local function center_value(db)
            return raw_value(swell, dec, 0, function() reaper.TrackFX_SetParam(swell, dec, 0, db) end)
        end
        local open, dropped = center_value(0), center_value(s.center_db)
        for _, line in ipairs(lines) do
            point(center, line.word - line.rise, open)
            point(center, line.word, open)
            point(center, line.word + math.min(s.center_fall_s, tail), dropped)
            point(center, line.word + tail, dropped)
        end
        reaper.Envelope_SortPoints(center)

        local words, checks, files, wrong = as_array({}), as_array({}), as_array({}), {}
        for k, line in ipairs(lines) do
            local start = line.word - line.rise
            local file = print_track(swell, s.track_name .. " check " .. stamp .. " " .. k, start, line.word + tail + LAST_S, "the swell")
            local lv = levels_of(file)
            table.remove(made.files)
            os.remove(file)
            local at, last, short = hops(lv, line.rise), hops(lv, math.min(LAST_S, line.rise / 2)), hops(lv, LOUD_S)
            local ending = level(lv, at - last, last)
            if ending == -math.huge then error({say = "The swell into the word at " .. round_to(line.word, 3) .. " s came out silent"}) end
            local gain = line.voice_db + s.level_db - ending
            for _, item in ipairs({line.rise_item, line.tail_item}) do
                reaper.SetMediaItemInfo_Value(item, "D_VOL", amp_of(gain))
                reaper.UpdateItemInProject(item)
            end
            local _, top = loudest(lv, 0, lv.n - short, short)
            local early = level(lv, 0, hops(lv, line.rise / 2))
            local under = level(lv, at + hops(lv, tail / 5), hops(lv, tail / 2))
            local gone = level(lv, at + hops(lv, tail) + 2, hops(lv, LAST_S)) + gain
            local peak_s = (top + short / 2 - at) * lv.hop
            words[k] = {asked = line.asked, word_start = round_to(line.word, 3), made_from = round_to(line.from + line.body, 3)}
            checks[k] = {
                word = round_to(line.word, 3), gain_db = round_to(gain, 1), swell_under_voice_db = round_to(ending + gain - line.voice_db, 1),
                rise_db = finite(early) and round_to(ending - early, 1) or nil, loudest_s = round_to(peak_s, 3),
                drop_after_word_db = finite(under) and round_to(under - ending, 1) or nil, silent_after = gone < s.audible_db,
            }
            files[k] = line.file
            if finite(early) and ending - early < 3 then wrong[#wrong + 1] = "the swell at " .. words[k].word_start .. " s hardly rises" end
            if math.abs(peak_s) > s.phrase_s then
                wrong[#wrong + 1] = "the swell at " .. words[k].word_start .. " s is loudest " .. round_to(peak_s, 2) .. " s from the word"
            end
        end
        reaper.UpdateArrange()
        local result = {ok = true, words = words, source_track_index = track_index_of(source), track_index = track_index_of(swell),
            file = files[1], files = files, lead_in_s = round_to(lead, 3), length_s = round_to(lead + tail, 3),
            room_size = round_to(room, 1), checks = checks}
        if #wrong > 0 then result.note = "Listen to this one: " .. table.concat(wrong, "; ") .. "." end
        return result
    end

    function DSL_FUNCTIONS.AddReverseReverb(s)
        local problem = check_settings(s)
        if problem then return {ok = false, error = problem} end
        local vocal = whole(s.track_index) and s.track_index >= 0 and reaper.GetTrack(0, s.track_index) or nil
        if not vocal then return {ok = false, error = "Track not found at index " .. tostring(s.track_index)} end
        local folder = s.folder
        if type(folder) ~= "string" or folder == "" then folder = reaper.GetProjectPath("") end
        local made = {tracks = {}, files = {}, depths = {}}
        local ok, result = pcall(build, s, vocal, folder, made)
        if ok then return result end
        for i = #made.tracks, 1, -1 do
            if reaper.ValidatePtr2(0, made.tracks[i], "MediaTrack*") then reaper.DeleteTrack(made.tracks[i]) end
        end
        for i = #made.depths, 1, -1 do
            local d = made.depths[i]
            if reaper.ValidatePtr2(0, d[1], "MediaTrack*") then reaper.SetMediaTrackInfo_Value(d[1], "I_FOLDERDEPTH", d[2]) end
        end
        for _, file in ipairs(made.files) do
            os.remove(file)
            os.remove(file .. ".reapeaks")
        end
        reaper.UpdateArrange()
        return {ok = false, error = type(result) == "table" and result.say or "Building the swell failed: " .. tostring(result)}
    end
end)()

-- Open projects and instrument outputs

;(function()
    local NEW_EMPTY_TAB = 41929
    local NO_MIDI = 31
    local MIX_KEYS = {"rms_dbfs", "bands", "centroid_hz", "tilt_db_per_octave", "low_correlation", "correlation",
                      "side_to_mid_db", "balance_db", "note"}

    local function refuse(text)
        return {ok = false, error = text}
    end

    local function open_tabs()
        local list = {}
        while true do
            local proj, path = reaper.EnumProjects(#list, "")
            if not proj then return list end
            list[#list + 1] = {proj = proj, path = path or "", index = #list, id = tostring(proj)}
        end
    end

    local function front_id()
        return tostring((reaper.EnumProjects(-1, "")))
    end

    local function tab_name(path)
        local name = path:match("([^/\\]+)$") or ""
        return (name:gsub("%.[Rr][Pp][Pp]$", ""))
    end

    local function describe(tab)
        local bpm = reaper.GetProjectTimeSignature2(tab.proj)
        return {
            index = tab.index, id = tab.id, name = tab_name(tab.path), path = tab.path, front = tab.id == front_id(),
            unsaved_changes = reaper.IsProjectDirty(tab.proj) ~= 0,
            length = round_to(reaper.GetProjectLength(tab.proj), 3), tempo = round_to(bpm, 3),
            track_count = reaper.CountTracks(tab.proj), changes = reaper.GetProjectStateChangeCount(tab.proj),
        }
    end

    local function tab_by_id(id)
        for _, tab in ipairs(open_tabs()) do
            if tab.id == id then return tab end
        end
    end

    function DSL_FUNCTIONS.ListProjects()
        local projects = as_array({})
        for i, tab in ipairs(open_tabs()) do projects[i] = describe(tab) end
        return {ok = true, projects = projects}
    end

    function DSL_FUNCTIONS.SwitchProject(id)
        local tab = tab_by_id(id)
        if not tab then return refuse("That project is no longer open") end
        reaper.SelectProjectInstance(tab.proj)
        if front_id() ~= tab.id then return refuse("REAPER did not bring " .. tab_name(tab.path) .. " to the front") end
        return {ok = true, project = describe(tab)}
    end

    function DSL_FUNCTIONS.CheckProject(id)
        if front_id() == id then return {ok = true} end
        local _, path = reaper.EnumProjects(-1, "")
        local wanted = tab_by_id(id)
        return {ok = false, wrong_project = true, front_project = tab_name(path or ""),
                wanted_project = wanted and tab_name(wanted.path) or nil, still_open = wanted ~= nil}
    end

    function DSL_FUNCTIONS.OpenProjectTab(path)
        if type(path) ~= "string" or not reaper.file_exists(path) then
            return refuse("No project file at " .. tostring(path))
        end
        local function key(p) return (p:gsub("\\", "/"):lower()) end
        for _, tab in ipairs(open_tabs()) do
            if key(tab.path) == key(path) then return {ok = true, already_open = true, project = describe(tab)} end
        end
        reaper.Main_OnCommand(NEW_EMPTY_TAB, 0)
        reaper.Main_openProject("noprompt:" .. path)
        local tab = tab_by_id(front_id())
        if not tab or key(tab.path) ~= key(path) then return refuse("REAPER did not open " .. path) end
        return {ok = true, already_open = false, project = describe(tab)}
    end

    function DSL_FUNCTIONS.MeasureMix(start_t, end_t, audible_db)
        local m, err = measure_target(-1, -1, start_t, end_t, true, audible_db)
        if not m then return err end
        local out = audible.loudness_out(m)
        if m.analyzer and not out.silent then
            local spectrum = audible.spectrum_out(m)
            for _, key in ipairs(MIX_KEYS) do out[key] = spectrum[key] end
        end
        return out
    end

    local function track_index_of(track)
        return math.floor(reaper.GetMediaTrackInfo_Value(track, "IP_TRACKNUMBER")) - 1
    end

    local function add_track(at, name, depth)
        reaper.InsertTrackAtIndex(at, true)
        local track = reaper.GetTrack(0, at)
        reaper.GetSetMediaTrackInfo_String(track, "P_NAME", name, true)
        reaper.SetMediaTrackInfo_Value(track, "I_FOLDERDEPTH", depth)
        return track
    end

    local function chosen_outputs(asked, count, prefix)
        local list, taken = {}, {}
        for _, o in ipairs(asked or {}) do
            local first = math.tointeger(o.channel)
            if not first or first < 1 or first % 2 == 0 then
                return nil, "Each output's channel is the first of its pair: 1, 3, 5 and so on"
            end
            if first + 1 > count then return nil, "The instrument has " .. count .. " outputs, so there is no output " .. first end
            if taken[first] then return nil, "Output " .. first .. " is listed twice" end
            taken[first] = true
            list[#list + 1] = {first = first, name = o.name, named = true}
        end
        if #list == 0 then
            for first = 1, count - 1, 2 do
                list[#list + 1] = {first = first, name = prefix .. " " .. first .. "/" .. (first + 1)}
            end
        end
        return list
    end

    function DSL_FUNCTIONS.SplitInstrument(s)
        local track = reaper.GetTrack(0, s.track_index)
        if not track then return refuse("Track not found") end
        local fx = s.fx_index or reaper.TrackFX_GetInstrument(track)
        if fx < 0 then return refuse("The track has no instrument plugin") end
        local found, _, outs = reaper.TrackFX_GetIOSize(track, fx)
        if not found or found < 0 then return refuse("No plugin " .. tostring(fx) .. " on that track") end
        local count = math.floor(outs / 2) * 2
        if count < 4 then return refuse("That plugin has only one stereo output, so there is nothing to split") end
        local depth = math.floor(reaper.GetMediaTrackInfo_Value(track, "I_FOLDERDEPTH"))
        if depth > 0 then return refuse("The instrument's track is a folder. Move the instrument to a track of its own first") end
        local _, track_name = reaper.GetSetMediaTrackInfo_String(track, "P_NAME", "", false)
        if track_name == "" then track_name = "Output" end
        local outputs, err = chosen_outputs(s.outputs, count, track_name)
        if not outputs then return refuse(err) end

        local needed = 2
        for _, o in ipairs(outputs) do needed = math.max(needed, o.first + 1) end
        local before = math.floor(reaper.GetMediaTrackInfo_Value(track, "I_NCHAN"))
        if before < needed then
            reaper.SetMediaTrackInfo_Value(track, "I_NCHAN", needed)
            if math.floor(reaper.GetMediaTrackInfo_Value(track, "I_NCHAN")) < needed then
                reaper.SetMediaTrackInfo_Value(track, "I_NCHAN", before)
                return refuse("REAPER did not give the track " .. needed .. " channels")
            end
        end

        local at = s.track_index + 1
        reaper.SetMediaTrackInfo_Value(track, "I_FOLDERDEPTH", 0)
        local bus = add_track(at, s.bus_name or (track_name .. " Bus"), 1)
        for k, o in ipairs(outputs) do
            o.track = add_track(at + k, o.name, k == #outputs and depth - 1 or 0)
            local send = reaper.CreateTrackSend(track, o.track)
            for key, value in pairs({I_SRCCHAN = o.first - 1, I_DSTCHAN = 0, I_SENDMODE = 0, D_VOL = 1, D_PAN = 0,
                                     B_MUTE = 0, I_MIDIFLAGS = NO_MIDI}) do
                reaper.SetTrackSendInfo_Value(track, 0, send, key, value)
            end
        end
        reaper.SetMediaTrackInfo_Value(track, "B_MAINSEND", 0)

        local notes, removed = {}, as_array({})
        if s.measure then
            local indices = {}
            for k, o in ipairs(outputs) do indices[k] = track_index_of(o.track) end
            local levels = DSL_FUNCTIONS.MeasureTracks({tracks = indices, start_time = s.start_time, end_time = s.end_time,
                                                        spectrum = true, audible_db = s.audible_db})
            if not levels.ok then
                notes[#notes + 1] = "The outputs could not be measured: " .. tostring(levels.error)
            else
                local sounding = 0
                for k, o in ipairs(outputs) do
                    local m = levels.tracks[k]
                    o.heard = m.sample_peak_dbfs ~= nil and m.sample_peak_dbfs > audible.silent_dbfs
                    o.integrated_lufs, o.sample_peak_dbfs, o.centroid_hz = m.integrated_lufs, m.sample_peak_dbfs, m.centroid_hz
                    if o.heard then sounding = sounding + 1 end
                end
                if sounding == 0 then
                    notes[#notes + 1] = "No output made a sound over this range, so every track was kept."
                else
                    if sounding == 1 and outputs[1].heard and outputs[1].first == 1 then
                        notes[#notes + 1] = "The plugin plays everything through outputs 1/2. Give each piece its own output in the plugin's mixer, undo this, then split again."
                    end
                    if s.drop_silent then
                        local kept = {}
                        for _, o in ipairs(outputs) do
                            if o.heard or o.named then
                                kept[#kept + 1] = o
                            else
                                removed[#removed + 1] = o.first .. "/" .. (o.first + 1)
                                reaper.DeleteTrack(o.track)
                            end
                        end
                        outputs = kept
                        for k, o in ipairs(outputs) do
                            reaper.SetMediaTrackInfo_Value(o.track, "I_FOLDERDEPTH", k == #outputs and depth - 1 or 0)
                        end
                    end
                end
            end
        end

        reaper.TrackList_AdjustWindows(false)
        reaper.UpdateArrange()
        local listed = as_array({})
        for k, o in ipairs(outputs) do
            local silent = nil
            if o.heard == false then silent = true end
            listed[k] = {track_index = track_index_of(o.track), name = o.name, channels = o.first .. "/" .. (o.first + 1),
                         integrated_lufs = o.integrated_lufs, sample_peak_dbfs = o.sample_peak_dbfs,
                         centroid_hz = o.centroid_hz, silent = silent}
        end
        return {ok = true, instrument_track_index = track_index_of(track), bus_track_index = track_index_of(bus),
                outputs = listed, silent_outputs_removed = removed, note = #notes > 0 and table.concat(notes, " ") or nil}
    end
end)()

local ALIVE = {file = bridge_dir .. "bridge_alive", every_s = 5, at = -math.huge}

local function heartbeat()
    local now = reaper.time_precise()
    if now - ALIVE.at >= ALIVE.every_s then
        write_file(ALIVE.file, BRIDGE_VERSION)
        ALIVE.at = now
    end
    if now - beat_at >= 0.5 then
        reaper.SetExtState(INSTANCE_SECTION, "heartbeat", tostring(now), false)
        beat_at = now
    end
end
ensure_dir()
heartbeat()
reaper.atexit(function()
    reaper.DeleteExtState(INSTANCE_SECTION, "heartbeat", false)
    os.remove(ALIVE.file)
end)

log("REAPER MCP Bridge " .. BRIDGE_VERSION .. " (File-based, Full API) started\n")
log("Bridge directory: " .. bridge_dir .. "\n")

function main()
    process_request()
    if pending_reload then
        local chunk = pending_reload
        pending_reload = nil
        local previous_main = main
        reaper.DeleteExtState(INSTANCE_SECTION, "heartbeat", false)
        local ok, err = pcall(chunk)
        if ok then
            return
        end
        reaper.ShowConsoleMsg("REAPER MCP Bridge reload failed, " .. BRIDGE_VERSION .. " keeps running: " .. tostring(err) .. "\n")
        main = previous_main
        beat_at = 0
    end
    heartbeat()
    reaper.defer(main)
end

main()
local LrFileUtils = import 'LrFileUtils'
local LrPathUtils = import 'LrPathUtils'
local LrPrefs = import 'LrPrefs'
local LrTasks = import 'LrTasks'
local LrUUID = import 'LrUUID'

local BridgeUtils = {}

function BridgeUtils.shellQuote(arg)
    local s = tostring(arg or "")
    return "'" .. s:gsub("'", "'\\''") .. "'"
end

-- Minimal recursive-descent JSON decoder compatible with Lua 5.1 through Lua 5.5 (zero loadstring/eval).
local function skipWs(str, idx)
    local len = #str
    while idx <= len do
        local c = str:sub(idx, idx)
        if c == " " or c == "\t" or c == "\r" or c == "\n" then
            idx = idx + 1
        else
            break
        end
    end
    return idx
end

local parseValue

local function parseString(str, idx)
    idx = idx + 1 -- skip opening quote
    local out = {}
    local len = #str
    while idx <= len do
        local c = str:sub(idx, idx)
        if c == '"' then
            return table.concat(out), idx + 1
        elseif c == "\\" then
            local nxt = str:sub(idx + 1, idx + 1)
            if nxt == '"' or nxt == "\\" or nxt == "/" then
                out[#out + 1] = nxt
                idx = idx + 2
            elseif nxt == "b" then
                out[#out + 1] = "\b"
                idx = idx + 2
            elseif nxt == "f" then
                out[#out + 1] = "\f"
                idx = idx + 2
            elseif nxt == "n" then
                out[#out + 1] = "\n"
                idx = idx + 2
            elseif nxt == "r" then
                out[#out + 1] = "\r"
                idx = idx + 2
            elseif nxt == "t" then
                out[#out + 1] = "\t"
                idx = idx + 2
            elseif nxt == "u" then
                local hex = str:sub(idx + 2, idx + 5)
                local code = tonumber(hex, 16) or 63
                if code < 128 then
                    out[#out + 1] = string.char(code)
                elseif code < 2048 then
                    local b1 = 192 + math.floor(code / 64)
                    local b2 = 128 + (code % 64)
                    out[#out + 1] = string.char(b1, b2)
                else
                    local b1 = 224 + math.floor(code / 4096)
                    local b2 = 128 + (math.floor(code / 64) % 64)
                    local b3 = 128 + (code % 64)
                    out[#out + 1] = string.char(b1, b2, b3)
                end
                idx = idx + 6
            else
                out[#out + 1] = nxt
                idx = idx + 2
            end
        else
            out[#out + 1] = c
            idx = idx + 1
        end
    end
    error("Unterminated JSON string")
end

local function parseNumber(str, idx)
    local startIdx = idx
    local len = #str
    while idx <= len do
        local c = str:sub(idx, idx)
        if c:match("[%d%+%-%.eE]") then
            idx = idx + 1
        else
            break
        end
    end
    local num = tonumber(str:sub(startIdx, idx - 1))
    if num == nil then
        error("Invalid JSON number at position " .. tostring(startIdx))
    end
    return num, idx
end

local function parseArray(str, idx)
    idx = skipWs(str, idx + 1)
    local arr = {}
    if str:sub(idx, idx) == "]" then
        return arr, idx + 1
    end
    local i = 1
    while true do
        local val
        val, idx = parseValue(str, idx)
        arr[i] = val
        i = i + 1
        idx = skipWs(str, idx)
        local c = str:sub(idx, idx)
        if c == "]" then
            return arr, idx + 1
        elseif c == "," then
            idx = skipWs(str, idx + 1)
        else
            error("Expected ',' or ']' in JSON array at position " .. tostring(idx))
        end
    end
end

local function parseObject(str, idx)
    idx = skipWs(str, idx + 1)
    local obj = {}
    if str:sub(idx, idx) == "}" then
        return obj, idx + 1
    end
    while true do
        if str:sub(idx, idx) ~= '"' then
            error("Expected string key in JSON object at position " .. tostring(idx))
        end
        local key
        key, idx = parseString(str, idx)
        idx = skipWs(str, idx)
        if str:sub(idx, idx) ~= ":" then
            error("Expected ':' in JSON object at position " .. tostring(idx))
        end
        idx = skipWs(str, idx + 1)
        local val
        val, idx = parseValue(str, idx)
        obj[key] = val
        idx = skipWs(str, idx)
        local c = str:sub(idx, idx)
        if c == "}" then
            return obj, idx + 1
        elseif c == "," then
            idx = skipWs(str, idx + 1)
        else
            error("Expected ',' or '}' in JSON object at position " .. tostring(idx))
        end
    end
end

parseValue = function(str, idx)
    idx = skipWs(str, idx)
    local c = str:sub(idx, idx)
    if c == '"' then
        return parseString(str, idx)
    elseif c == "{" then
        return parseObject(str, idx)
    elseif c == "[" then
        return parseArray(str, idx)
    elseif c == "t" and str:sub(idx, idx + 3) == "true" then
        return true, idx + 4
    elseif c == "f" and str:sub(idx, idx + 4) == "false" then
        return false, idx + 5
    elseif c == "n" and str:sub(idx, idx + 3) == "null" then
        return nil, idx + 4
    elseif c:match("[%d%-]") then
        return parseNumber(str, idx)
    end
    error("Unexpected JSON token at position " .. tostring(idx))
end

local function escapeJsonString(s)
    local replacements = {
        ['\\'] = '\\\\',
        ['"'] = '\\"',
        ['\b'] = '\\b',
        ['\f'] = '\\f',
        ['\n'] = '\\n',
        ['\r'] = '\\r',
        ['\t'] = '\\t',
    }
    return '"' .. tostring(s):gsub('[%z\1-\31\\"]', function(c)
        return replacements[c] or string.format('\\u%04x', string.byte(c))
    end) .. '"'
end

local function isJsonArray(tbl)
    local maxIdx = 0
    local count = 0
    for k, _ in pairs(tbl) do
        if type(k) ~= "number" or k < 1 or math.floor(k) ~= k then
            return false, 0
        end
        if k > maxIdx then
            maxIdx = k
        end
        count = count + 1
    end
    if maxIdx ~= count then
        return false, 0
    end
    return true, maxIdx
end

function BridgeUtils.encodeJson(val)
    local t = type(val)
    if val == nil then
        return "null"
    elseif t == "boolean" then
        return val and "true" or "false"
    elseif t == "number" then
        if val ~= val or val == math.huge or val == -math.huge then
            return "null"
        end
        return tostring(val)
    elseif t == "string" then
        return escapeJsonString(val)
    elseif t == "table" then
        local isArr, len = isJsonArray(val)
        if isArr then
            local parts = {}
            for i = 1, len do
                parts[i] = BridgeUtils.encodeJson(val[i])
            end
            return "[" .. table.concat(parts, ",") .. "]"
        else
            local parts = {}
            for k, v in pairs(val) do
                if type(k) == "string" and v ~= nil then
                    parts[#parts + 1] = escapeJsonString(k) .. ":" .. BridgeUtils.encodeJson(v)
                end
            end
            return "{" .. table.concat(parts, ",") .. "}"
        end
    end
    return "null"
end

function BridgeUtils.writeFile(filePath, content)
    local fh, err = io.open(filePath, "wb")
    if not fh then
        return false, tostring(err or "Unable to open file for writing")
    end
    fh:write(tostring(content or ""))
    fh:close()
    return true, nil
end

function BridgeUtils.decodeJson(text)
    if type(text) ~= "string" then
        return nil, "Empty JSON payload"
    end
    local trimmed = text:match("^%s*(.-)%s*$")
    if not trimmed or trimmed == "" then
        return nil, "Empty JSON output"
    end
    local ok, res = pcall(function()
        local val, _ = parseValue(trimmed, 1)
        return val
    end)
    if not ok then
        return nil, tostring(res)
    end
    return res, nil
end

function BridgeUtils.bridgeConfigPath()
    local home = LrPathUtils.getStandardFilePath("home")
    local cfgDir = LrPathUtils.child(LrPathUtils.child(home, ".config"), "antigravity_studio")
    return LrPathUtils.child(cfgDir, "lr_plugin_bridge.json")
end

function BridgeUtils.resolveCliBinary()
    local prefs = LrPrefs.prefsForPlugin()
    if prefs.customCliPath and prefs.customCliPath ~= "" then
        if LrFileUtils.exists(prefs.customCliPath) == "file" then
            return prefs.customCliPath
        end
    end

    -- 1. Check untracked local installer bridge config (~/.config/antigravity_studio/lr_plugin_bridge.json)
    local bridgeJsonPath = BridgeUtils.bridgeConfigPath()
    if LrFileUtils.exists(bridgeJsonPath) == "file" then
        local ok, raw = pcall(LrFileUtils.readFile, bridgeJsonPath)
        if ok and raw then
            local parsed, _ = BridgeUtils.decodeJson(raw)
            if parsed then
                local cand = parsed.agvs_restore_bin or parsed.agvs_nb3_bin
                if cand and LrFileUtils.exists(cand) == "file" then
                    return cand
                end
            end
        end
    end

    -- 2. Check grandparent of _PLUGIN.path (when loaded directly or via resolved symlink from <repo>/lr_plugins/AGVSRestore.lrplugin)
    if _PLUGIN and _PLUGIN.path then
        local lrPluginsDir = LrPathUtils.parent(_PLUGIN.path)
        if lrPluginsDir then
            local repoRoot = LrPathUtils.parent(lrPluginsDir)
            if repoRoot then
                local venvBin = LrPathUtils.child(LrPathUtils.child(repoRoot, ".venv"), "bin")
                for _, binName in ipairs({ "agvs-restore", "agvs-nb3" }) do
                    local venvCli = LrPathUtils.child(venvBin, binName)
                    if LrFileUtils.exists(venvCli) == "file" then
                        return venvCli
                    end
                end
            end
        end
    end

    -- 3. Check ~/.local/bin/agvs-restore (or agvs-nb3)
    local home = LrPathUtils.getStandardFilePath("home")
    local localBinDir = LrPathUtils.child(LrPathUtils.child(home, ".local"), "bin")
    for _, binName in ipairs({ "agvs-restore", "agvs-nb3" }) do
        local localBin = LrPathUtils.child(localBinDir, binName)
        if LrFileUtils.exists(localBin) == "file" then
            return localBin
        end
    end

    return nil
end

function BridgeUtils.makeTempWorkDir()
    local baseTemp = LrPathUtils.getStandardFilePath("temp")
    local uid = LrUUID.generateUUID():gsub("-", "")
    local dir = LrPathUtils.child(baseTemp, "agvs_restore_" .. uid)
    LrFileUtils.createAllDirectories(dir)
    return dir
end

function BridgeUtils.runCliJson(argsList)
    local cliBin = BridgeUtils.resolveCliBinary()
    if not cliBin then
        return nil, "Could not locate agvs-restore binary. Run 'agvs-restore install-lr-plugin' in your studio terminal or set the CLI path in Plug-in Manager."
    end

    local workDir = BridgeUtils.makeTempWorkDir()
    local outJson = LrPathUtils.child(workDir, "stdout.json")
    local errLog = LrPathUtils.child(workDir, "stderr.log")

    local parts = { BridgeUtils.shellQuote(cliBin) }
    for _, a in ipairs(argsList) do
        parts[#parts + 1] = BridgeUtils.shellQuote(a)
    end
    local cmd = table.concat(parts, " ") .. " > " .. BridgeUtils.shellQuote(outJson) .. " 2> " .. BridgeUtils.shellQuote(errLog)

    local exitCode = LrTasks.execute(cmd)
    local stdoutText = ""
    local stderrText = ""
    if LrFileUtils.exists(outJson) == "file" then
        local okOut, txtOut = pcall(LrFileUtils.readFile, outJson)
        if okOut and txtOut then stdoutText = txtOut end
    end
    if LrFileUtils.exists(errLog) == "file" then
        local okErr, txtErr = pcall(LrFileUtils.readFile, errLog)
        if okErr and txtErr then stderrText = txtErr end
    end

    pcall(LrFileUtils.delete, outJson)
    pcall(LrFileUtils.delete, errLog)
    pcall(LrFileUtils.delete, workDir)

    local parsed, jsonErr = BridgeUtils.decodeJson(stdoutText)
    if exitCode ~= 0 then
        local detail = (parsed and parsed.error) or stderrText:match("^%s*(.-)%s*$") or stdoutText:match("^%s*(.-)%s*$") or ("Exit code " .. tostring(exitCode))
        return parsed, detail
    end
    if not parsed then
        return nil, "Failed to parse agvs-restore JSON output: " .. tostring(jsonErr) .. " (" .. tostring(stderrText) .. ")"
    end
    return parsed, nil
end

return BridgeUtils

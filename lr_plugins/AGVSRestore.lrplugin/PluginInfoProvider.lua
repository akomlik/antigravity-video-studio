local LrDialogs = import 'LrDialogs'
local LrFileUtils = import 'LrFileUtils'
local LrPathUtils = import 'LrPathUtils'
local LrPrefs = import 'LrPrefs'
local LrTasks = import 'LrTasks'
local LrView = import 'LrView'

local BridgeUtils
if _PLUGIN and _PLUGIN.path and LrFileUtils.exists(LrPathUtils.child(_PLUGIN.path, "BridgeUtils.lua")) == "file" then
    BridgeUtils = dofile(LrPathUtils.child(_PLUGIN.path, "BridgeUtils.lua"))
else
    BridgeUtils = require 'BridgeUtils'
end

local PluginInfoProvider = {}

function PluginInfoProvider.sectionsForTopOfDialog(f, propertyTable)
    local prefs = LrPrefs.prefsForPlugin()
    local resolvedCli = BridgeUtils.resolveCliBinary()

    propertyTable.customCliPath = prefs.customCliPath or ""
    propertyTable.resolvedCliStatus = resolvedCli or "(Not found — run 'agvs-restore install-lr-plugin' in Terminal)"
    propertyTable.lastRunSummary = prefs.lastRunSummary or "No restoration batches executed yet in this session."
    propertyTable.lastRunError = prefs.lastRunError or ""
    propertyTable.healthReport = "Click 'Verify Active Model & API Key' to check studio.conf model, GEMINI_API_KEY, exiftool & ffmpeg."

    propertyTable:addObserver("customCliPath", function(_, _, val)
        prefs.customCliPath = val
        local updated = BridgeUtils.resolveCliBinary()
        propertyTable.resolvedCliStatus = updated or "(Not found — check custom path or run 'agvs-restore install-lr-plugin')"
    end)

    local sections = {
        {
            title = "AGVS Restore & Colorize — Engine & Keychain Status",

            f:static_text {
                title = "Restores B&W/color archival scans, removes scratches/dust, outpaints 16:9 4K hero frames, and stacks <Stem>-NN derivatives non-destructively above originals inside Lightroom Classic. Active AI model is configured centrally in studio.conf (models.image_restore).",
                fill_horizontal = 1,
                width_in_chars = 72,
                height_in_lines = 3,
            },

            f:row {
                f:static_text {
                    title = "Active AGVS CLI:",
                    width = 145,
                    alignment = "right",
                },
                f:static_text {
                    title = LrView.bind("resolvedCliStatus"),
                    fill_horizontal = 1,
                },
            },

            f:row {
                f:static_text {
                    title = "Custom CLI Override:",
                    width = 145,
                    alignment = "right",
                },
                f:edit_field {
                    value = LrView.bind("customCliPath"),
                    width_in_chars = 48,
                    tooltip = "Leave blank to auto-detect via ~/.config/antigravity_studio/lr_plugin_bridge.json",
                },
            },

            f:row {
                f:push_button {
                    title = "Verify Active Model & API Key",
                    action = function()
                        LrTasks.startAsyncTask(function()
                            propertyTable.healthReport = "Running agvs-restore doctor..."
                            local res, err = BridgeUtils.runCliJson({ "doctor", "--json" })
                            if not res then
                                propertyTable.healthReport = "Health check failed: " .. tostring(err) ..
                                    "\nAction: Run 'agvs-restore install-lr-plugin' and 'agvs-restore store-key' in Terminal."
                            else
                                local keyStatus = res.api_key_found
                                    and ("Authenticated (" .. tostring(res.masked_key or "***") .. ")")
                                    or "MISSING — run 'agvs-restore store-key' in Terminal to save to macOS Keychain"
                                propertyTable.healthReport = string.format(
                                    "Active Model (studio.conf): %s | SDK: google-genai %s\nGEMINI_API_KEY: %s\nexiftool: %s | ffmpeg: %s",
                                    tostring(res.model_id or "configured"),
                                    tostring(res.google_genai_version or "installed"),
                                    keyStatus,
                                    tostring(res.exiftool or "missing"),
                                    tostring(res.ffmpeg or "missing")
                                )
                                if not res.api_key_found then
                                    LrDialogs.message(
                                        "GEMINI_API_KEY Setup Required",
                                        "Finder-launched Lightroom Classic does not inherit shell .zshrc variables.\n\n" ..
                                        "Run this one-time command in Terminal:\n  agvs-restore store-key\n\n" ..
                                        "That securely stores GEMINI_API_KEY in macOS Keychain ('AGVS_GEMINI_API_KEY').",
                                        "warning"
                                    )
                                end
                            end
                        end)
                    end,
                },
            },

            f:static_text {
                title = LrView.bind("healthReport"),
                fill_horizontal = 1,
                width_in_chars = 72,
                height_in_lines = 4,
            },

            f:separator { fill_horizontal = 1 },

            f:static_text {
                title = "Last Batch Summary:",
                font = "<system/bold>",
            },
            f:static_text {
                title = LrView.bind("lastRunSummary"),
                fill_horizontal = 1,
                width_in_chars = 72,
                height_in_lines = 2,
            },
            f:static_text {
                title = LrView.bind("lastRunError"),
                fill_horizontal = 1,
                width_in_chars = 72,
                height_in_lines = 3,
            },
        },
    }
    return sections
end

return PluginInfoProvider

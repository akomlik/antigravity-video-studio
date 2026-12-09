local LrBinding = import 'LrBinding'
local LrDialogs = import 'LrDialogs'
local LrFunctionContext = import 'LrFunctionContext'
local LrPrefs = import 'LrPrefs'
local LrView = import 'LrView'

local RestoreDialog = {}

function RestoreDialog.present(selectedPhotos)
    local count = selectedPhotos and #selectedPhotos or 0
    local resultOptions = nil

    LrFunctionContext.callWithContext("AGVSRestoreModalDialog", function(context)
        local prefs = LrPrefs.prefsForPlugin()
        local props = LrBinding.makePropertyTable(context)

        props.operation = prefs.operation or "restore_and_colorize"
        props.eraHint = prefs.eraHint or ""
        props.numCandidates = tonumber(prefs.numCandidates) or 1
        props.outputFormat = prefs.outputFormat or "jpg"
        props.targetResolution = prefs.targetResolution or "match_source"
        props.thinkingLevel = prefs.thinkingLevel or "minimal"
        props.stackAbove = (prefs.stackAbove == nil) and true or prefs.stackAbove
        props.copyMetadata = (prefs.copyMetadata == nil) and true or prefs.copyMetadata
        props.hideOriginalInSmartFolders = (prefs.hideOriginalInSmartFolders == nil) and true or prefs.hideOriginalInSmartFolders

        local f = LrView.osFactory()
        local selectionSummary
        if count == 1 then
            local name = selectedPhotos[1]:getFormattedMetadata("fileName") or "1 selected photo"
            selectionSummary = "Selected Photo: " .. name .. " (1:1 aspect-padded, Develop adjustments & crop applied)"
        else
            selectionSummary = string.format(
                "Batch Selection: %d photos selected (1:1 aspect-padded, Develop adjustments & crops applied)",
                count
            )
        end

        local contents = f:column {
            bind_to_object = props,
            spacing = f:control_spacing(),
            fill_horizontal = 1,

            f:static_text {
                title = selectionSummary,
                font = "<system/bold>",
                fill_horizontal = 1,
            },

            f:separator { fill_horizontal = 1 },

            f:row {
                spacing = f:label_spacing(),
                f:static_text {
                    title = "Operation:",
                    width = 155,
                    alignment = "right",
                },
                f:popup_menu {
                    value = LrView.bind("operation"),
                    width = 430,
                    items = {
                        {
                            title = "Restore + Colorize (Remove scan artifacts, scratches & colorize B&W)",
                            value = "restore_and_colorize",
                        },
                        {
                            title = "Restore Only (Remove artifacts & blemishes, keep original B&W / Color)",
                            value = "restore_only",
                        },
                        {
                            title = "Colorize Only (Clean B&W scan -> natural film color)",
                            value = "colorize_only",
                        },
                        {
                            title = "Outpaint to 16:9 4K (Slide / Video Hero Frame)",
                            value = "outpaint_16x9",
                        },
                    },
                },
            },

            f:row {
                spacing = f:label_spacing(),
                f:static_text {
                    title = "Era / Subject Hint:",
                    width = 155,
                    alignment = "right",
                },
                f:edit_field {
                    value = LrView.bind("eraHint"),
                    width_in_chars = 44,
                    immediate = true,
                    tooltip = "Optional period or subject context, e.g. '1975 Soviet home portrait, natural subdued 35mm film tones'",
                },
            },

            f:row {
                spacing = f:label_spacing(),
                f:static_text {
                    title = "",
                    width = 155,
                },
                f:static_text {
                    title = "Optional context (e.g. \"1975 Soviet home portrait, natural 35mm film tones\"). Persisted across runs.",
                    font = "<system/small>",
                },
            },

            f:row {
                spacing = f:label_spacing(),
                f:static_text {
                    title = "Candidates per Photo:",
                    width = 155,
                    alignment = "right",
                },
                f:popup_menu {
                    value = LrView.bind("numCandidates"),
                    width = 270,
                    items = {
                        { title = "1 (Direct Stack)", value = 1 },
                        { title = "2 Candidates", value = 2 },
                        { title = "3 Candidates (Audition Best)", value = 3 },
                    },
                },
            },

            f:row {
                spacing = f:label_spacing(),
                f:static_text {
                    title = "Output Format:",
                    width = 155,
                    alignment = "right",
                },
                f:popup_menu {
                    value = LrView.bind("outputFormat"),
                    width = 270,
                    items = {
                        { title = "High-Quality JPEG (95%, compact)", value = "jpg" },
                        { title = "16-bit TIFF", value = "tif" },
                    },
                },
            },

            f:row {
                spacing = f:label_spacing(),
                f:static_text {
                    title = "Target Resolution:",
                    width = 155,
                    alignment = "right",
                },
                f:popup_menu {
                    value = LrView.bind("targetResolution"),
                    width = 270,
                    items = {
                        { title = "Match Source Scan Dimensions (Exact 1:1)", value = "match_source" },
                        { title = "2K Proportional (2048px long edge)", value = "2K" },
                        { title = "4K Master (3840px long edge)", value = "4K" },
                    },
                },
            },

            f:row {
                spacing = f:label_spacing(),
                f:static_text {
                    title = "Face / Scene Fidelity:",
                    width = 155,
                    alignment = "right",
                },
                f:popup_menu {
                    value = LrView.bind("thinkingLevel"),
                    width = 270,
                    items = {
                        { title = "Strict Optical Lock (minimal thinking — best for faces)", value = "minimal" },
                        { title = "Balanced Reconstruction (medium thinking)", value = "medium" },
                        { title = "Deep Damage Repair (high thinking)", value = "high" },
                    },
                },
            },

            f:separator { fill_horizontal = 1 },

            f:checkbox {
                title = "Stack restored photo ON TOP of original scan",
                value = LrView.bind("stackAbove"),
            },

            f:checkbox {
                title = "Copy all metadata (Caption, Title, Rating, Pick flag, GPS, Keywords & active collections)",
                value = LrView.bind("copyMetadata"),
            },

            f:checkbox {
                title = "Hide underlying original in Published Smart Folders (set Label=\"stack\" & AGVS Stack Role)",
                value = LrView.bind("hideOriginalInSmartFolders"),
            },
        }

        local action = LrDialogs.presentModalDialog {
            title = "AGVS Restore & Colorize (Nano Banana 3)",
            contents = contents,
            actionVerb = (count > 1) and string.format("Restore %d Photos", count) or "Restore Photo",
            cancelVerb = "Cancel",
        }

        if action == "ok" then
            prefs.operation = props.operation
            prefs.eraHint = props.eraHint or ""
            prefs.numCandidates = props.numCandidates
            prefs.outputFormat = props.outputFormat
            prefs.targetResolution = props.targetResolution
            prefs.thinkingLevel = props.thinkingLevel
            prefs.stackAbove = props.stackAbove
            prefs.copyMetadata = props.copyMetadata
            prefs.hideOriginalInSmartFolders = props.hideOriginalInSmartFolders

            resultOptions = {
                operation = props.operation,
                eraHint = props.eraHint or "",
                numCandidates = tonumber(props.numCandidates) or 1,
                outputFormat = props.outputFormat or "jpg",
                targetResolution = props.targetResolution or "match_source",
                thinkingLevel = props.thinkingLevel or "minimal",
                stackAbove = props.stackAbove and true or false,
                copyMetadata = props.copyMetadata and true or false,
                hideOriginalInSmartFolders = props.hideOriginalInSmartFolders and true or false,
            }
        end
    end)

    return resultOptions
end

return RestoreDialog

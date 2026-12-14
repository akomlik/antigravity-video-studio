local LrBinding = import 'LrBinding'
local LrDialogs = import 'LrDialogs'
local LrFileUtils = import 'LrFileUtils'
local LrFunctionContext = import 'LrFunctionContext'
local LrPathUtils = import 'LrPathUtils'
local LrPrefs = import 'LrPrefs'
local LrView = import 'LrView'

local RestoreDialog = {}

function RestoreDialog.present(selectedPhotos, batchStats)
    local count = selectedPhotos and #selectedPhotos or 0
    local stats = batchStats or {}
    local unprocessedCount = tonumber(stats.unprocessedCount) or count
    local alreadyProcessedCount = tonumber(stats.alreadyProcessedCount) or 0
    local resultOptions = nil

    LrFunctionContext.callWithContext("AGVSRestoreModalDialog", function(context)
        local prefs = LrPrefs.prefsForPlugin()
        local props = LrBinding.makePropertyTable(context)

        props.operation = prefs.operation or "restore_and_colorize"
        props.eraHint = prefs.eraHint or ""
        props.customReferenceImage = (prefs.customReferenceImage and LrFileUtils.exists(prefs.customReferenceImage) == "file")
            and prefs.customReferenceImage or ""
        props.numCandidates = tonumber(prefs.numCandidates) or 1
        props.outputFormat = prefs.outputFormat or "jpg"
        props.targetResolution = prefs.targetResolution or "match_source"
        props.thinkingLevel = prefs.thinkingLevel or "minimal"
        props.stackAbove = (prefs.stackAbove == nil) and true or prefs.stackAbove
        props.copyMetadata = (prefs.copyMetadata == nil) and true or prefs.copyMetadata
        props.hideOriginalInSmartFolders = (prefs.hideOriginalInSmartFolders == nil) and true or prefs.hideOriginalInSmartFolders
        props.matchFolderWardrobe = (prefs.matchFolderWardrobe == nil) and true or prefs.matchFolderWardrobe
        local defaultSkip = (count > 1) and ((prefs.skipAlreadyProcessed == nil) and true or prefs.skipAlreadyProcessed) or false
        props.skipAlreadyProcessed = defaultSkip
        local defaultBatchApi = (count > 1) and ((prefs.useBatchApi == nil) and false or prefs.useBatchApi) or false
        props.useBatchApi = defaultBatchApi

        local f = LrView.osFactory()
        local selectionSummary
        if count == 1 then
            local name = selectedPhotos[1]:getFormattedMetadata("fileName") or "1 selected photo"
            local cloneNote = (alreadyProcessedCount > 0) and " [already has clone — will create next -NN]" or ""
            selectionSummary = "Selected Photo: " .. name .. cloneNote
        else
            selectionSummary = string.format(
                "Batch Selection: %d selected — %d unprocessed original%s, %d already have restored/PS clones",
                count,
                unprocessedCount,
                (unprocessedCount == 1) and "" or "s",
                alreadyProcessedCount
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
                    width_in_chars = 38,
                    immediate = true,
                    tooltip = "Optional period or subject context, e.g. '1975 school friends outdoors, spring greenery, natural 35mm film color'",
                },
                f:push_button {
                    title = "Clear",
                    action = function()
                        props.eraHint = ""
                    end,
                },
            },

            f:row {
                spacing = f:label_spacing(),
                f:static_text {
                    title = "",
                    width = 155,
                },
                f:static_text {
                    title = "Optional context (e.g. uniform/wardrobe colors, era, indoor/outdoor lighting). Persisted across runs.",
                    font = "<system/small>",
                },
            },

            f:row {
                spacing = f:label_spacing(),
                f:static_text {
                    title = "Color Reference Image:",
                    width = 155,
                    alignment = "right",
                },
                f:edit_field {
                    value = LrView.bind("customReferenceImage"),
                    width_in_chars = 30,
                    immediate = true,
                    tooltip = "Optional garment/uniform swatch or color reference photo path (.jpg/.png/.tif/.webp)",
                },
                f:push_button {
                    title = "Choose...",
                    action = function()
                        local initDir = nil
                        if props.customReferenceImage and props.customReferenceImage ~= "" then
                            initDir = LrPathUtils.parent(props.customReferenceImage)
                        elseif prefs.lastReferenceDir and LrFileUtils.exists(prefs.lastReferenceDir) == "directory" then
                            initDir = prefs.lastReferenceDir
                        end
                        local chosen = LrDialogs.runOpenPanel {
                            title = "Choose Color / Uniform / Garment Reference Image",
                            canChooseFiles = true,
                            canChooseDirectories = false,
                            allowsMultipleSelection = false,
                            initialDirectory = initDir,
                            fileTypes = { "jpg", "jpeg", "png", "tif", "tiff", "webp", "JPG", "JPEG", "PNG", "TIF", "TIFF" },
                        }
                        if chosen and chosen[1] then
                            props.customReferenceImage = chosen[1]
                            prefs.lastReferenceDir = LrPathUtils.parent(chosen[1])
                        end
                    end,
                },
                f:push_button {
                    title = "Clear",
                    action = function()
                        props.customReferenceImage = ""
                    end,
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
                    width = 410,
                    items = {
                        { title = "Match Source Scan (Smart 1K / 2K / 4K API Tier)", value = "match_source" },
                        { title = "Match Source Scan — Cap API at 2K (Best Print Cost/Quality)", value = "match_source_2k_cap" },
                        { title = "1K Economy (1024px long edge — lowest token cost)", value = "1K" },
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

            f:checkbox {
                title = "Match clothing & scene colors across same-folder / same-person photos (Face/Keyword continuity)",
                value = LrView.bind("matchFolderWardrobe"),
            },

            f:checkbox {
                title = string.format(
                    "Skip photos that already have a restored or Photoshop clone (%d unprocessed of %d selected)",
                    unprocessedCount,
                    count
                ),
                value = LrView.bind("skipAlreadyProcessed"),
                enabled = (count > 1 and alreadyProcessedCount > 0),
            },

            f:checkbox {
                title = "Use Gemini Batch API — 50% token discount (parallel async queue, ~2–10 min turnaround for bulk folders)",
                value = LrView.bind("useBatchApi"),
            },
        }

        local runLabel = "Restore Photo"
        if count > 1 then
            if unprocessedCount > 0 and alreadyProcessedCount > 0 then
                runLabel = string.format("Restore Photos (%d new)", unprocessedCount)
            else
                runLabel = string.format("Restore %d Photos", count)
            end
        end

        local dialogArgs = {
            title = "AGVS Restore & Colorize",
            contents = contents,
            actionVerb = runLabel,
            cancelVerb = "Cancel",
        }
        if count > 1 and unprocessedCount > 0 and alreadyProcessedCount > 0 then
            dialogArgs.otherVerb = string.format("Select %d Unprocessed in Grid", unprocessedCount)
        end

        local action = LrDialogs.presentModalDialog(dialogArgs)

        if action == "other" then
            resultOptions = {
                selectUnprocessedOnly = true,
            }
        elseif action == "ok" then
            prefs.operation = props.operation
            prefs.eraHint = props.eraHint or ""
            prefs.customReferenceImage = props.customReferenceImage or ""
            prefs.numCandidates = props.numCandidates
            prefs.outputFormat = props.outputFormat
            prefs.targetResolution = props.targetResolution
            prefs.thinkingLevel = props.thinkingLevel
            prefs.stackAbove = props.stackAbove
            prefs.copyMetadata = props.copyMetadata
            prefs.hideOriginalInSmartFolders = props.hideOriginalInSmartFolders
            prefs.matchFolderWardrobe = props.matchFolderWardrobe
            if count > 1 then
                prefs.skipAlreadyProcessed = props.skipAlreadyProcessed
                prefs.useBatchApi = props.useBatchApi
            end

            resultOptions = {
                operation = props.operation,
                eraHint = props.eraHint or "",
                customReferenceImage = props.customReferenceImage or "",
                numCandidates = tonumber(props.numCandidates) or 1,
                outputFormat = props.outputFormat or "jpg",
                targetResolution = props.targetResolution or "match_source",
                thinkingLevel = props.thinkingLevel or "minimal",
                stackAbove = props.stackAbove and true or false,
                copyMetadata = props.copyMetadata and true or false,
                hideOriginalInSmartFolders = props.hideOriginalInSmartFolders and true or false,
                matchFolderWardrobe = props.matchFolderWardrobe and true or false,
                skipAlreadyProcessed = (count > 1 and props.skipAlreadyProcessed) and true or false,
                useBatchApi = props.useBatchApi and true or false,
            }
        end
    end)

    return resultOptions
end

return RestoreDialog

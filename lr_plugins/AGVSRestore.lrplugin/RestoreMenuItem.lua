local LrApplication = import 'LrApplication'
local LrDialogs = import 'LrDialogs'
local LrExportSession = import 'LrExportSession'
local LrFileUtils = import 'LrFileUtils'
local LrPathUtils = import 'LrPathUtils'
local LrPrefs = import 'LrPrefs'
local LrProgressScope = import 'LrProgressScope'
local LrTasks = import 'LrTasks'

local BridgeUtils = require 'BridgeUtils'
local RestoreDialog = require 'RestoreDialog'

local WRITE_ACCESS_TIMEOUT = { timeout = 30 }

local function collectActiveRegularCollections(catalog)
    local activeSources = catalog:getActiveSources() or {}
    local entries = {}
    for _, src in ipairs(activeSources) do
        if type(src) == "table" and src.type and src:type() == "LrCollection" then
            local okSmart, isSmart = pcall(function() return src:isSmartCollection() end)
            if okSmart and not isSmart then
                local memberIds = {}
                local okPhotos, photos = pcall(function() return src:getPhotos() end)
                if okPhotos and photos then
                    for _, p in ipairs(photos) do
                        if p and p.localIdentifier then
                            memberIds[p.localIdentifier] = true
                        end
                    end
                end
                entries[#entries + 1] = {
                    collection = src,
                    memberIds = memberIds,
                }
            end
        end
    end
    return entries
end

local function exportDevelopedIntermediate(sourcePhoto, tempDir, outputFormat)
    local isTiff = (outputFormat == "tif")
    local exportSettings = {
        LR_export_destinationType = "specificFolder",
        LR_export_destinationPathPrefix = tempDir,
        LR_export_useSubfolder = false,
        LR_collisionHandling = "overwrite",
        LR_export_postProcessing = "doNothing",
        LR_size_doConstrain = false,
        LR_removeLocationMetadata = false,
        LR_minimizeEmbeddedMetadata = false,
    }
    if isTiff then
        exportSettings.LR_format = "TIFF"
        exportSettings.LR_export_colorSpace = "sRGB"
        exportSettings.LR_tiff_compressionMethod = "compressionMethod_LZW"
        exportSettings.LR_tiff_bitDepth = 16
    else
        exportSettings.LR_format = "JPEG"
        exportSettings.LR_jpeg_quality = 0.96
        exportSettings.LR_jpeg_useLimitSize = false
        exportSettings.LR_export_colorSpace = "sRGB"
    end

    local session = LrExportSession {
        photosToExport = { sourcePhoto },
        exportSettings = exportSettings,
    }
    session:doExportOnCurrentTask()

    for _, rendition in session:renditions() do
        local rendered, pathOrMessage = rendition:waitForRender()
        if rendered and LrFileUtils.exists(pathOrMessage) == "file" then
            return pathOrMessage, nil
        else
            return nil, tostring(pathOrMessage or "Lightroom failed to render Develop intermediate")
        end
    end
    return nil, "Lightroom export session produced zero renditions"
end

local function importAndCatalogOutputs(catalog, sourcePhoto, outputPaths, options, activeCollectionEntries)
    local importedCount = 0
    local rating = nil
    local colorLabel = nil
    local keywords = {}

    if options.copyMetadata then
        rating = sourcePhoto:getRawMetadata("rating")
        colorLabel = sourcePhoto:getRawMetadata("colorNameForLabel")
        keywords = sourcePhoto:getRawMetadata("keywords") or {}
    end

    catalog:withWriteAccessDo("AGVS Restore & Colorize", function()
        local trackingKw = catalog:createKeyword("_AGVS_Restored", {}, false, nil, true)

        -- Iterate in reverse when multiple candidates exist so _v1 lands right on top of sourcePhoto
        for idx = #outputPaths, 1, -1 do
            local outPath = outputPaths[idx]
            if LrFileUtils.exists(outPath) == "file" then
                local addedPhoto = catalog:findPhotoByPath(outPath)
                if not addedPhoto then
                    if options.stackAbove then
                        addedPhoto = catalog:addPhoto(outPath, sourcePhoto, "above")
                    else
                        addedPhoto = catalog:addPhoto(outPath)
                    end
                end

                if addedPhoto then
                    importedCount = importedCount + 1
                    if trackingKw then
                        addedPhoto:addKeyword(trackingKw)
                    end
                    if options.copyMetadata then
                        if rating and rating > 0 then
                            addedPhoto:setRawMetadata("rating", rating)
                        end
                        if colorLabel and colorLabel ~= "" and colorLabel ~= "grey" then
                            pcall(function()
                                addedPhoto:setRawMetadata("colorNameForLabel", colorLabel)
                            end)
                        end
                        for _, kw in ipairs(keywords) do
                            addedPhoto:addKeyword(kw)
                        end
                        for _, colEntry in ipairs(activeCollectionEntries) do
                            if sourcePhoto.localIdentifier and colEntry.memberIds[sourcePhoto.localIdentifier] then
                                colEntry.collection:addPhotos({ addedPhoto })
                            end
                        end
                    end
                end
            end
        end
    end, WRITE_ACCESS_TIMEOUT)

    return importedCount
end

LrTasks.startAsyncTask(function()
    local catalog = LrApplication.activeCatalog()
    local targetPhotos = catalog:getTargetPhotos() or {}
    if #targetPhotos == 0 then
        LrDialogs.message(
            "AGVS Restore & Colorize",
            "Select one or more archival photos in Library or Develop first.",
            "info"
        )
        return
    end

    local cliBin = BridgeUtils.resolveCliBinary()
    if not cliBin then
        LrDialogs.showError(
            "AGVS Nano Banana 3 CLI Not Found\n\n" ..
            "Run 'agvs-nb3 install-lr-plugin' once in your Antigravity Video Studio terminal, " ..
            "or verify the CLI path in File -> Plug-in Manager."
        )
        return
    end

    local options = RestoreDialog.present(targetPhotos)
    if not options then
        return
    end

    local prefs = LrPrefs.prefsForPlugin()
    local activeCollectionEntries = collectActiveRegularCollections(catalog)
    local total = #targetPhotos
    local restoredPhotos = 0
    local importedFiles = 0
    local errors = {}

    local progressScope = LrProgressScope {
        title = "AGVS Nano Banana 3 Restore",
    }

    for i, sourcePhoto in ipairs(targetPhotos) do
        if progressScope:isCanceled() then
            break
        end

        local rawPath = sourcePhoto:getRawMetadata("path")
        local fileName = sourcePhoto:getFormattedMetadata("fileName") or LrPathUtils.leafName(rawPath or "") or tostring(i)
        progressScope:setCaption(string.format("AGVS Nano Banana 3: Restoring photo %d of %d (%s)...", i, total, fileName))
        progressScope:setPortionComplete(i - 1, total)

        if not rawPath or LrFileUtils.exists(rawPath) ~= "file" then
            errors[#errors + 1] = fileName .. ": Original file is offline or missing on disk."
        else
            local sourceFolder = LrPathUtils.parent(rawPath)
            local tempExportDir = BridgeUtils.makeTempWorkDir()
            local tempRenderedPath, exportErr = exportDevelopedIntermediate(sourcePhoto, tempExportDir, options.outputFormat)

            if not tempRenderedPath then
                errors[#errors + 1] = fileName .. ": " .. tostring(exportErr)
            else
                local cliArgs = {
                    "restore",
                    "--input", tempRenderedPath,
                    "--original-source", rawPath,
                    "--output-dir", sourceFolder,
                    "--mode", options.operation,
                    "--candidates", tostring(options.numCandidates),
                    "--format", options.outputFormat,
                    "--resolution", options.targetResolution,
                    "--json",
                }
                if options.eraHint and options.eraHint ~= "" then
                    cliArgs[#cliArgs + 1] = "--era-hint"
                    cliArgs[#cliArgs + 1] = options.eraHint
                end

                local payload, cliErr = BridgeUtils.runCliJson(cliArgs)
                if not payload or payload.status ~= "ok" or not payload.outputs or #payload.outputs == 0 then
                    errors[#errors + 1] = fileName .. ": " .. tostring(cliErr or (payload and payload.error) or "No output generated")
                else
                    local okImport, countOrErr = LrTasks.pcall(function()
                        return importAndCatalogOutputs(catalog, sourcePhoto, payload.outputs, options, activeCollectionEntries)
                    end)
                    if okImport then
                        restoredPhotos = restoredPhotos + 1
                        importedFiles = importedFiles + (tonumber(countOrErr) or 0)
                    else
                        errors[#errors + 1] = fileName .. ": Catalog stack/import failed (" .. tostring(countOrErr) .. ")"
                    end
                end

                pcall(LrFileUtils.delete, tempRenderedPath)
            end
            pcall(LrFileUtils.delete, tempExportDir)
        end

        progressScope:setPortionComplete(i, total)
    end

    local wasCanceled = progressScope:isCanceled()
    progressScope:done()

    local stackNote = options.stackAbove and "Stacked on top of originals." or "Imported beside originals."
    local summary = string.format(
        "Restored %d of %d photo%s (%d file%s, %d error%s)%s. %s",
        restoredPhotos,
        total,
        (total == 1) and "" or "s",
        importedFiles,
        (importedFiles == 1) and "" or "s",
        #errors,
        (#errors == 1) and "" or "s",
        wasCanceled and " [Canceled early]" or "",
        stackNote
    )
    prefs.lastRunSummary = summary
    if #errors > 0 then
        prefs.lastRunError = table.concat(errors, "\n")
        local previewErrors = {}
        for idx = 1, math.min(#errors, 5) do
            previewErrors[#previewErrors + 1] = "• " .. errors[idx]
        end
        if #errors > 5 then
            previewErrors[#previewErrors + 1] = string.format("...and %d more error(s).", #errors - 5)
        end
        LrDialogs.message(
            "AGVS Restore & Colorize Completed with Errors",
            summary .. "\n\n" .. table.concat(previewErrors, "\n") ..
            "\n\nTip: If GEMINI_API_KEY authentication failed, run 'agvs-nb3 store-key' once in Terminal.",
            "warning"
        )
    else
        prefs.lastRunError = ""
        LrDialogs.message("AGVS Restore & Colorize", summary, "info")
    end
end)

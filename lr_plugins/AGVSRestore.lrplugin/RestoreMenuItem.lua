local LrApplication = import 'LrApplication'
local LrDialogs = import 'LrDialogs'
local LrExportSession = import 'LrExportSession'
local LrFileUtils = import 'LrFileUtils'
local LrPathUtils = import 'LrPathUtils'
local LrPrefs = import 'LrPrefs'
local LrProgressScope = import 'LrProgressScope'
local LrTasks = import 'LrTasks'

local function loadFreshModule(fileName, moduleName)
    -- Lightroom's AgSandbox memoizes require() per _toolkit even across Reload Plug-in;
    -- dofile() loads fresh module code from _PLUGIN.path on every invocation without restarting LR.
    if _PLUGIN and _PLUGIN.path then
        local fullPath = LrPathUtils.child(_PLUGIN.path, fileName)
        if LrFileUtils.exists(fullPath) == "file" then
            return dofile(fullPath)
        end
    end
    return require(moduleName)
end

local BridgeUtils = loadFreshModule("BridgeUtils.lua", "BridgeUtils")
local RestoreDialog = loadFreshModule("RestoreDialog.lua", "RestoreDialog")

local WRITE_ACCESS_TIMEOUT = { timeout = 30 }

-- All IPTC / descriptive / location text fields supported by LrPhoto:setRawMetadata
local COPYABLE_TEXT_METADATA_KEYS = {
    "title",
    "caption",
    "headline",
    "creator",
    "copyright",
    "rightsUsageTerms",
    "copyrightInfoUrl",
    "creatorUrl",
    "location",
    "city",
    "stateProvince",
    "country",
    "isoCountryCode",
}

local ACCESSIBILITY_METADATA_KEYS = {
    "altTextAccessibility",
    "extDescrAccessibility",
}

-- Internal stack-management keywords that belong ONLY on superseded originals, never copied to restored outputs
local EXCLUDED_SOURCE_KEYWORDS = {
    ["_agvs_stacked_original"] = true,
    ["_agvs_restored"] = true,
}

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

local function snapshotSourceCatalogMetadata(sourcePhoto)
    local rawKeywords = sourcePhoto:getRawMetadata("keywords") or {}
    local cleanKeywords = {}
    for _, kw in ipairs(rawKeywords) do
        local okName, kwName = pcall(function() return kw:getName() end)
        local folded = (okName and type(kwName) == "string") and kwName:lower() or ""
        if not EXCLUDED_SOURCE_KEYWORDS[folded] then
            cleanKeywords[#cleanKeywords + 1] = kw
        end
    end

    local snap = {
        rating = sourcePhoto:getRawMetadata("rating"),
        pickStatus = sourcePhoto:getRawMetadata("pickStatus"),
        labelText = sourcePhoto:getFormattedMetadata("label") or "",
        gps = sourcePhoto:getRawMetadata("gps"),
        gpsAltitude = sourcePhoto:getRawMetadata("gpsAltitude"),
        keywords = cleanKeywords,
        textFields = {},
        accessibilityFields = {},
    }

    for _, key in ipairs(COPYABLE_TEXT_METADATA_KEYS) do
        local ok, val = pcall(function() return sourcePhoto:getFormattedMetadata(key) end)
        if ok and type(val) == "string" and val ~= "" then
            snap.textFields[key] = val
        end
    end

    for _, key in ipairs(ACCESSIBILITY_METADATA_KEYS) do
        local ok, val = pcall(function() return sourcePhoto:getRawMetadata(key) end)
        if ok and type(val) == "string" and val ~= "" then
            snap.accessibilityFields[key] = val
        end
    end

    return snap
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

local function resolveRootOriginalFilename(sourcePhoto)
    local okProp, existingOrig = pcall(function()
        return sourcePhoto:getPropertyForPlugin(_PLUGIN, "agvsOriginalFilename")
    end)
    if okProp and type(existingOrig) == "string" and existingOrig ~= "" then
        return existingOrig
    end

    local okPreserved, preserved = pcall(function()
        return sourcePhoto:getFormattedMetadata("preservedFileName")
    end)
    if okPreserved and type(preserved) == "string" and preserved ~= "" then
        return preserved
    end

    local okFile, curName = pcall(function()
        return sourcePhoto:getFormattedMetadata("fileName")
    end)
    if okFile and type(curName) == "string" and curName ~= "" then
        return curName
    end

    local rawPath = sourcePhoto:getRawMetadata("path") or ""
    return LrPathUtils.leafName(rawPath) or ""
end

local function importAndCatalogOutputs(catalog, sourcePhoto, outputPaths, options, activeCollectionEntries)
    local importedCount = 0
    local snap = options.copyMetadata and snapshotSourceCatalogMetadata(sourcePhoto) or nil
    local rootOriginalFilename = resolveRootOriginalFilename(sourcePhoto)
    local restoredTimestamp = os.date("%Y-%m-%d %H:%M:%S")

    catalog:withWriteAccessDo("AGVS Restore & Colorize", function()
        local trackingKw = catalog:createKeyword("_AGVS_Restored", {}, false, nil, true)
        local hiddenOrigKw = catalog:createKeyword("_AGVS_Stacked_Original", {}, false, nil, true)

        -- Always stack above the current top-of-stack photo so new attempts (-02, -03) land at Position #1
        local stackAnchor = sourcePhoto
        if options.stackAbove and sourcePhoto:getRawMetadata("isInStackInFolder") then
            stackAnchor = sourcePhoto:getRawMetadata("topOfStackInFolderContainingPhoto") or sourcePhoto
        end

        -- Iterate in reverse when multiple candidates exist so first candidate (idx == 1) lands at Position #1 (Top of Stack)
        for idx = #outputPaths, 1, -1 do
            local outPath = outputPaths[idx]
            local isPrimaryTop = (idx == 1)
            if LrFileUtils.exists(outPath) == "file" then
                local addedPhoto = catalog:findPhotoByPath(outPath)
                if not addedPhoto then
                    if options.stackAbove then
                        addedPhoto = catalog:addPhoto(outPath, stackAnchor, "above")
                        if addedPhoto then
                            stackAnchor = addedPhoto
                        end
                    else
                        addedPhoto = catalog:addPhoto(outPath)
                    end
                end

                if addedPhoto then
                    importedCount = importedCount + 1
                    if trackingKw then
                        addedPhoto:addKeyword(trackingKw)
                    end
                    if rootOriginalFilename ~= "" then
                        pcall(function()
                            addedPhoto:setPropertyForPlugin(_PLUGIN, "agvsOriginalFilename", rootOriginalFilename)
                        end)
                    end
                    pcall(function()
                        addedPhoto:setPropertyForPlugin(_PLUGIN, "agvsRestoredAt", restoredTimestamp)
                    end)

                    if options.copyMetadata and snap then
                        if snap.rating and snap.rating > 0 then
                            addedPhoto:setRawMetadata("rating", snap.rating)
                        end
                        if snap.pickStatus and snap.pickStatus ~= 0 then
                            pcall(function() addedPhoto:setRawMetadata("pickStatus", snap.pickStatus) end)
                        end

                        -- Copy real color/custom label ONLY if non-empty and not "gray"/"grey"/"stack"
                        local cleanLbl = snap.labelText
                        local lowerLbl = cleanLbl:lower()
                        if isPrimaryTop and cleanLbl ~= "" and lowerLbl ~= "gray" and lowerLbl ~= "grey" and lowerLbl ~= "stack" then
                            pcall(function() addedPhoto:setRawMetadata("label", cleanLbl) end)
                        else
                            pcall(function() addedPhoto:setRawMetadata("label", "") end)
                        end

                        -- Copy Caption, Title, Headline, Creator, Copyright, and IPTC Location
                        for key, val in pairs(snap.textFields) do
                            pcall(function() addedPhoto:setRawMetadata(key, val) end)
                        end
                        for key, val in pairs(snap.accessibilityFields) do
                            pcall(function() addedPhoto:setRawMetadata(key, val) end)
                        end

                        -- Copy catalog GPS & altitude (covers Map-module geotags not yet Cmd+S saved to disk)
                        if snap.gps and snap.gps.latitude and snap.gps.longitude then
                            pcall(function()
                                addedPhoto:setRawMetadata("gps", {
                                    latitude = snap.gps.latitude,
                                    longitude = snap.gps.longitude,
                                })
                            end)
                        end
                        if snap.gpsAltitude ~= nil then
                            pcall(function() addedPhoto:setRawMetadata("gpsAltitude", snap.gpsAltitude) end)
                        end

                        -- Copy all keywords (including Person / hierarchy tags)
                        for _, kw in ipairs(snap.keywords) do
                            addedPhoto:addKeyword(kw)
                        end

                        -- Add to active regular collections
                        for _, colEntry in ipairs(activeCollectionEntries) do
                            if sourcePhoto.localIdentifier and colEntry.memberIds[sourcePhoto.localIdentifier] then
                                colEntry.collection:addPhotos({ addedPhoto })
                            end
                        end
                    end

                    -- Smart-Folder stack visibility tagging:
                    -- Position #1 (_v1) is Top of Stack and must NEVER carry _AGVS_Stacked_Original;
                    -- secondary candidates (_v2, _v3) are underneath.
                    if options.stackAbove and options.hideOriginalInSmartFolders and not isPrimaryTop then
                        pcall(function() addedPhoto:setRawMetadata("label", "stack") end)
                        if hiddenOrigKw then addedPhoto:addKeyword(hiddenOrigKw) end
                        pcall(function() addedPhoto:setPropertyForPlugin(_PLUGIN, "agvsStackRole", "hidden") end)
                    else
                        if hiddenOrigKw then
                            pcall(function() addedPhoto:removeKeyword(hiddenOrigKw) end)
                        end
                        pcall(function() addedPhoto:setPropertyForPlugin(_PLUGIN, "agvsStackRole", "top") end)
                    end
                end
            end
        end

        -- Hide ALL underlying stack members (Position 2..N: original scan + older attempts) from Published Smart Folders
        if importedCount > 0 and options.stackAbove and options.hideOriginalInSmartFolders then
            local members = stackAnchor:getRawMetadata("stackInFolderMembers") or { sourcePhoto }
            for _, member in ipairs(members) do
                local pos = member:getRawMetadata("stackPositionInFolder") or 1
                if pos > 1 or member.localIdentifier == sourcePhoto.localIdentifier then
                    if member.localIdentifier ~= stackAnchor.localIdentifier then
                        local curLbl = (member:getFormattedMetadata("label") or ""):lower()
                        if curLbl == "" or curLbl == "gray" or curLbl == "grey" then
                            pcall(function() member:setRawMetadata("label", "stack") end)
                        end
                        if hiddenOrigKw then
                            member:addKeyword(hiddenOrigKw)
                        end
                        pcall(function() member:setPropertyForPlugin(_PLUGIN, "agvsStackRole", "hidden") end)
                    end
                end
            end
        end
    end, WRITE_ACCESS_TIMEOUT)

    return importedCount
end

local IMAGE_EXT_SET = {
    jpg = true,
    jpeg = true,
    tif = true,
    tiff = true,
    png = true,
    dng = true,
    psd = true,
    psb = true,
    webp = true,
    heic = true,
}

local function getFolderImageStems(folderPath, folderCache)
    if not folderPath or folderPath == "" then
        return {}
    end
    if folderCache[folderPath] then
        return folderCache[folderPath]
    end
    local stems = {}
    pcall(function()
        if LrFileUtils.exists(folderPath) == "directory" then
            for entryPath in LrFileUtils.files(folderPath) do
                local ext = (LrPathUtils.extension(entryPath) or ""):lower()
                if IMAGE_EXT_SET[ext] then
                    local leaf = LrPathUtils.leafName(entryPath) or ""
                    local stem = (LrPathUtils.removeExtension(leaf) or ""):lower()
                    if stem ~= "" then
                        stems[stem] = true
                    end
                end
            end
        end
    end)
    folderCache[folderPath] = stems
    return stems
end

local function isDerivativePhoto(photo, folderStems)
    local rawKws = photo:getRawMetadata("keywords") or {}
    for _, kw in ipairs(rawKws) do
        local okN, kwName = pcall(function() return kw:getName() end)
        local folded = (okN and type(kwName) == "string") and kwName:lower() or ""
        if folded == "_agvs_restored" or folded == "_agvs_stacked_original" then
            return true
        end
    end

    local lbl = (photo:getFormattedMetadata("label") or ""):lower()
    if lbl == "stack" then
        return true
    end

    local okOrigProp, origProp = pcall(function()
        return photo:getPropertyForPlugin(_PLUGIN, "agvsOriginalFilename")
    end)
    if okOrigProp and type(origProp) == "string" and origProp ~= "" then
        return true
    end

    local fileName = photo:getFormattedMetadata("fileName") or LrPathUtils.leafName(photo:getRawMetadata("path") or "") or ""
    local lowerFile = fileName:lower()
    local okPres, preserved = pcall(function()
        return photo:getFormattedMetadata("preservedFileName")
    end)
    if okPres and type(preserved) == "string" and preserved ~= "" and preserved:lower() ~= lowerFile then
        return true
    end

    local stem = (LrPathUtils.removeExtension(fileName) or ""):lower()
    if stem:match("%-edit$") or stem:match("%-edit%-%d+$") or stem:find("_agvs_", 1, true) or stem:match("_nb%d+_") then
        return true
    end

    local prefix = stem:match("^(.+)%-%d+$")
    if prefix and folderStems[prefix] then
        return true
    end

    return false
end

local function photoAlreadyHasProcessedClone(photo, folderCache)
    local rawPath = photo:getRawMetadata("path") or ""
    local folderPath = (rawPath ~= "") and LrPathUtils.parent(rawPath) or ""
    local folderStems = getFolderImageStems(folderPath, folderCache)

    if isDerivativePhoto(photo, folderStems) then
        return true
    end

    if photo:getRawMetadata("isInStackInFolder") then
        local members = photo:getRawMetadata("stackInFolderMembers") or {}
        for _, member in ipairs(members) do
            if isDerivativePhoto(member, folderStems) then
                return true
            end
        end
    end

    local fileName = photo:getFormattedMetadata("fileName") or LrPathUtils.leafName(rawPath) or ""
    local stem = (LrPathUtils.removeExtension(fileName) or ""):lower()
    if stem ~= "" then
        local seqPrefix = stem .. "-"
        local editExact = stem .. "-edit"
        for otherStem, _ in pairs(folderStems) do
            if otherStem == editExact then
                return true
            elseif otherStem:sub(1, #seqPrefix) == seqPrefix then
                local tail = otherStem:sub(#seqPrefix + 1)
                if tail:match("^%d+$") or tail:match("^edit%-%d+$") then
                    return true
                end
            end
        end
    end

    return false
end

local function partitionUnprocessedPhotos(photos)
    local folderCache = {}
    local unprocessed = {}
    local processedCount = 0
    local seenIds = {}

    for _, photo in ipairs(photos) do
        local id = photo and photo.localIdentifier
        if not id or not seenIds[id] then
            if id then
                seenIds[id] = true
            end
            if photoAlreadyHasProcessedClone(photo, folderCache) then
                processedCount = processedCount + 1
            else
                unprocessed[#unprocessed + 1] = photo
            end
        end
    end

    return unprocessed, processedCount
end

local function extractCleanKeywordSet(photo)
    local kwSet = {}
    local rawKws = photo:getRawMetadata("keywords") or {}
    for _, kw in ipairs(rawKws) do
        local okN, kwName = pcall(function() return kw:getName() end)
        local folded = (okN and type(kwName) == "string") and kwName:lower() or ""
        if folded ~= "" and not EXCLUDED_SOURCE_KEYWORDS[folded] then
            kwSet[folded] = true
        end
    end
    return kwSet
end

local function resolveUnderlyingOriginalScan(photo, folderCache)
    -- If user clicked a collapsed stack whose Position #1 is an already-restored derivative (-NN),
    -- automatically peel down to the raw archival scan at the bottom of the stack for clean re-restoration.
    local rawPath = photo:getRawMetadata("path") or ""
    local folderPath = (rawPath ~= "") and LrPathUtils.parent(rawPath) or ""
    local folderStems = getFolderImageStems(folderPath, folderCache)
    if not isDerivativePhoto(photo, folderStems) then
        return photo
    end
    if photo:getRawMetadata("isInStackInFolder") then
        local members = photo:getRawMetadata("stackInFolderMembers") or {}
        for idx = #members, 1, -1 do
            local candidate = members[idx]
            if candidate and not isDerivativePhoto(candidate, folderStems) then
                local candPath = candidate:getRawMetadata("path")
                if candPath and LrFileUtils.exists(candPath) == "file" then
                    return candidate
                end
            end
        end
    end
    return photo
end

local function getOrInitFolderContinuityPool(catalog, folderPath, continuityPools, folderCache)
    if continuityPools[folderPath] then
        return continuityPools[folderPath]
    end
    local pool = {
        kwFreq = {},
        anchors = {},
    }
    continuityPools[folderPath] = pool
    if not folderPath or folderPath == "" then
        return pool
    end

    local folderStems = getFolderImageStems(folderPath, folderCache)
    local okFolder, lrFolder = pcall(function() return catalog:getFolderByPath(folderPath) end)
    local folderPhotos = (okFolder and lrFolder) and (lrFolder:getPhotos(false) or {}) or {}

    for _, p in ipairs(folderPhotos) do
        local kwSet = extractCleanKeywordSet(p)
        local isDeriv = isDerivativePhoto(p, folderStems)
        if not isDeriv then
            for kwName, _ in pairs(kwSet) do
                pool.kwFreq[kwName] = (pool.kwFreq[kwName] or 0) + 1
            end
        else
            local inStack = p:getRawMetadata("isInStackInFolder")
            local pos = inStack and p:getRawMetadata("stackPositionInFolder") or 1
            local pPath = p:getRawMetadata("path")
            if pos == 1 and pPath and LrFileUtils.exists(pPath) == "file" then
                local rootFile = resolveRootOriginalFilename(p)
                local rootStem = (LrPathUtils.removeExtension(rootFile) or ""):lower()
                local derivStem = (LrPathUtils.removeExtension(LrPathUtils.leafName(pPath) or "") or ""):lower()
                if rootStem == "" or rootStem == derivStem then
                    rootStem = derivStem:match("^(.+)%-%d+$") or derivStem
                end
                pool.anchors[#pool.anchors + 1] = {
                    path = pPath,
                    rootStem = rootStem,
                    kwSet = kwSet,
                    order = #pool.anchors + 1,
                }
            end
        end
    end

    return pool
end

local function selectWardrobeReferencePaths(
    catalog,
    targetPhoto,
    folderPath,
    continuityPools,
    folderCache,
    explicitSelectedColorPaths
)
    local pool = getOrInitFolderContinuityPool(catalog, folderPath, continuityPools, folderCache)
    if #pool.anchors == 0 then
        return {}
    end

    local targetRootFile = resolveRootOriginalFilename(targetPhoto)
    local targetRootStem = (LrPathUtils.removeExtension(targetRootFile) or ""):lower()
    local targetKwSet = extractCleanKeywordSet(targetPhoto)

    local scored = {}
    for _, anchor in ipairs(pool.anchors) do
        -- Never reference targetPhoto's own earlier -NN derivative when re-running it
        if anchor.rootStem ~= targetRootStem and LrFileUtils.exists(anchor.path) == "file" then
            local score = 0.05 -- baseline same-folder lighting/foliage continuity
            if explicitSelectedColorPaths[anchor.path] then
                score = score + 1000.0
            end
            local sharedSpecificKw = false
            for kwName, _ in pairs(targetKwSet) do
                if anchor.kwSet[kwName] then
                    local freq = math.max(1, pool.kwFreq[kwName] or 1)
                    -- Inverse folder frequency: rare Person tags (e.g. Vika on 3/16 photos = 3.33)
                    -- outrank folder-wide event tags (e.g. School_39 on 16/16 photos = 0.62)
                    score = score + (10.0 / freq)
                    if freq <= 6 then
                        sharedSpecificKw = true
                    end
                end
            end
            scored[#scored + 1] = {
                path = anchor.path,
                rootStem = anchor.rootStem,
                score = score,
                sharedSpecificKw = sharedSpecificKw,
                order = anchor.order,
            }
        end
    end

    table.sort(scored, function(a, b)
        if math.abs(a.score - b.score) > 1e-6 then
            return a.score > b.score
        end
        return a.order > b.order
    end)

    local chosen = {}
    local seenRoots = {}
    local maxRefs = (#scored > 0 and (scored[1].sharedSpecificKw or scored[1].score >= 1000.0)) and 2 or 1
    for _, cand in ipairs(scored) do
        if not seenRoots[cand.rootStem] then
            seenRoots[cand.rootStem] = true
            chosen[#chosen + 1] = cand.path
            if #chosen >= maxRefs then
                break
            end
        end
    end
    return chosen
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
            "AGVS Restore CLI Not Found\n\n" ..
            "Run 'agvs-restore install-lr-plugin' once in your Antigravity Video Studio terminal, " ..
            "or verify the CLI path in File -> Plug-in Manager."
        )
        return
    end

    local unprocessedPhotos, alreadyProcessedCount = partitionUnprocessedPhotos(targetPhotos)
    local options = RestoreDialog.present(targetPhotos, {
        totalCount = #targetPhotos,
        unprocessedCount = #unprocessedPhotos,
        alreadyProcessedCount = alreadyProcessedCount,
    })
    if not options then
        return
    end

    if options.selectUnprocessedOnly then
        if #unprocessedPhotos == 0 then
            LrDialogs.message(
                "AGVS Select Unprocessed Originals",
                "Every selected photo already has a restored or Photoshop derivative.",
                "info"
            )
        else
            local okSel, selErr = pcall(function()
                catalog:setSelectedPhotos(unprocessedPhotos[1], unprocessedPhotos)
            end)
            if okSel then
                LrDialogs.message(
                    "AGVS Unprocessed Originals Selected",
                    string.format(
                        "Highlighted %d unprocessed original photo%s in Library Grid (skipped %d already-processed photo%s).",
                        #unprocessedPhotos,
                        (#unprocessedPhotos == 1) and "" or "s",
                        alreadyProcessedCount,
                        (alreadyProcessedCount == 1) and "" or "s"
                    ),
                    "info"
                )
            else
                LrDialogs.showError("Switch to Library Grid view ('G') first to highlight unprocessed photos.\n\n" .. tostring(selErr))
            end
        end
        return
    end

    local photosToProcess = options.skipAlreadyProcessed and unprocessedPhotos or targetPhotos
    if #photosToProcess == 0 then
        LrDialogs.message(
            "AGVS Restore & Colorize",
            string.format(
                "All %d selected photo%s already have a restored or Photoshop clone.\n\n" ..
                "Uncheck 'Skip photos that already have a restored or Photoshop clone' if you want to generate additional -NN versions.",
                #targetPhotos,
                (#targetPhotos == 1) and "" or "s"
            ),
            "info"
        )
        return
    end

    local prefs = LrPrefs.prefsForPlugin()
    local activeCollectionEntries = collectActiveRegularCollections(catalog)
    local total = #photosToProcess
    local restoredPhotos = 0
    local importedFiles = 0
    local errors = {}
    local folderCache = {}
    local continuityPools = {}

    -- Track any explicitly selected colorized derivatives (e.g. user selected 23-01 anchor + 21 target)
    local explicitSelectedColorPaths = {}
    for _, selPhoto in ipairs(targetPhotos) do
        local selPath = selPhoto:getRawMetadata("path") or ""
        local selFolder = (selPath ~= "") and LrPathUtils.parent(selPath) or ""
        if selPath ~= "" and isDerivativePhoto(selPhoto, getFolderImageStems(selFolder, folderCache)) then
            explicitSelectedColorPaths[selPath] = true
        end
    end

    local progressScope = LrProgressScope {
        title = "AGVS Archival Restore",
    }

    for i, selectedPhoto in ipairs(photosToProcess) do
        if progressScope:isCanceled() then
            break
        end

        local sourcePhoto = resolveUnderlyingOriginalScan(selectedPhoto, folderCache)
        local rawPath = sourcePhoto:getRawMetadata("path")
        local fileName = sourcePhoto:getFormattedMetadata("fileName") or LrPathUtils.leafName(rawPath or "") or tostring(i)
        progressScope:setCaption(string.format("AGVS Restore: Processing photo %d of %d (%s)...", i, total, fileName))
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
                    "--thinking-level", options.thinkingLevel or "minimal",
                    "--json",
                }
                if options.eraHint and options.eraHint ~= "" then
                    cliArgs[#cliArgs + 1] = "--era-hint"
                    cliArgs[#cliArgs + 1] = options.eraHint
                end
                if options.matchFolderWardrobe and (options.operation == "restore_and_colorize" or options.operation == "colorize_only") then
                    local refPaths = selectWardrobeReferencePaths(
                        catalog,
                        sourcePhoto,
                        sourceFolder,
                        continuityPools,
                        folderCache,
                        explicitSelectedColorPaths
                    )
                    for _, refPath in ipairs(refPaths) do
                        cliArgs[#cliArgs + 1] = "--reference-image"
                        cliArgs[#cliArgs + 1] = refPath
                    end
                end

                local payload, cliErr = BridgeUtils.runCliJson(cliArgs)
                if not payload or payload.status ~= "ok" or not payload.outputs or #payload.outputs == 0 then
                    local rawErr = tostring(cliErr or (payload and payload.error) or "No output generated")
                    local lowerErr = rawErr:lower()
                    if lowerErr:find("prohibited_content", 1, true) or lowerErr:find("image_safety", 1, true) then
                        errors[#errors + 1] = fileName ..
                            ": Blocked by Google Cloud safety filter (non-configurable cloud false positive on family nursing/infant nudity — existing local stack/PS copy preserved)."
                    else
                        errors[#errors + 1] = fileName .. ": " .. rawErr
                    end
                else
                    local okImport, countOrErr = LrTasks.pcall(function()
                        return importAndCatalogOutputs(catalog, sourcePhoto, payload.outputs, options, activeCollectionEntries)
                    end)
                    if okImport then
                        restoredPhotos = restoredPhotos + 1
                        importedFiles = importedFiles + (tonumber(countOrErr) or 0)
                        if options.matchFolderWardrobe and (options.operation == "restore_and_colorize" or options.operation == "colorize_only") then
                            local pool = getOrInitFolderContinuityPool(catalog, sourceFolder, continuityPools, folderCache)
                            local rootFile = resolveRootOriginalFilename(sourcePhoto)
                            local rootStem = (LrPathUtils.removeExtension(rootFile) or ""):lower()
                            pool.anchors[#pool.anchors + 1] = {
                                path = payload.outputs[1],
                                rootStem = rootStem,
                                kwSet = extractCleanKeywordSet(sourcePhoto),
                                order = #pool.anchors + 1,
                            }
                        end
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
        local joinedLower = prefs.lastRunError:lower()
        local footerTip = ""
        if joinedLower:find("gemini_api_key", 1, true) or joinedLower:find("unauthenticated", 1, true) or joinedLower:find("api key", 1, true) then
            footerTip = "\n\nTip: If GEMINI_API_KEY authentication failed, run 'agvs-restore store-key' once in Terminal."
        elseif joinedLower:find("safety filter", 1, true) or joinedLower:find("prohibited_content", 1, true) then
            footerTip = "\n\nNote: Cloud generative APIs enforce non-configurable blocks on infant/nursing skin. Existing local Photoshop copies on those stacks remain untouched."
        end
        LrDialogs.message(
            "AGVS Restore & Colorize Completed with Errors",
            summary .. "\n\n" .. table.concat(previewErrors, "\n") .. footerTip,
            "warning"
        )
    else
        prefs.lastRunError = ""
        LrDialogs.message("AGVS Restore & Colorize", summary, "info")
    end
end)

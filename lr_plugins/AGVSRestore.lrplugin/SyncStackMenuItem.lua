local LrApplication = import 'LrApplication'
local LrDialogs = import 'LrDialogs'
local LrTasks = import 'LrTasks'

local WRITE_ACCESS_TIMEOUT = { timeout = 30 }

LrTasks.startAsyncTask(function()
    local catalog = LrApplication.activeCatalog()
    local selected = catalog:getTargetPhotos() or {}
    if #selected == 0 then
        LrDialogs.message(
            "AGVS Sync Top-of-Stack",
            "Select photos (Cmd+A in your folder) to sync Top-of-Stack labels for Published Smart Folders.",
            "info"
        )
        return
    end

    -- Collect every stack member touched by the selection so partial stack selections sync cleanly
    local seen = {}
    local photosToSync = {}
    for _, photo in ipairs(selected) do
        if photo and photo.localIdentifier and not seen[photo.localIdentifier] then
            if photo:getRawMetadata("isInStackInFolder") then
                local members = photo:getRawMetadata("stackInFolderMembers") or { photo }
                for _, m in ipairs(members) do
                    if m and m.localIdentifier and not seen[m.localIdentifier] then
                        seen[m.localIdentifier] = true
                        photosToSync[#photosToSync + 1] = m
                    end
                end
            else
                seen[photo.localIdentifier] = true
                photosToSync[#photosToSync + 1] = photo
            end
        end
    end

    local topCount = 0
    local hiddenCount = 0
    local standaloneCount = 0
    local backfilledOrigCount = 0

    catalog:withWriteAccessDo("AGVS Sync Top-of-Stack for Smart Folders", function()
        local hiddenKw = catalog:createKeyword("_AGVS_Stacked_Original", {}, false, nil, true)

        for _, photo in ipairs(photosToSync) do
            local inStack = photo:getRawMetadata("isInStackInFolder")
            local pos = inStack and photo:getRawMetadata("stackPositionInFolder") or 1
            local curLabel = photo:getFormattedMetadata("label") or ""
            local lowerLabel = curLabel:lower()

            -- Backfill Original Source File on existing derivatives (e.g. 76xx-03-01.jpg -> 76xx-03.jpg)
            local okExisting, existingOrig = pcall(function()
                return photo:getPropertyForPlugin(_PLUGIN, "agvsOriginalFilename")
            end)
            if not (okExisting and type(existingOrig) == "string" and existingOrig ~= "") then
                local curFileName = photo:getFormattedMetadata("fileName") or ""
                local okPres, preserved = pcall(function()
                    return photo:getFormattedMetadata("preservedFileName")
                end)
                local inferredOrig = nil
                if okPres and type(preserved) == "string" and preserved ~= "" and preserved ~= curFileName then
                    inferredOrig = preserved
                elseif inStack and curFileName:match("^.+%-%d+%.[^.]+$") then
                    local members = photo:getRawMetadata("stackInFolderMembers") or {}
                    local bottom = members[#members]
                    local bottomName = bottom and bottom:getFormattedMetadata("fileName") or ""
                    if bottomName ~= "" and bottomName ~= curFileName then
                        inferredOrig = bottomName
                    end
                end
                if inferredOrig and inferredOrig ~= "" then
                    local okSet = pcall(function()
                        photo:setPropertyForPlugin(_PLUGIN, "agvsOriginalFilename", inferredOrig)
                    end)
                    if okSet then
                        backfilledOrigCount = backfilledOrigCount + 1
                    end
                end
            end

            if inStack and pos and pos > 1 then
                hiddenCount = hiddenCount + 1
                if curLabel == "" or lowerLabel == "gray" or lowerLabel == "grey" then
                    pcall(function() photo:setRawMetadata("label", "stack") end)
                end
                if hiddenKw then
                    photo:addKeyword(hiddenKw)
                end
                pcall(function() photo:setPropertyForPlugin(_PLUGIN, "agvsStackRole", "hidden") end)
            else
                if inStack then
                    topCount = topCount + 1
                else
                    standaloneCount = standaloneCount + 1
                end
                if lowerLabel == "stack" or lowerLabel == "gray" or lowerLabel == "grey" then
                    pcall(function() photo:setRawMetadata("label", "") end)
                end
                if hiddenKw then
                    pcall(function() photo:removeKeyword(hiddenKw) end)
                end
                pcall(function() photo:setPropertyForPlugin(_PLUGIN, "agvsStackRole", "top") end)
            end
        end
    end, WRITE_ACCESS_TIMEOUT)

    LrDialogs.message(
        "AGVS Sync Top-of-Stack Complete",
        string.format(
            "Synced %d photo(s):\n• %d Top-of-Stack active (Label cleared, AGVS Stack Role = Top)\n• %d Underlying stack members hidden (Label = \"stack\", AGVS Stack Role = Underneath)\n• %d Standalone unstacked photos\n• %d Original Source File metadata row(s) backfilled",
            #photosToSync,
            topCount,
            hiddenCount,
            standaloneCount,
            backfilledOrigCount
        ),
        "info"
    )
end)

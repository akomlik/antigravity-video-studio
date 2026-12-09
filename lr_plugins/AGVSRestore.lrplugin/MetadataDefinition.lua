return {
    schemaVersion = 1,
    updateFromEarlierSchemaVersion = function(catalog, previousSchemaVersion)
        -- Schema v1 initial definition
    end,
    metadataFieldsForPhotos = {
        {
            id = "agvsOriginalFilename",
            title = "Original Source File",
            dataType = "string",
            readOnly = true,
            searchable = true,
            browsable = true,
            version = 1,
        },
        {
            id = "agvsRestoredAt",
            title = "Restored Date/Time",
            dataType = "string",
            readOnly = true,
            searchable = true,
            browsable = true,
            version = 1,
        },
        {
            id = "agvsStackRole",
            title = "AGVS Stack Role",
            dataType = "enum",
            browsable = true,
            searchable = true,
            values = {
                { value = "top", title = "Top of Stack / Standalone" },
                { value = "hidden", title = "Underneath Stack (Hidden)" },
            },
            version = 1,
        },
    },
}

return {
    schemaVersion = 1,
    metadataFieldsForPhotos = {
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

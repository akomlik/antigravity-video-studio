return {
    LrSdkVersion = 8.0,
    LrSdkMinimumVersion = 6.0,

    LrToolkitIdentifier = "com.akomlik.agvs.nb3restore",
    LrPluginName = "AGVS Restore & Colorize",
    LrPluginInfoUrl = "https://github.com/akomlik/antigravity-video-studio",

    VERSION = { major = 3, minor = 1, revision = 0, build = 2 },

    LrPluginInfoProvider = "PluginInfoProvider.lua",
    LrMetadataProvider = "MetadataDefinition.lua",
    LrMetadataTagsetFactory = "Tagset.lua",

    LrExportMenuItems = {
        {
            title = "AGVS Restore & Colorize...",
            file = "RestoreMenuItem.lua",
            enabledWhen = "photosAvailable",
        },
        {
            title = "AGVS Sync Top-of-Stack for Smart Folders",
            file = "SyncStackMenuItem.lua",
            enabledWhen = "photosAvailable",
        },
    },
}

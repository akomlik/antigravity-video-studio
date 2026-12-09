return {
    LrSdkVersion = 8.0,
    LrSdkMinimumVersion = 6.0,

    LrToolkitIdentifier = "com.akomlik.agvs.nb3restore",
    LrPluginName = "AGVS Restore & Colorize (Nano Banana 3)",
    LrPluginInfoUrl = "https://github.com/akomlik/antigravity-video-studio",

    VERSION = { major = 3, minor = 0, revision = 1, build = 2 },

    LrPluginInfoProvider = "PluginInfoProvider.lua",
    LrMetadataProvider = "MetadataDefinition.lua",

    LrExportMenuItems = {
        {
            title = "AGVS Restore & Colorize (Nano Banana 3)...",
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

return {
    LrSdkVersion = 8.0,
    LrSdkMinimumVersion = 6.0,

    LrToolkitIdentifier = "com.akomlik.agvs.nb3restore",
    LrPluginName = "AGVS Restore & Colorize (Nano Banana 3)",
    LrPluginInfoUrl = "https://github.com/akomlik/antigravity-video-studio",

    VERSION = { major = 3, minor = 0, revision = 0, build = 1 },

    LrPluginInfoProvider = "PluginInfoProvider.lua",

    LrExportMenuItems = {
        {
            title = "AGVS Restore & Colorize (Nano Banana 3)...",
            file = "RestoreMenuItem.lua",
            enabledWhen = "photosAvailable",
        },
    },
}

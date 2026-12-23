// Every app command is listed here, so the capability files can grant each one to the window that needs it:
// the overlay window gets the overlay commands (and read-only access to the snapshot cache), the main window
// gets the snapshot commands. A command that is not listed would be callable from every window.
const COMMANDS: &[&str] = &[
    "download_snapshot_file",
    "snapshot_base_url",
    "snapshot_cache_read",
    "snapshot_cache_write",
    "snapshot_cache_remove",
    "snapshot_cache_list",
    "overlay_copy_item",
    "overlay_is_game_foreground",
    "overlay_cursor_position",
    "overlay_game_monitor_bounds",
    "overlay_set_escape_active",
    "overlay_show",
    "overlay_hide",
    "overlay_set_panel_rect",
    "overlay_hotkey_status",
    "verdict_wrong_log",
    "copy_debug_info",
    "settings_get",
    "settings_set",
    "overlay_settings",
    "stash_publish",
    "overlay_stash_list",
    "stash_apply_saved",
    "stash_copy_text",
];

fn main() {
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(tauri_build::AppManifest::new().commands(COMMANDS)),
    )
    .expect("failed to run the Tauri build script");
}

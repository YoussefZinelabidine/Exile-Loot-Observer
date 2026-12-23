// The overlay is Windows-only (Win32 hotkeys, clipboard, window handling).
#[cfg(windows)]
mod overlay;
mod settings;
mod snapshot_cache;
mod snapshot_download;
mod support;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_store::Builder::new().build())
        .plugin(tauri_plugin_opener::init())
        // Updates: the main window checks, the player clicks "Install and restart" (capabilities/default.json only).
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_process::init());

    #[cfg(windows)]
    let builder = builder
        .setup(|app| {
            overlay::setup(app);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            snapshot_download::download_snapshot_file,
            snapshot_download::snapshot_base_url,
            snapshot_cache::snapshot_cache_read,
            snapshot_cache::snapshot_cache_write,
            snapshot_cache::snapshot_cache_remove,
            snapshot_cache::snapshot_cache_list,
            overlay::overlay_copy_item,
            overlay::overlay_is_game_foreground,
            overlay::overlay_cursor_position,
            overlay::overlay_game_monitor_bounds,
            overlay::overlay_set_escape_active,
            overlay::overlay_show,
            overlay::overlay_hide,
            overlay::overlay_set_panel_rect,
            overlay::overlay_hotkey_status,
            overlay::settings_get,
            overlay::settings_set,
            overlay::overlay_settings,
            overlay::stash_publish,
            overlay::overlay_stash_list,
            overlay::stash_apply_saved,
            support::stash_copy_text,
            support::verdict_wrong_log,
            support::copy_debug_info
        ]);
    #[cfg(not(windows))]
    let builder = builder.invoke_handler(tauri::generate_handler![
        snapshot_download::download_snapshot_file,
        snapshot_download::snapshot_base_url,
        snapshot_cache::snapshot_cache_read,
        snapshot_cache::snapshot_cache_write,
        snapshot_cache::snapshot_cache_remove,
        snapshot_cache::snapshot_cache_list,
        support::verdict_wrong_log,
        support::copy_debug_info,
        support::stash_copy_text
    ]);

    builder
        .run(tauri::generate_context!())
        .expect("error while running ELO");
}

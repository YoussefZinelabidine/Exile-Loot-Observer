mod snapshot_cache;
mod snapshot_download;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_store::Builder::new().build())
        .invoke_handler(tauri::generate_handler![
            snapshot_download::download_snapshot_file,
            snapshot_download::snapshot_base_url,
            snapshot_cache::snapshot_cache_read,
            snapshot_cache::snapshot_cache_write,
            snapshot_cache::snapshot_cache_remove,
            snapshot_cache::snapshot_cache_list
        ])
        .run(tauri::generate_context!())
        .expect("error while running ELO");
}

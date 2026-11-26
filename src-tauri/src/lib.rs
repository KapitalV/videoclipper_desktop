//! ElectroShorts desktop bootstrap. Engine supervision and updates stay native.

mod engine;
mod updater;

pub(crate) use engine::{start_engine_after_failed_update, stop_engine_for_update};

use tauri::{Manager, RunEvent};

pub(crate) fn ensure_tls() {
    // reqwest and the updater share rustls/ring. Installing once is idempotent
    // across background engine checks and native updater commands.
    let _ = rustls::crypto::ring::default_provider().install_default();
}

pub fn run() {
    ensure_tls();
    tauri::Builder::default()
        // Register this first: a second launch exits before spawning an engine.
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.unminimize();
                let _ = window.show();
                let _ = window.set_focus();
            }
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(
            tauri_plugin_log::Builder::new()
                .level(log::LevelFilter::Info)
                // Dependencies and raw child stdout can contain credentials.
                .filter(|metadata| metadata.target().starts_with("electroshorts_lib"))
                .targets([tauri_plugin_log::Target::new(
                    tauri_plugin_log::TargetKind::LogDir {
                        file_name: Some("desktop".into()),
                    },
                )])
                .max_file_size(2_000_000)
                .rotation_strategy(tauri_plugin_log::RotationStrategy::KeepSome(3))
                .build(),
        )
        .manage(engine::EngineState::default())
        .manage(updater::UpdateState::default())
        .invoke_handler(tauri::generate_handler![
            engine::get_backend_port,
            engine::get_backend_connection,
            engine::get_engine_status,
            engine::restart_engine,
            updater::check_update,
            updater::install_update
        ])
        .setup(|app| {
            log::info!("APP_START");
            log::info!("APP_VERSION version={}", app.package_info().version);
            updater::record_previous_install(app.handle());
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                // State retains failures for late webview subscriptions.
                let _ = engine::spawn_engine(&handle);
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building ElectroShorts")
        .run(|app_handle, event| match event {
            RunEvent::ExitRequested { .. } => engine::shutdown_engine(app_handle),
            RunEvent::Exit => {
                engine::shutdown_engine(app_handle);
                log::info!("APP_SHUTDOWN");
            }
            _ => {}
        });
}

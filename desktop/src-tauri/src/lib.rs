pub mod monitor;
pub mod settings;

use monitor::{ServiceState, SnapshotPayload};
use serde_json::Value;
use settings::{AppSettings, SaveSettingsInput, SettingsView};
use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use tauri::{
    image::Image,
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    webview::{NewWindowResponse, WebviewWindowBuilder},
    AppHandle, Emitter, Manager, State, WindowEvent,
};
use tokio::sync::Notify;
use url::Url;

const TRAY_UNKNOWN_ICON: &[u8] = include_bytes!("../icons/tray-unknown.png");

pub struct AppState {
    pub config_path: PathBuf,
    pub settings: Mutex<AppSettings>,
    pub snapshot: Mutex<SnapshotPayload>,
    pub prev_services: Mutex<Option<BTreeMap<String, ServiceState>>>,
    pub poll_lock: tokio::sync::Mutex<()>,
    pub refresh_notify: Arc<Notify>,
}

impl AppState {
    pub fn new(config_path: PathBuf, initial_settings: AppSettings) -> Self {
        let configured = !initial_settings.data_url.is_empty();
        Self {
            config_path,
            settings: Mutex::new(initial_settings),
            snapshot: Mutex::new(SnapshotPayload {
                configured,
                data: None,
                error: None,
            }),
            prev_services: Mutex::new(None),
            poll_lock: tokio::sync::Mutex::new(()),
            refresh_notify: Arc::new(Notify::new()),
        }
    }

    pub fn settings_snapshot(&self) -> AppSettings {
        self.settings.lock().expect("settings lock").clone()
    }

    pub fn set_snapshot(
        &self,
        payload: SnapshotPayload,
        next_services: Option<BTreeMap<String, ServiceState>>,
    ) {
        *self.snapshot.lock().expect("snapshot lock") = payload;
        *self.prev_services.lock().expect("prev_services lock") = next_services;
    }

    pub fn set_error_keeping_data(&self, error: String) -> SnapshotPayload {
        let mut snap = self.snapshot.lock().expect("snapshot lock");
        snap.configured = !self.settings_snapshot().data_url.is_empty();
        snap.error = Some(error);
        snap.clone()
    }
}

fn show_main_window(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
    }
}

#[tauri::command]
fn get_snapshot(state: State<'_, AppState>) -> SnapshotPayload {
    state.snapshot.lock().expect("snapshot lock").clone()
}

#[tauri::command]
async fn refresh_now(app: AppHandle) -> SnapshotPayload {
    monitor::poll_once(&app).await
}

#[tauri::command]
fn get_settings(state: State<'_, AppState>) -> SettingsView {
    let settings = state.settings.lock().expect("settings lock");
    SettingsView::from(&*settings)
}

#[tauri::command]
async fn save_settings(
    app: AppHandle,
    state: State<'_, AppState>,
    input: SaveSettingsInput,
) -> Result<SettingsView, String> {
    let (updated, url_changed, config_path) = {
        let current = state.settings.lock().expect("settings lock");
        let next = settings::apply_input(&current, input)?;
        let changed = next.data_url != current.data_url;
        (next, changed, state.config_path.clone())
    };

    settings::save_to_disk(&config_path, &updated)?;

    {
        let mut current = state.settings.lock().expect("settings lock");
        *current = updated.clone();
    }

    if url_changed {
        let payload = SnapshotPayload {
            configured: !updated.data_url.is_empty(),
            data: None,
            error: None,
        };
        state.set_snapshot(payload, None);
    }

    state.refresh_notify.notify_one();
    Ok(SettingsView::from(&updated))
}

#[tauri::command]
fn check_insecure_auth(state: State<'_, AppState>, input: SaveSettingsInput) -> bool {
    let current = state.settings.lock().expect("settings lock");
    settings::apply_input(&current, input)
        .map(|candidate| settings::basic_auth_over_insecure_http(&candidate))
        .unwrap_or(false)
}

#[tauri::command]
async fn test_connection(
    state: State<'_, AppState>,
    input: SaveSettingsInput,
) -> Result<String, String> {
    let candidate = {
        let current = state.settings.lock().expect("settings lock");
        settings::apply_input(&current, input)?
    };
    if candidate.data_url.is_empty() {
        return Err("Enter a data.json URL first.".to_string());
    }

    let data = monitor::fetch_data_json(&candidate).await?;
    let host = data
        .get("host")
        .and_then(|h| h.get("hostname"))
        .and_then(Value::as_str)
        .unwrap_or("unknown host");
    let url_count = data
        .get("services")
        .and_then(|s| s.get("urls"))
        .and_then(Value::as_array)
        .map(|a| a.len())
        .unwrap_or(0);
    let ct_count = data
        .get("services")
        .and_then(|s| s.get("containers"))
        .and_then(Value::as_array)
        .map(|a| a.len())
        .unwrap_or(0);

    Ok(format!(
        "OK — {host} ({url_count} URLs, {ct_count} containers)"
    ))
}

pub fn is_allowed_webview_url(url: &Url) -> bool {
    match url.scheme() {
        "tauri" => true,
        "http" | "https" => url.host_str() == Some("tauri.localhost") && url.port().is_none(),
        _ => false,
    }
}

fn open_in_default_browser(url: &str) -> Result<(), String> {
    #[cfg(target_os = "windows")]
    {
        std::process::Command::new("rundll32")
            .args(["url.dll,FileProtocolHandler", url])
            .spawn()
            .map_err(|e| format!("Failed to open browser: {e}"))?;
        return Ok(());
    }
    #[cfg(target_os = "macos")]
    {
        std::process::Command::new("open")
            .arg(url)
            .spawn()
            .map_err(|e| format!("Failed to open browser: {e}"))?;
        return Ok(());
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        std::process::Command::new("xdg-open")
            .arg(url)
            .spawn()
            .map_err(|e| format!("Failed to open browser: {e}"))?;
        return Ok(());
    }
}

#[tauri::command]
fn open_external_url(url: String) -> Result<(), String> {
    let validated = settings::validate_external_url(&url)?;
    open_in_default_browser(&validated)
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .setup(|app| {
            let config_dir = app.path().app_config_dir()?;
            let config_path = settings::settings_file_path(&config_dir);
            let initial = settings::load_from_disk(&config_path);
            app.manage(AppState::new(config_path, initial));

            if let Some(win_cfg) = app.config().app.windows.first() {
                WebviewWindowBuilder::from_config(app, win_cfg)?
                    .on_navigation(|url| is_allowed_webview_url(url))
                    .on_new_window(|_url, _features| NewWindowResponse::Deny)
                    .build()?;
            }

            let show_item = MenuItem::with_id(app, "show", "Show Homelab Hub", true, None::<&str>)?;
            let refresh_item = MenuItem::with_id(app, "refresh", "Refresh Now", true, None::<&str>)?;
            let settings_item =
                MenuItem::with_id(app, "settings", "Settings...", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
            let menu = Menu::with_items(
                app,
                &[&show_item, &refresh_item, &settings_item, &quit_item],
            )?;

            let tray_icon = Image::from_bytes(TRAY_UNKNOWN_ICON)?;
            let _tray = TrayIconBuilder::with_id("main-tray")
                .icon(tray_icon)
                .tooltip("Homelab Hub — Starting...")
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "show" => show_main_window(app),
                    "refresh" => {
                        let handle = app.clone();
                        tauri::async_runtime::spawn(async move {
                            let _ = monitor::poll_once(&handle).await;
                        });
                    }
                    "settings" => {
                        show_main_window(app);
                        let _ = app.emit("hub://open-settings", ());
                    }
                    "quit" => app.exit(0),
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        show_main_window(tray.app_handle());
                    }
                })
                .build(app)?;

            let handle = app.handle().clone();
            tauri::async_runtime::spawn(monitor::run_loop(handle));
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                let close_to_tray = window
                    .app_handle()
                    .try_state::<AppState>()
                    .map(|s| s.settings_snapshot().close_to_tray)
                    .unwrap_or(false);
                if close_to_tray {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            get_snapshot,
            refresh_now,
            get_settings,
            save_settings,
            test_connection,
            check_insecure_auth,
            open_external_url,
        ])
        .run(tauri::generate_context!())
        .expect("error while running Homelab Hub desktop");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn confines_webview_navigation_to_tauri_origin() {
        assert!(is_allowed_webview_url(&Url::parse("tauri://localhost/index.html").unwrap()));
        assert!(is_allowed_webview_url(&Url::parse("http://tauri.localhost/#/services").unwrap()));
        assert!(is_allowed_webview_url(&Url::parse("https://tauri.localhost/index.html").unwrap()));
        assert!(!is_allowed_webview_url(&Url::parse("http://tauri.localhost:8080/").unwrap()));
        assert!(!is_allowed_webview_url(&Url::parse("https://tauri.localhost:8443/").unwrap()));
        assert!(!is_allowed_webview_url(&Url::parse("https://example.com").unwrap()));
        assert!(!is_allowed_webview_url(&Url::parse("http://127.0.0.1:8080/").unwrap()));
        assert!(!is_allowed_webview_url(&Url::parse("file:///etc/passwd").unwrap()));
    }
}

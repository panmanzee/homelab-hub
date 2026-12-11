use serde::{Deserialize, Serialize};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use url::Url;

pub const DEFAULT_POLL_INTERVAL_S: u64 = 60;
pub const MIN_POLL_INTERVAL_S: u64 = 10;
pub const MAX_POLL_INTERVAL_S: u64 = 3600;
const KEYRING_SERVICE: &str = "io.homelabhub.desktop";
const KEYRING_ACCOUNT: &str = "basic-auth-password";

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(default)]
pub struct AppSettings {
    pub data_url: String,
    pub username: String,
    #[serde(default, skip_serializing)]
    pub password: String,
    pub poll_interval_s: u64,
    pub notify_on_down: bool,
    pub close_to_tray: bool,
    pub accept_invalid_certs: bool,
}

impl Default for AppSettings {
    fn default() -> Self {
        Self {
            data_url: String::new(),
            username: String::new(),
            password: String::new(),
            poll_interval_s: DEFAULT_POLL_INTERVAL_S,
            notify_on_down: true,
            close_to_tray: true,
            accept_invalid_certs: false,
        }
    }
}

/// Safe projection returned to the WebView (never exposes the saved password).
#[derive(Debug, Clone, Serialize)]
pub struct SettingsView {
    pub data_url: String,
    pub username: String,
    pub has_password: bool,
    pub poll_interval_s: u64,
    pub notify_on_down: bool,
    pub close_to_tray: bool,
    pub accept_invalid_certs: bool,
}

impl From<&AppSettings> for SettingsView {
    fn from(s: &AppSettings) -> Self {
        Self {
            data_url: s.data_url.clone(),
            username: s.username.clone(),
            has_password: !s.password.is_empty(),
            poll_interval_s: clamp_poll_interval(s.poll_interval_s),
            notify_on_down: s.notify_on_down,
            close_to_tray: s.close_to_tray,
            accept_invalid_certs: s.accept_invalid_certs,
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
pub struct SaveSettingsInput {
    pub data_url: String,
    pub username: String,
    #[serde(default)]
    pub new_password: String,
    #[serde(default)]
    pub clear_password: bool,
    pub poll_interval_s: u64,
    pub notify_on_down: bool,
    pub close_to_tray: bool,
    pub accept_invalid_certs: bool,
}

pub fn clamp_poll_interval(seconds: u64) -> u64 {
    seconds.clamp(MIN_POLL_INTERVAL_S, MAX_POLL_INTERVAL_S)
}

/// Validates and normalizes the configured `data.json` URL.
/// Allows empty string (unconfigured) or `http://` / `https://` URLs without embedded userinfo.
pub fn validate_data_url(raw: &str) -> Result<String, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Ok(String::new());
    }
    let parsed = Url::parse(trimmed).map_err(|e| format!("Invalid URL: {e}"))?;
    match parsed.scheme() {
        "http" | "https" => {}
        other => {
            return Err(format!(
                "Unsupported URL scheme '{other}'. Only http:// and https:// are allowed."
            ));
        }
    }
    if !parsed.has_host() {
        return Err("URL must include a hostname or IP address.".to_string());
    }
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err(
            "Do not embed credentials in the URL; use the Basic Auth fields instead.".to_string(),
        );
    }
    Ok(parsed.to_string())
}

/// True when Basic Auth credentials would be sent over plain `http://` to a non-loopback host.
pub fn basic_auth_over_insecure_http(settings: &AppSettings) -> bool {
    if settings.username.is_empty() && settings.password.is_empty() {
        return false;
    }
    let Ok(url) = Url::parse(settings.data_url.trim()) else {
        return false;
    };
    if url.scheme() != "http" {
        return false;
    }
    match url.host() {
        Some(url::Host::Domain(d)) => !d.eq_ignore_ascii_case("localhost"),
        Some(url::Host::Ipv4(ip)) => !ip.is_loopback(),
        Some(url::Host::Ipv6(ip)) => !ip.is_loopback(),
        None => false,
    }
}

pub fn validate_external_url(raw: &str) -> Result<String, String> {
    let validated = validate_data_url(raw)?;
    if validated.is_empty() {
        return Err("External URL must not be empty.".to_string());
    }
    Ok(validated)
}

pub fn same_origin(a: &str, b: &str) -> bool {
    let Ok(ua) = Url::parse(a.trim()) else {
        return false;
    };
    let Ok(ub) = Url::parse(b.trim()) else {
        return false;
    };
    ua.origin() == ub.origin()
}

pub fn apply_input(current: &AppSettings, input: SaveSettingsInput) -> Result<AppSettings, String> {
    let data_url = validate_data_url(&input.data_url)?;
    let origin_changed = !same_origin(&current.data_url, &data_url);
    let password = if input.clear_password {
        String::new()
    } else if !input.new_password.is_empty() {
        input.new_password
    } else if origin_changed {
        String::new()
    } else {
        current.password.clone()
    };

    Ok(AppSettings {
        data_url,
        username: input.username.trim().to_string(),
        password,
        poll_interval_s: clamp_poll_interval(input.poll_interval_s),
        notify_on_down: input.notify_on_down,
        close_to_tray: input.close_to_tray,
        accept_invalid_certs: input.accept_invalid_certs,
    })
}

pub fn settings_file_path(config_dir: &Path) -> PathBuf {
    config_dir.join("settings.json")
}

fn load_password_from_keyring() -> Result<Option<String>, String> {
    let entry = keyring::Entry::new(KEYRING_SERVICE, KEYRING_ACCOUNT)
        .map_err(|e| format!("Keyring init failed: {e}"))?;
    match entry.get_password() {
        Ok(pw) => Ok(Some(pw)),
        Err(keyring::Error::NoEntry) => Ok(None),
        Err(e) => Err(format!("Keyring read failed: {e}")),
    }
}

fn store_password_in_keyring(password: &str) -> Result<(), String> {
    let entry = keyring::Entry::new(KEYRING_SERVICE, KEYRING_ACCOUNT)
        .map_err(|e| format!("Keyring init failed: {e}"))?;
    if password.is_empty() {
        match entry.delete_credential() {
            Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
            Err(e) => Err(format!(
                "Failed to clear password from OS credential store: {e}"
            )),
        }
    } else {
        entry
            .set_password(password)
            .map_err(|e| format!("Failed to store password in OS credential store: {e}"))
    }
}

fn write_settings_json(path: &Path, settings: &AppSettings) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("Failed to create settings directory: {e}"))?;
    }
    let json = serde_json::to_vec_pretty(settings)
        .map_err(|e| format!("Failed to serialize settings: {e}"))?;
    let tmp_path = path.with_extension("json.tmp");
    let _ = fs::remove_file(&tmp_path);

    let mut opts = fs::OpenOptions::new();
    opts.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(0o600);
    }

    let mut file = opts
        .open(&tmp_path)
        .map_err(|e| format!("Failed to write settings file: {e}"))?;
    file.write_all(&json)
        .map_err(|e| format!("Failed to write settings file: {e}"))?;
    file.sync_all()
        .map_err(|e| format!("Failed to flush settings file: {e}"))?;
    drop(file);

    fs::rename(&tmp_path, path).map_err(|e| {
        let _ = fs::remove_file(&tmp_path);
        format!("Failed to finalize settings file: {e}")
    })?;
    Ok(())
}

pub fn load_from_disk(path: &Path) -> AppSettings {
    let mut parsed = match fs::read(path)
        .ok()
        .and_then(|bytes| serde_json::from_slice::<AppSettings>(&bytes).ok())
    {
        Some(s) => s,
        None => AppSettings::default(),
    };
    parsed.poll_interval_s = clamp_poll_interval(parsed.poll_interval_s);
    if validate_data_url(&parsed.data_url).is_err() {
        parsed.data_url.clear();
    }

    match load_password_from_keyring() {
        Ok(Some(pw)) => {
            parsed.password = pw;
        }
        Ok(None) => {
            // Migrate any legacy plaintext password from older settings.json into OS keyring.
            if !parsed.password.is_empty() && store_password_in_keyring(&parsed.password).is_ok() {
                let _ = write_settings_json(path, &parsed);
            }
        }
        Err(_) => {}
    }
    parsed
}

pub fn save_to_disk(path: &Path, settings: &AppSettings) -> Result<(), String> {
    store_password_in_keyring(&settings.password)?;
    write_settings_json(path, settings)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_http_and_https_urls() {
        assert_eq!(validate_data_url("  ").unwrap(), "");
        assert_eq!(
            validate_data_url("https://pve1.example.lan:8080/data.json").unwrap(),
            "https://pve1.example.lan:8080/data.json"
        );
        assert_eq!(
            validate_data_url("http://192.0.2.10:8080/data.json").unwrap(),
            "http://192.0.2.10:8080/data.json"
        );
    }

    #[test]
    fn detects_basic_auth_over_plain_http() {
        let with = |url: &str, user: &str, pass: &str| AppSettings {
            data_url: url.to_string(),
            username: user.to_string(),
            password: pass.to_string(),
            ..AppSettings::default()
        };
        assert!(basic_auth_over_insecure_http(&with(
            "http://192.0.2.5:8080/data.json",
            "viewer",
            "pw"
        )));
        assert!(basic_auth_over_insecure_http(&with(
            "http://hub.example.lan/data.json",
            "viewer",
            ""
        )));
        assert!(!basic_auth_over_insecure_http(&with(
            "https://hub.example.lan/data.json",
            "viewer",
            "pw"
        )));
        assert!(!basic_auth_over_insecure_http(&with(
            "http://127.0.0.1:8080/data.json",
            "viewer",
            "pw"
        )));
        assert!(!basic_auth_over_insecure_http(&with(
            "http://localhost:8080/data.json",
            "viewer",
            "pw"
        )));
        assert!(!basic_auth_over_insecure_http(&with(
            "http://[::1]:8080/data.json",
            "viewer",
            "pw"
        )));
        assert!(!basic_auth_over_insecure_http(&with(
            "http://192.0.2.5:8080/data.json",
            "",
            ""
        )));
    }

    #[test]
    fn rejects_unsafe_urls_and_embedded_userinfo() {
        assert!(validate_data_url("file:///etc/passwd").is_err());
        assert!(validate_data_url("javascript:alert(1)").is_err());
        assert!(validate_data_url("https://user:pass@pve1.example.lan/data.json").is_err());
    }

    #[test]
    fn preserves_or_clears_password_properly() {
        let base = AppSettings {
            data_url: "https://pve1.example.lan/data.json".to_string(),
            username: "viewer".to_string(),
            password: "initial-password".to_string(),
            ..AppSettings::default()
        };

        let kept = apply_input(
            &base,
            SaveSettingsInput {
                data_url: "https://pve1.example.lan/data.json".to_string(),
                username: "viewer".to_string(),
                new_password: String::new(),
                clear_password: false,
                poll_interval_s: 30,
                notify_on_down: true,
                close_to_tray: true,
                accept_invalid_certs: false,
            },
        )
        .unwrap();
        assert_eq!(kept.password, "initial-password");
        assert!(SettingsView::from(&kept).has_password);

        let cleared = apply_input(
            &kept,
            SaveSettingsInput {
                data_url: "https://pve1.example.lan/data.json".to_string(),
                username: "viewer".to_string(),
                new_password: "ignored".to_string(),
                clear_password: true,
                poll_interval_s: 30,
                notify_on_down: true,
                close_to_tray: true,
                accept_invalid_certs: false,
            },
        )
        .unwrap();
        assert!(cleared.password.is_empty());
        assert!(!SettingsView::from(&cleared).has_password);
    }

    #[test]
    fn clears_password_when_data_url_origin_changes_without_new_password() {
        let base = AppSettings {
            data_url: "https://pve1.example.lan:8080/data.json".to_string(),
            username: "viewer".to_string(),
            password: "initial-password".to_string(),
            ..AppSettings::default()
        };

        // Same origin (path change only) preserves saved password
        let same_orig = apply_input(
            &base,
            SaveSettingsInput {
                data_url: "https://pve1.example.lan:8080/v2/data.json".to_string(),
                username: "viewer".to_string(),
                new_password: String::new(),
                clear_password: false,
                poll_interval_s: 60,
                notify_on_down: true,
                close_to_tray: true,
                accept_invalid_certs: false,
            },
        )
        .unwrap();
        assert_eq!(same_orig.password, "initial-password");

        // Host change clears saved password when new_password is empty
        let diff_host = apply_input(
            &base,
            SaveSettingsInput {
                data_url: "https://other.example.lan:8080/data.json".to_string(),
                username: "viewer".to_string(),
                new_password: String::new(),
                clear_password: false,
                poll_interval_s: 60,
                notify_on_down: true,
                close_to_tray: true,
                accept_invalid_certs: false,
            },
        )
        .unwrap();
        assert!(diff_host.password.is_empty());

        // Scheme change clears saved password when new_password is empty
        let diff_scheme = apply_input(
            &base,
            SaveSettingsInput {
                data_url: "http://pve1.example.lan:8080/data.json".to_string(),
                username: "viewer".to_string(),
                new_password: String::new(),
                clear_password: false,
                poll_interval_s: 60,
                notify_on_down: true,
                close_to_tray: true,
                accept_invalid_certs: false,
            },
        )
        .unwrap();
        assert!(diff_scheme.password.is_empty());

        // Port change clears saved password when new_password is empty
        let diff_port = apply_input(
            &base,
            SaveSettingsInput {
                data_url: "https://pve1.example.lan:9090/data.json".to_string(),
                username: "viewer".to_string(),
                new_password: String::new(),
                clear_password: false,
                poll_interval_s: 60,
                notify_on_down: true,
                close_to_tray: true,
                accept_invalid_certs: false,
            },
        )
        .unwrap();
        assert!(diff_port.password.is_empty());

        // Explicit new_password is accepted even when origin changes
        let diff_with_new = apply_input(
            &base,
            SaveSettingsInput {
                data_url: "https://other.example.lan:8080/data.json".to_string(),
                username: "viewer".to_string(),
                new_password: "new-host-password".to_string(),
                clear_password: false,
                poll_interval_s: 60,
                notify_on_down: true,
                close_to_tray: true,
                accept_invalid_certs: false,
            },
        )
        .unwrap();
        assert_eq!(diff_with_new.password, "new-host-password");
    }

    #[test]
    #[ignore = "needs a real OS credential store (CI runners have none); run with --ignored"]
    fn stores_password_in_keyring_not_settings_json() {
        let unique = format!(
            "homelab-hub-settings-test-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        );
        let dir = std::env::temp_dir().join(unique);
        let path = settings_file_path(&dir);

        let s = AppSettings {
            data_url: "https://pve1.example.lan:8080/data.json".to_string(),
            username: "viewer".to_string(),
            password: "super-secret-keyring-pw".to_string(),
            ..AppSettings::default()
        };
        save_to_disk(&path, &s).unwrap();

        let raw = fs::read_to_string(&path).unwrap();
        assert!(!raw.contains("super-secret-keyring-pw"));
        assert!(!raw.contains("\"password\""));

        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(&path).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600);
        }

        let loaded = load_from_disk(&path);
        assert_eq!(loaded.password, "super-secret-keyring-pw");

        let cleared = AppSettings {
            password: String::new(),
            ..s
        };
        save_to_disk(&path, &cleared).unwrap();
        let reloaded = load_from_disk(&path);
        assert!(reloaded.password.is_empty());

        let _ = fs::remove_dir_all(&dir);
    }
}

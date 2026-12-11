use crate::settings::AppSettings;
use crate::AppState;
use serde::Serialize;
use serde_json::Value;
use std::collections::BTreeMap;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tauri::{image::Image, AppHandle, Emitter, Manager};
use tauri_plugin_notification::NotificationExt;

const MAX_RESPONSE_BYTES: usize = 4 * 1024 * 1024;
const DEFAULT_STALE_AFTER_S: i64 = 900;

const ICON_GOOD: &[u8] = include_bytes!("../icons/tray-good.png");
const ICON_WARN: &[u8] = include_bytes!("../icons/tray-warn.png");
const ICON_BAD: &[u8] = include_bytes!("../icons/tray-bad.png");
const ICON_UNKNOWN: &[u8] = include_bytes!("../icons/tray-unknown.png");

#[derive(Debug, Clone, Serialize)]
pub struct SnapshotPayload {
    pub configured: bool,
    pub data: Option<Value>,
    pub error: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ServiceState {
    pub label: String,
    pub up: bool,
    pub detail: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrayStatus {
    Good,
    Warn,
    Bad,
    Unknown,
}

pub fn now_unix_secs() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = y - if m <= 2 { 1 } else { 0 };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let doy = (153 * (m + if m > 2 { -3 } else { 9 }) + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

/// Parses an RFC3339 timestamp (`YYYY-MM-DDTHH:MM:SS[.fff](Z|+HH:MM|-HH:MM)`) into Unix seconds.
pub fn parse_rfc3339_unix_secs(raw: &str) -> Option<i64> {
    let s = raw.trim();
    if !s.is_ascii() || s.len() < 20 {
        return None;
    }
    let bytes = s.as_bytes();
    if bytes[4] != b'-' || bytes[7] != b'-' || (bytes[10] != b'T' && bytes[10] != b't')
        || bytes[13] != b':' || bytes[16] != b':'
    {
        return None;
    }
    let year: i64 = s[0..4].parse().ok()?;
    let month: i64 = s[5..7].parse().ok()?;
    let day: i64 = s[8..10].parse().ok()?;
    let hour: i64 = s[11..13].parse().ok()?;
    let min: i64 = s[14..16].parse().ok()?;
    let sec: i64 = s[17..19].parse().ok()?;
    if !(1..=12).contains(&month)
        || !(1..=31).contains(&day)
        || !(0..=23).contains(&hour)
        || !(0..=59).contains(&min)
        || !(0..=60).contains(&sec)
    {
        return None;
    }

    let mut rest = &s[19..];
    if rest.starts_with('.') {
        let frac_end = rest[1..]
            .find(|c: char| !c.is_ascii_digit())
            .map(|i| i + 1)
            .unwrap_or(rest.len());
        if frac_end <= 1 {
            return None;
        }
        rest = &rest[frac_end..];
    }

    let offset_secs: i64 = if rest.eq_ignore_ascii_case("Z") {
        0
    } else if (rest.starts_with('+') || rest.starts_with('-')) && rest.len() == 6 && &rest[3..4] == ":" {
        let sign = if rest.starts_with('+') { 1 } else { -1 };
        let oh: i64 = rest[1..3].parse().ok()?;
        let om: i64 = rest[4..6].parse().ok()?;
        if !(0..=23).contains(&oh) || !(0..=59).contains(&om) {
            return None;
        }
        sign * (oh * 3600 + om * 60)
    } else {
        return None;
    };

    let days = days_from_civil(year, month, day);
    Some(days * 86400 + hour * 3600 + min * 60 + sec - offset_secs)
}

fn is_container_up(c: &Value) -> bool {
    let state = c.get("state").and_then(Value::as_str).unwrap_or("");
    let health = c.get("health").and_then(Value::as_str);
    state == "running" && health != Some("unhealthy")
}

pub fn extract_service_states(data: &Value) -> BTreeMap<String, ServiceState> {
    let mut map = BTreeMap::new();

    if let Some(urls) = data
        .get("services")
        .and_then(|s| s.get("urls"))
        .and_then(Value::as_array)
    {
        for item in urls {
            let name = item
                .get("name")
                .and_then(Value::as_str)
                .or_else(|| item.get("url").and_then(Value::as_str))
                .unwrap_or("service");
            let up = item.get("ok").and_then(Value::as_bool).unwrap_or(false);
            let detail = if up {
                "ok".to_string()
            } else if let Some(code) = item.get("code").and_then(Value::as_u64) {
                format!("HTTP {code}")
            } else {
                "down".to_string()
            };
            map.insert(
                format!("url:{name}"),
                ServiceState {
                    label: name.to_string(),
                    up,
                    detail,
                },
            );
        }
    }

    if let Some(containers) = data
        .get("services")
        .and_then(|s| s.get("containers"))
        .and_then(Value::as_array)
    {
        for item in containers {
            let ct = item.get("ct").and_then(Value::as_str).unwrap_or("host");
            let name = item
                .get("name")
                .and_then(Value::as_str)
                .unwrap_or("container");
            let label = format!("{ct}/{name}");
            let up = is_container_up(item);
            let detail = item
                .get("status")
                .and_then(Value::as_str)
                .or_else(|| item.get("state").and_then(Value::as_str))
                .unwrap_or("unknown")
                .to_string();
            map.insert(
                format!("container:{label}"),
                ServiceState { label, up, detail },
            );
        }
    }

    map
}

/// Returns `(label, detail)` pairs for services that were UP in `prev` and are DOWN in `next`.
pub fn diff_down_services(
    prev: &BTreeMap<String, ServiceState>,
    next: &BTreeMap<String, ServiceState>,
) -> Vec<(String, String)> {
    let mut alerts = Vec::new();
    for (key, next_state) in next {
        if !next_state.up && prev.get(key).is_some_and(|p| p.up) {
            alerts.push((next_state.label.clone(), next_state.detail.clone()));
        }
    }
    alerts
}

fn find_extra<'a>(data: &'a Value, keys: &[&str]) -> Option<&'a Value> {
    for k in keys {
        if let Some(v) = data.get(*k) {
            if !v.is_null() {
                return Some(v);
            }
        }
    }
    if let Some(extras) = data.get("extras").and_then(Value::as_object) {
        for k in keys {
            if let Some(v) = extras.get(*k) {
                if !v.is_null() {
                    return Some(v);
                }
            }
        }
        for val in extras.values() {
            if let Some(obj) = val.as_object() {
                for k in keys {
                    if let Some(v) = obj.get(*k) {
                        if !v.is_null() {
                            return Some(v);
                        }
                    }
                }
            }
        }
    }
    None
}

pub fn evaluate_tray_status(data: &Value, now_s: i64) -> (TrayStatus, String) {
    let mut down_names: Vec<String> = Vec::new();
    let mut warn_reasons: Vec<String> = Vec::new();

    let urls = data
        .get("services")
        .and_then(|s| s.get("urls"))
        .and_then(Value::as_array);
    let url_total = urls.map(|a| a.len()).unwrap_or(0);
    let mut url_up = 0usize;
    if let Some(arr) = urls {
        for u in arr {
            if u.get("ok").and_then(Value::as_bool).unwrap_or(false) {
                url_up += 1;
            } else {
                let name = u
                    .get("name")
                    .and_then(Value::as_str)
                    .unwrap_or("URL");
                down_names.push(name.to_string());
            }
        }
    }

    let containers = data
        .get("services")
        .and_then(|s| s.get("containers"))
        .and_then(Value::as_array);
    let ct_total = containers.map(|a| a.len()).unwrap_or(0);
    let mut ct_up = 0usize;
    if let Some(arr) = containers {
        for c in arr {
            let name = c.get("name").and_then(Value::as_str).unwrap_or("container");
            if is_container_up(c) {
                ct_up += 1;
                if c.get("health").and_then(Value::as_str) == Some("starting") {
                    warn_reasons.push(format!("{name} starting"));
                }
            } else {
                down_names.push(name.to_string());
            }
        }
    }

    if let Some(jobs_val) = find_extra(data, &["cron", "jobs"]) {
        let items = jobs_val
            .as_array()
            .or_else(|| jobs_val.get("items").and_then(Value::as_array));
        if let Some(arr) = items {
            for j in arr {
                let enabled = j.get("enabled").and_then(Value::as_bool).unwrap_or(false);
                let state = j.get("state").and_then(Value::as_str).unwrap_or("");
                let last_status = j.get("last_status").and_then(Value::as_str);
                let streak = j.get("failure_streak").and_then(Value::as_u64).unwrap_or(0);
                if enabled
                    && state != "paused"
                    && (last_status.is_some_and(|s| s != "ok") || streak > 0)
                {
                    let name = j.get("name").and_then(Value::as_str).unwrap_or("job");
                    down_names.push(format!("job:{name}"));
                }
            }
        }
    }

    if let Some(ci_val) = find_extra(data, &["github", "ci"]) {
        let repos = ci_val
            .get("repos")
            .and_then(Value::as_array)
            .or_else(|| ci_val.as_array());
        if let Some(arr) = repos {
            for r in arr {
                if let Some(conc) = r.get("conclusion").and_then(Value::as_str) {
                    if !conc.is_empty() && conc != "success" && conc != "skipped" {
                        let repo = r.get("repo").and_then(Value::as_str).unwrap_or("repo");
                        down_names.push(format!("ci:{repo}"));
                    }
                }
            }
        }
    }

    if let Some(backups) = data
        .get("backups")
        .and_then(|b| b.get("items"))
        .and_then(Value::as_array)
    {
        for b in backups {
            let name = b.get("name").and_then(Value::as_str).unwrap_or("backup");
            let ok = b.get("ok").and_then(Value::as_bool).unwrap_or(true);
            let age_h = b.get("age_h").and_then(Value::as_f64);
            if !ok {
                down_names.push(format!("backup:{name}"));
            } else if age_h.is_some_and(|h| h >= 30.0) {
                warn_reasons.push(format!("backup {name} aged"));
            }
        }
    }

    if let Some(errs) = data
        .get("collector")
        .and_then(|c| c.get("errors"))
        .and_then(Value::as_array)
    {
        if !errs.is_empty() {
            warn_reasons.push(format!("{} collector error(s)", errs.len()));
        }
    }

    let stale_after = data
        .get("ui")
        .and_then(|u| u.get("stale_after_s"))
        .and_then(Value::as_i64)
        .filter(|&s| s >= 30)
        .unwrap_or(DEFAULT_STALE_AFTER_S);
    let gen_ts = data
        .get("generated_at")
        .and_then(Value::as_str)
        .and_then(parse_rfc3339_unix_secs);
    if gen_ts.map_or(true, |ts| now_s - ts > stale_after) {
        warn_reasons.push("data is stale".to_string());
    }

    let host = data
        .get("host")
        .and_then(|h| h.get("hostname"))
        .and_then(Value::as_str)
        .unwrap_or("Homelab Hub");

    if !down_names.is_empty() {
        let preview = down_names
            .iter()
            .take(3)
            .cloned()
            .collect::<Vec<_>>()
            .join(", ");
        let extra = if down_names.len() > 3 {
            format!(" +{} more", down_names.len() - 3)
        } else {
            String::new()
        };
        let tip = format!("{host} — {} down: {preview}{extra}", down_names.len());
        return (TrayStatus::Bad, tip);
    }

    if !warn_reasons.is_empty() {
        let tip = format!("{host} — Warning: {}", warn_reasons[0]);
        return (TrayStatus::Warn, tip);
    }

    let tip = format!("{host} — OK ({url_up}/{url_total} URLs, {ct_up}/{ct_total} containers)");
    (TrayStatus::Good, tip)
}

pub fn validate_redirect_hop(prev_schemes: &[&str], next_scheme: &str) -> Result<(), &'static str> {
    if next_scheme != "http" && next_scheme != "https" {
        return Err("disallowed redirect scheme");
    }
    if prev_schemes.contains(&"https") && next_scheme != "https" {
        return Err("blocked HTTPS to HTTP redirect downgrade");
    }
    Ok(())
}

pub fn build_http_client(accept_invalid_certs: bool) -> Result<reqwest::Client, String> {
    let policy = reqwest::redirect::Policy::custom(|attempt| {
        if attempt.previous().len() >= 3 {
            return attempt.stop();
        }
        let prev_schemes: Vec<&str> = attempt.previous().iter().map(|u| u.scheme()).collect();
        match validate_redirect_hop(&prev_schemes, attempt.url().scheme()) {
            Ok(()) => attempt.follow(),
            Err(reason) => attempt.error(reason),
        }
    });

    reqwest::Client::builder()
        .timeout(Duration::from_secs(10))
        .connect_timeout(Duration::from_secs(5))
        .redirect(policy)
        .user_agent(concat!("HomelabHubDesktop/", env!("CARGO_PKG_VERSION")))
        .danger_accept_invalid_certs(accept_invalid_certs)
        .build()
        .map_err(|e| format!("Failed to build HTTP client: {e}"))
}

pub async fn fetch_data_json(settings: &AppSettings) -> Result<Value, String> {
    let client = build_http_client(settings.accept_invalid_certs)?;

    let mut req = client
        .get(&settings.data_url)
        .header(reqwest::header::CACHE_CONTROL, "no-store");
    if !settings.username.is_empty() || !settings.password.is_empty() {
        req = req.basic_auth(&settings.username, Some(&settings.password));
    }

    let mut resp = req.send().await.map_err(|e| format!("Request failed: {e}"))?;
    let status = resp.status();
    if !status.is_success() {
        return Err(format!("HTTP {status}"));
    }
    if let Some(len) = resp.content_length() {
        if len > MAX_RESPONSE_BYTES as u64 {
            return Err(format!(
                "Response too large ({len} bytes, max {MAX_RESPONSE_BYTES})"
            ));
        }
    }

    let mut buf = Vec::with_capacity(
        resp.content_length()
            .map(|n| (n as usize).min(MAX_RESPONSE_BYTES))
            .unwrap_or(8192),
    );
    while let Some(chunk) = resp
        .chunk()
        .await
        .map_err(|e| format!("Failed to read response body: {e}"))?
    {
        if buf.len().saturating_add(chunk.len()) > MAX_RESPONSE_BYTES {
            return Err(format!(
                "Response too large (exceeded {MAX_RESPONSE_BYTES} bytes)"
            ));
        }
        buf.extend_from_slice(&chunk);
    }

    serde_json::from_slice::<Value>(&buf).map_err(|e| format!("Invalid JSON payload: {e}"))
}

pub fn update_tray(app: &AppHandle, status: TrayStatus, tooltip: &str) {
    let icon_bytes = match status {
        TrayStatus::Good => ICON_GOOD,
        TrayStatus::Warn => ICON_WARN,
        TrayStatus::Bad => ICON_BAD,
        TrayStatus::Unknown => ICON_UNKNOWN,
    };
    if let Some(tray) = app.tray_by_id("main-tray") {
        if let Ok(img) = Image::from_bytes(icon_bytes) {
            let _ = tray.set_icon(Some(img));
        }
        let _ = tray.set_tooltip(Some(tooltip));
    }
}

fn send_down_notification(app: &AppHandle, alerts: &[(String, String)]) {
    if alerts.is_empty() {
        return;
    }
    let (title, body) = if alerts.len() == 1 {
        let (name, detail) = &alerts[0];
        (
            "Homelab Hub: Service down".to_string(),
            format!("{name} is down ({detail})"),
        )
    } else {
        let names = alerts
            .iter()
            .take(4)
            .map(|(n, _)| n.as_str())
            .collect::<Vec<_>>()
            .join(", ");
        let suffix = if alerts.len() > 4 {
            format!(" +{} more", alerts.len() - 4)
        } else {
            String::new()
        };
        (
            format!("Homelab Hub: {} services down", alerts.len()),
            format!("{names}{suffix}"),
        )
    };

    let _ = app.notification().builder().title(title).body(body).show();
}

pub async fn poll_once(app: &AppHandle) -> SnapshotPayload {
    let state = app.state::<AppState>();
    let _guard = state.poll_lock.lock().await;
    let settings = state.settings_snapshot();

    if settings.data_url.is_empty() {
        let payload = SnapshotPayload {
            configured: false,
            data: None,
            error: None,
        };
        state.set_snapshot(payload.clone(), None);
        update_tray(app, TrayStatus::Unknown, "Homelab Hub — Not configured");
        let _ = app.emit("hub://data-updated", &payload);
        return payload;
    }

    match fetch_data_json(&settings).await {
        Ok(data) => {
            let next_services = extract_service_states(&data);
            let went_down = {
                let prev_guard = state.prev_services.lock().expect("prev_services lock");
                match prev_guard.as_ref() {
                    Some(prev) => diff_down_services(prev, &next_services),
                    None => Vec::new(),
                }
            };

            if settings.notify_on_down && !went_down.is_empty() {
                send_down_notification(app, &went_down);
            }

            let (tray_status, tooltip) = evaluate_tray_status(&data, now_unix_secs());
            let payload = SnapshotPayload {
                configured: true,
                data: Some(data),
                error: None,
            };
            state.set_snapshot(payload.clone(), Some(next_services));
            update_tray(app, tray_status, &tooltip);
            let _ = app.emit("hub://data-updated", &payload);
            payload
        }
        Err(err) => {
            let payload = state.set_error_keeping_data(err.clone());
            update_tray(app, TrayStatus::Unknown, &format!("Homelab Hub — {err}"));
            let _ = app.emit("hub://data-updated", &payload);
            payload
        }
    }
}

pub async fn run_loop(app: AppHandle) {
    loop {
        let settings = app.state::<AppState>().settings_snapshot();
        if !settings.data_url.is_empty() {
            let _ = poll_once(&app).await;
        } else {
            update_tray(&app, TrayStatus::Unknown, "Homelab Hub — Not configured");
        }

        let sleep_dur = Duration::from_secs(settings.poll_interval_s.max(10));
        let notify = app.state::<AppState>().refresh_notify.clone();
        tokio::select! {
            _ = tokio::time::sleep(sleep_dur) => {}
            _ = notify.notified() => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn parses_rfc3339_timestamps() {
        assert_eq!(parse_rfc3339_unix_secs("1970-01-01T00:00:00Z"), Some(0));
        assert_eq!(
            parse_rfc3339_unix_secs("2026-12-10T12:00:00Z"),
            parse_rfc3339_unix_secs("2026-12-10T19:00:00+07:00")
        );
        assert_eq!(
            parse_rfc3339_unix_secs("2026-12-10T12:00:00.512Z"),
            parse_rfc3339_unix_secs("2026-12-10T12:00:00Z")
        );
        assert_eq!(parse_rfc3339_unix_secs("not-a-timestamp"), None);
    }

    #[test]
    fn detects_newly_down_services_between_snapshots() {
        let prev_data = json!({
            "services": {
                "urls": [
                    { "name": "web-app", "ok": true, "code": 200 },
                    { "name": "already-down", "ok": false, "code": 503 }
                ],
                "containers": [
                    { "ct": "pve1-docker", "name": "reverse-proxy", "state": "running", "health": "healthy" },
                    { "ct": "app-host", "name": "worker", "state": "running", "health": "healthy" }
                ]
            }
        });
        let next_data = json!({
            "services": {
                "urls": [
                    { "name": "web-app", "ok": false, "code": 502 },
                    { "name": "already-down", "ok": false, "code": 503 }
                ],
                "containers": [
                    { "ct": "pve1-docker", "name": "reverse-proxy", "state": "running", "health": "healthy" },
                    { "ct": "app-host", "name": "worker", "state": "exited", "status": "Exited (1)" }
                ]
            }
        });

        let prev = extract_service_states(&prev_data);
        let next = extract_service_states(&next_data);
        let down = diff_down_services(&prev, &next);

        assert_eq!(
            down,
            vec![
                ("app-host/worker".to_string(), "Exited (1)".to_string()),
                ("web-app".to_string(), "HTTP 502".to_string()),
            ]
        );
    }

    #[test]
    fn evaluates_tray_status_levels() {
        let now = parse_rfc3339_unix_secs("2026-12-10T12:05:00Z").unwrap();
        let good = json!({
            "generated_at": "2026-12-10T12:00:00Z",
            "host": { "hostname": "pve1" },
            "services": {
                "urls": [{ "name": "web-app", "ok": true }],
                "containers": [{ "ct": "pve1", "name": "proxy", "state": "running", "health": "healthy" }]
            }
        });
        assert_eq!(evaluate_tray_status(&good, now).0, TrayStatus::Good);

        let stale = json!({
            "generated_at": "2026-12-10T10:00:00Z",
            "host": { "hostname": "pve1" },
            "services": { "urls": [], "containers": [] }
        });
        assert_eq!(evaluate_tray_status(&stale, now).0, TrayStatus::Warn);

        let bad = json!({
            "generated_at": "2026-12-10T12:00:00Z",
            "host": { "hostname": "pve1" },
            "services": {
                "urls": [{ "name": "web-app", "ok": false }],
                "containers": []
            }
        });
        assert_eq!(evaluate_tray_status(&bad, now).0, TrayStatus::Bad);
    }

    #[test]
    fn rejects_non_ascii_rfc3339_without_panicking() {
        for bad in [
            "2026-12-10T12:00:00éZ",
            "2026-12-10T12:00:00+00:é0",
            "2026-12-10T12:00:00.1éZ",
            "🦀2026-12-10T12:00:00Z",
        ] {
            assert_eq!(parse_rfc3339_unix_secs(bad), None);
        }
    }

    #[test]
    fn blocks_https_to_http_and_non_http_redirects() {
        assert!(validate_redirect_hop(&["https"], "https").is_ok());
        assert!(validate_redirect_hop(&["http"], "https").is_ok());
        assert!(validate_redirect_hop(&["https"], "http").is_err());
        assert!(validate_redirect_hop(&["http"], "file").is_err());
        assert!(validate_redirect_hop(&["https"], "ftp").is_err());
    }

    #[test]
    fn rejects_chunked_response_exceeding_max_bytes() {
        use std::io::{Read, Write};
        use std::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();

        let srv = std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut req_buf = [0u8; 1024];
                let _ = stream.read(&mut req_buf);
                let header = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n";
                let _ = stream.write_all(header);
                let chunk_data = vec![b' '; 64 * 1024];
                let chunk_hdr = format!("{:x}\r\n", chunk_data.len());
                // Send >4 MiB across chunks without Content-Length
                for _ in 0..70 {
                    if stream.write_all(chunk_hdr.as_bytes()).is_err()
                        || stream.write_all(&chunk_data).is_err()
                        || stream.write_all(b"\r\n").is_err()
                    {
                        break;
                    }
                }
                let _ = stream.write_all(b"0\r\n\r\n");
            }
        });

        let settings = AppSettings {
            data_url: format!("http://{addr}/data.json"),
            ..AppSettings::default()
        };
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        let err = rt.block_on(fetch_data_json(&settings)).unwrap_err();
        assert!(
            err.contains("Response too large"),
            "expected 'Response too large' error, got: {err}"
        );
        let _ = srv.join();
    }
}

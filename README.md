# Homelab Hub

A lightweight, read-only homelab status dashboard and compact desktop companion app for Proxmox VE, Docker, HTTP services, and backups.

![Homelab Hub demo dashboard](docs/img/demo.png)

> *Preview using `demo/data.json`: open `?demo=1` on the web UI (`http://127.0.0.1:8080/web/?demo=1` with the Python server below, `http://127.0.0.1:8080/?demo=1` with Docker Compose) to explore interactively.*

## What It Is

Homelab Hub splits status collection from presentation so your dashboard stays small, fast, and easy to audit:

- **Stdlib Python collector (`collector/homelab_hub_collect.py`):** Zero third-party Python dependencies. Reads `config.yaml`, queries configured read-only sources (`host`, `proxmox`, `docker`, `services`, `backups`, and opt-in `extras` plugins), strips any secret-looking keys/values, and writes `data.json` atomically.
- **Multi-page Web UI (`web/`):** Plain HTML, CSS, and vanilla JS with zero external CDNs or fonts and a strict Content Security Policy. Only pages whose sources are enabled appear in the sidebar.
- **Hardened Docker Compose stack (`deploy/`):** Runs the collector and unprivileged `nginx` in read-only, non-root containers bound to `127.0.0.1:8080` by default.
- **Compact Desktop App (`desktop/`):** A Tauri v2 Windows app reusing the same UI in a compact `820x600` window with a live status tray icon, close-to-tray, and native Windows notifications when a service or container goes down.

---

## Quick Start

### 1. Preview Demo Mode (No Collector Needed)

Run a local static server from the repository root and pass `?demo=1`:

```bash
python3 -m http.server 8080 --bind 127.0.0.1
```

Open `http://127.0.0.1:8080/web/?demo=1` (the server root is the repository, so the UI lives under `/web/`; the Docker stack serves it at `/?demo=1` instead) to explore the UI using `demo/data.json` (`pve1`, `example.lan`, `web-app`, `192.0.2.x`).

### 2. Docker Compose (Recommended for Servers)

1. Copy the example config and edit it for your lab (keep `collector/config.yaml` out of git—it is already in `.gitignore`):

   ```bash
   cp collector/config.example.yaml collector/config.yaml
   ```

2. Validate your config before starting containers:

   ```bash
   python3 collector/homelab_hub_collect.py --config collector/config.yaml --check-config
   ```

3. Start the stack (`collector` + `web`):

   ```bash
   HUB_CONFIG=../collector/config.yaml docker compose -f deploy/docker-compose.yml up -d --build
   ```

   Open `http://127.0.0.1:8080/` (or `http://127.0.0.1:8080/?demo=1` for the demo view).

   **Common Compose overrides** (via environment variables or `deploy/.env`):

   | Variable | Default | Purpose |
   | --- | --- | --- |
   | `HUB_BIND_ADDR` | `127.0.0.1` | Host IP to bind. Set explicitly to your LAN or Tailscale IP to access remotely. |
   | `HUB_PORT` | `8080` | Host port mapped to container port `8080`. |
   | `HUB_CONFIG` | `../collector/config.example.yaml` | Path to your `config.yaml` (resolved relative to `deploy/`). |
   | `COLLECT_INTERVAL_S` | `60` | Collector run interval in seconds (minimum `5`). |

   **Optional Proxmox token & host mounts:**
   - Pass `PVE_API_TOKEN` in `deploy/.env` (and uncomment it in `deploy/docker-compose.yml`), or mount a `chown 10001:10001` + `chmod 0600` token file.
   - Uncomment the `/proc` and `/sys` read-only mounts in `deploy/docker-compose.yml` if you want host CPU/RAM/temperature metrics inside the collector container (and point `sources.host.proc_root` / `sys_hwmon_glob` at `/host/proc` and `/host/sys/class/hwmon/*`).
   - For Docker container status, prefer a read-only `docker-socket-proxy` over mounting `/var/run/docker.sock`.

   **Optional HTTP Basic Auth:**
   Place an `.htpasswd` file at `deploy/auth/.htpasswd` readable by nginx UID/GID `101` (`chown :101 deploy/auth/.htpasswd && chmod 0640 deploy/auth/.htpasswd`) and restart `web`. Remove the file to disable Basic Auth; if `.htpasswd` exists but is empty or unreadable, the `web` container fails fast on startup. `/healthz` remains unauthenticated for container healthchecks.

### 3. Standalone Collector (Without Docker)

```bash
python3 collector/homelab_hub_collect.py --config collector/config.yaml --out ./data.json
```

Run it on a systemd timer or cron job and serve `web/` + `data.json` over localhost or an authenticated reverse proxy.

### 4. Windows Desktop App

1. Download the `.msi` or `.exe` installer from the [GitHub Releases](../../releases) page (built by CI from `desktop/`), or build locally on Windows with Rust + WebView2:

   ```powershell
   cd desktop
   npx --yes @tauri-apps/cli@2.13.0 build -- --locked
   ```

   > **Note:** The Windows installers are unsigned, so Windows SmartScreen will show an "unknown publisher" warning. `SHA256SUMS.txt` (published with each release) only detects corrupted or incomplete downloads; it does not prove authenticity, because it is hosted next to the installers. Build from source if you need stronger assurance.

2. Launch **Homelab Hub**, click the gear icon (or right-click the tray icon -> **Settings...**), and enter your `data.json` URL (for example `http://127.0.0.1:8080/data.json` or `https://hub.example.lan/data.json`).
3. If your endpoint uses HTTP Basic Auth, enter your username and password, then click **Test Connection** and **Save**. Use an `https://` URL with Basic Auth; the Settings dialog shows a warning when credentials would go over plain `http://` to a non-loopback host.
4. Leave the app running in the system tray to get Windows notifications whenever a monitored URL or container transitions from UP to DOWN.

---

## Configuration Reference

See [collector/config.example.yaml](collector/config.example.yaml) for a line-by-line annotated template. Note that the built-in stdlib parser supports a clean YAML subset (mappings, sequences, strings, ints, floats, booleans, `null`, and `#` comments) as well as JSON.

### `collector`

| Key | Default | Description |
| --- | --- | --- |
| `output` | `"./data.json"` | Output path for `data.json` (written atomically via temp file + `fsync` + `replace`). |
| `timeout_s` | `25` | Overall runtime budget in seconds for one collector pass. |
| `http_timeout_s` | `5` | Default per-request HTTP timeout in seconds. |
| `max_workers` | `8` | Maximum concurrent worker threads for HTTP service checks. |

### `sources.host`

Reads local Linux metrics from procfs and hwmon.

| Key | Default | Description |
| --- | --- | --- |
| `enabled` | `true` | Enable host CPU, load, memory/swap, uptime, and temperature checks. |
| `proc_root` | `"/proc"` | Procfs path (override to `"/host/proc"` if mounted read-only in Docker). |
| `sys_hwmon_glob` | `"/sys/class/hwmon/*"` | Glob for Linux hardware temperature sensors (override to `"/host/sys/class/hwmon/*"` if `/sys` is mounted read-only at `/host/sys` in Docker). |
| `cpu_sample_s` | `0.2` | Delay between two `/proc/stat` samples (`0` disables sleep). |
| `hostname` | `null` | Optional display name override (`null` uses system hostname). |

### `sources.proxmox`

Queries the Proxmox VE HTTPS API using a read-only **`PVEAuditor`** token.

Create a least-privilege token on Proxmox:

```bash
pveum user add hub@pve
pveum aclmod / -user hub@pve -role PVEAuditor
pveum user token add hub@pve collector --privsep 0
```

| Key | Default | Description |
| --- | --- | --- |
| `enabled` | `false` | Opt-in Proxmox VE polling. |
| `url` | `""` | Base HTTPS URL, e.g. `"https://pve1.example.lan:8006"`. |
| `nodes` | `[]` | Node names to query (`[]` auto-discovers via `/nodes`). |
| `token_env` | `"PVE_API_TOKEN"` | Environment variable holding `user@realm!tokenid=secret-uuid`. |
| `token_file` | `null` | Optional path to a `chmod 0600` file containing the token (used if env var is unset). |
| `tls_verify` | `true` | Verify TLS certificates (keep `true` in production). |
| `ca_path` | `null` | Optional PEM path for your Proxmox or homelab CA certificate. |
| `timeout_s` | `5` | Per-request timeout in seconds. |
| `include_lxc` / `include_qemu` / `include_storage` | `true` | Toggle LXC guests, QEMU VMs, and storage pool stats. |

### `sources.docker`

Queries `GET /containers/json?all=1` via a local Unix socket or HTTP(S) `docker-socket-proxy`.

| Key | Default | Description |
| --- | --- | --- |
| `enabled` | `false` | Opt-in Docker container status polling. |
| `timeout_s` | `5` | Default per-target timeout in seconds. |
| `tls_verify` | `true` | Verify TLS certificates for HTTPS socket proxies. |
| `ca_path` | `null` | Optional CA certificate PEM path. |
| `targets` | `[]` | List of `{ name, url, timeout_s? }` targets (`unix:///var/run/docker.sock` or `http://192.0.2.20:2375`). |

### `sources.services`

Runs bounded concurrent HTTP(S) checks against your homelab endpoints.

| Key | Default | Description |
| --- | --- | --- |
| `enabled` | `true` | Enable HTTP(S) service health checks. |
| `timeout_s` | `5` | Default per-target timeout in seconds. |
| `tls_verify` | `true` | Verify TLS certificates. |
| `ca_path` | `null` | Optional CA certificate PEM path. |
| `targets` | `[]` | List of `{ name, url, scope?, method?, expected_status?, timeout_s?, tls_verify?, ca_path? }`. `method` supports `GET`/`HEAD`; `expected_status` defaults to `200..399`. |

### `sources.backups`

Non-recursively inspects configured directories to report the newest entry's age and size.

| Key | Default | Description |
| --- | --- | --- |
| `enabled` | `true` | Enable backup freshness checks. |
| `max_age_hours` | `30` | Default maximum age before a backup target is marked unhealthy. |
| `dirs` | `[]` | List of `{ name, path, pattern?, include_dirs?, max_age_hours? }`. |

### `extras` (Optional Plugins, Off by Default)

`extras.enabled` defaults to `false`. When enabled, the collector loads `*.py` modules (excluding `_*`) from `extras.dir` (filtered by `extras.allow` if non-empty) and calls `collect(context) -> dict` with a bounded `extras.timeout_s`. All plugin output passes through `redact()`, but the plugins themselves are arbitrary Python run with the collector's privileges, so `extras.dir` must be a directory only you can write to and whose contents you trust. See [collector/extras/README.md](collector/extras/README.md).

### `links` & `ui`

- **`links`:** Optional list of `{ name, url }` quick links shown on the Overview page.
- **`ui.title`:** Dashboard title (default `"Homelab Hub"`).
- **`ui.refresh_s`:** Auto-refresh interval in seconds (`5..3600`, default `60`).
- **`ui.stale_after_s`:** Age threshold before showing the `data is stale` chip (default `900`).
- **`ui.colors`:** Hex color overrides (`#RGB` or `#RRGGBB`) for `accent`, `good`, `warn`, and `bad`.
- **`ui.pages` / `ui.hidden_pages`:** Ordered list of pages (`overview`, `services`, `storage`, `backups`, `skills`, `jobs`, `ci`, `log`) and any pages to force-hide. Pages backed by disabled sources are hidden automatically.

---

## Security Model

Homelab Hub is built around read-only access and safe defaults:

1. **Localhost-first:** Docker binds `127.0.0.1:8080` by default; exposing it on LAN or Tailscale requires setting `HUB_BIND_ADDR` explicitly.
2. **Read-only everywhere:** Collector uses read-only APIs (`PVEAuditor`, `GET /containers/json`), `nginx.conf` rejects everything except `GET` and `HEAD`, and the UI has no control buttons.
3. **Secret redaction:** Credentials stay in env vars or `chmod 0600` token files—never in `config.yaml` or `data.json`. A final `redact()` pass drops secret-looking keys and scrubs secret values before writing `data.json`.
4. **Hardened Web & Desktop:** Strict CSP (`default-src 'none'`), zero external assets or telemetry, non-root read-only containers (with `web` and `collector` on separate bridge networks so they cannot talk to each other; this is not an egress firewall), and minimal Tauri capabilities (`core:event:allow-listen`, `core:event:allow-unlisten`, and `notification:default` only).

See [SECURITY.md](SECURITY.md) for full details and vulnerability reporting instructions.

---

## FAQ

**Do I need Proxmox, Docker, or any `extras` plugins to run this?**
No. All sources can be toggled independently in `config.yaml`. For example, you can monitor just HTTP services and local host metrics, or just Proxmox + backups.

**Why does `docker-compose.yml` bind to `127.0.0.1` by default?**
So you never accidentally expose homelab status on an untrusted network. When you are ready to reach it from another device or the desktop app, set `HUB_BIND_ADDR` to your Tailscale IP or trusted LAN IP and optionally enable `deploy/auth/.htpasswd`.

**How do I connect the Windows desktop app over Tailscale?**
Bind the server's `web` container to its Tailscale IP (`HUB_BIND_ADDR=<tailscale-ip>`) or put it behind your Tailscale HTTPS reverse proxy, then enter its URL in the desktop app's **Settings** dialog. Prefer HTTPS (for example `tailscale serve` in front of `127.0.0.1:8080`, giving an `https://` URL on your tailnet name) over `http://<tailscale-ip>:8080/data.json`, especially with Basic Auth: over plain `http://` the password is sent unencrypted, and the desktop app shows a warning in **Settings** when you enter credentials for a non-loopback `http://` URL.

**Does the desktop app send telemetry or store my password in plain view?**
No. There is zero telemetry. It only requests the `data.json` URL you configure; HTTP Basic Auth passwords are stored in the OS credential manager (Windows Credential Manager / DPAPI on Windows) rather than `settings.json`, are cleared automatically if you switch to a different `data.json` origin without entering a new password, and are never sent back to the WebView.

**How do I add custom feeds like cron jobs, CI runs, or quotas?**
Write a small read-only plugin in `collector/extras/` implementing `collect(context) -> dict` and enable `extras.enabled: true` in `config.yaml` (plugins run Python code from `extras.dir`, so only point it at a trusted directory). See [collector/extras/README.md](collector/extras/README.md).

---

## License

[MIT](LICENSE) — Copyright (c) 2026 panmanzee.

# Security Policy

## Security Model

Homelab Hub is designed to be **read-only**, **localhost-first**, and **safe by default**.

### Collector (`collector/homelab_hub_collect.py`)

- **Read-only queries:** Reads `/proc` and `/sys/class/hwmon`, queries Proxmox VE via HTTPS (`PVEAuditor` read-only role recommended), reads Docker container status via `GET /containers/json?all=1`, runs bounded HTTP(S) `GET`/`HEAD` health checks, and checks backup directory freshness. It never executes commands inside containers or restarts services.
- **No secrets in `config.yaml` or `data.json`:**
  - Proxmox tokens are read from an environment variable (`PVE_API_TOKEN`) or a `chmod 0600` `token_file` (permissions are enforced on POSIX at runtime and by `--check-config`).
  - Before writing `data.json`, a `redact()` pass drops keys matching secret patterns (`token`, `password`, `passwd`, `pwd`, `secret`, `key`, `api_key`, `auth`, `credential`, `cookie`, `bearer`, etc.), strips URL userinfo (including IPv6 hosts) and sensitive query parameters, and scrubs known credential values and secret-like strings from values and error messages.
  - Automated tests in `collector/tests/test_redaction.py` verify that secrets never appear in `data.json`.
- **TLS verification:** Enabled by default (`tls_verify: true`) for Proxmox, Docker HTTPS proxies, and service checks, with optional custom `ca_path` support for homelab CAs.
- **Bounded execution:** Enforces an overall runtime budget (`collector.timeout_s`), per-request timeouts, and capped HTTP response sizes (`4 MiB`).
- **Optional plugins:** `extras` plugins are strictly disabled by default (`extras.enabled: false`). When enabled, they are arbitrary Python executed with the collector's privileges, so `extras.dir` must be a trusted, non-writable-by-others location.

### Web Dashboard & Docker Stack (`web/`, `deploy/`)

- **Localhost-only by default:** `deploy/docker-compose.yml` binds `127.0.0.1:8080:8080`. Exposing the dashboard on a LAN or Tailscale interface requires explicitly setting `HUB_BIND_ADDR`.
- **Read-only HTTP:** `deploy/nginx.conf` rejects all methods other than `GET` and `HEAD` (`405`), blocks dotfiles, and sets `Cache-Control: no-store` on `/data.json`.
- **Strict Content Security Policy & headers:** Zero external CDNs, fonts, or scripts. `deploy/nginx-security-headers.conf` (included by `deploy/nginx.conf`) enforces `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; object-src 'none'; frame-ancestors 'none'`, plus `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, and `Referrer-Policy: no-referrer`. `web/index.html` uses the same `<meta>` CSP with `ipc: http://ipc.localhost https://ipc.localhost` added in `connect-src` for the shared Tauri desktop WebView (since Tauri v2 appends rather than replaces `<meta>` CSP tags). The frontend avoids `innerHTML` and inline scripts.
- **Hardened containers:** Collector runs as UID/GID `10001:10001` and nginx runs unprivileged as `101:101`, both with `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, and CPU/memory/PID limits, with `web` and `collector` placed on separate bridge networks (`web_net` and `hub_net`) so they cannot reach each other over the network (they exchange `data.json` only via the read-only `hub_data` volume). This is not an egress firewall: both containers keep Docker's default outbound access, and the collector needs it to reach your configured sources.
- **Optional HTTP Basic Auth:** Placing a `chmod 0640` (group `101`) `.htpasswd` file at `deploy/auth/.htpasswd` enables Basic Auth on all routes except `/healthz`; if `.htpasswd` exists but is empty or unreadable, container startup fails fast.

### Desktop App (`desktop/`)

- **Minimal capabilities & navigation confinement:** `desktop/src-tauri/capabilities/default.json` grants only `core:event:allow-listen`, `core:event:allow-unlisten`, and `notification:default` to the `main` window—no shell, filesystem, dialog, or process plugins are enabled. WebView navigation is confined via `on_navigation` to Tauri's local origin (`tauri://` / `tauri.localhost`), popup windows are denied (`on_new_window`), and external `http(s)://` links open in the OS browser only via the validated `open_external_url` command.
- **Strict URL & redirect validation:** Only `http://` and `https://` URLs without embedded credentials (`user:pass@`) are accepted for the `data.json` source, `https -> http` redirect downgrades and non-HTTP(S) redirects are blocked, and responses are streamed with a strict `4 MiB` limit.
- **Credential handling:** Optional HTTP Basic Auth passwords are stored in OS credential storage via `keyring` (Windows Credential Manager / DPAPI on Windows) rather than plaintext `settings.json`, are cleared automatically if the `data.json` origin changes without a new password, and are never sent back to the WebView (`has_password` boolean only). Non-secret preferences are written to `app_config_dir()/settings.json` (`0600` on Unix).
- **Plain-HTTP warning:** The Settings dialog shows a warning when Basic Auth credentials are configured for an `http://` URL whose host is not loopback.
- **TLS verification:** Enabled by default (`accept_invalid_certs: false` unless explicitly opted in for a self-signed homelab endpoint).
- **Zero telemetry:** No analytics, crash reporters, or background connections outside the configured `data.json` URL.

## Supported Versions

| Version | Supported |
| --- | --- |
| `0.1.x` | Yes |

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report vulnerabilities privately through **GitHub Security Advisories** ("Report a vulnerability" in the repository's **Security** tab) on `panmanzee/homelab-hub`.

Include:

- Affected component (`collector`, `web`, `deploy`, or `desktop`)
- Steps to reproduce or a minimal proof of concept
- Impact assessment and any suggested fix

Please redact any real hostnames, IP addresses, or credentials before sending a report.

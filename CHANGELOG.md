# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-10

### Added

- **Generic stdlib Python collector (`collector/homelab_hub_collect.py`):**
  - Config-driven collection for `host` (`/proc`, `/sys/class/hwmon`), `proxmox` (read-only `PVEAuditor` API with TLS verification and optional custom CA), `docker` (Unix socket or HTTP/HTTPS socket-proxy), `services` (bounded concurrent HTTP/HTTPS checks), `backups` (directory freshness), and opt-in `extras` plugins (`extras.enabled: false` by default).
  - Built-in YAML-subset/JSON parser (`--check-config` CLI validation), bounded runtime/timeouts, atomic `data.json` writes, and recursive `redact()` pass to strip secrets before output.
  - Commented `collector/config.example.yaml` with `ui` customization (`title`, `refresh_s`, `stale_after_s`, theme `colors`, `pages`, `hidden_pages`).
- **Multi-page web dashboard (`web/` & `demo/`):**
  - Vanilla HTML/CSS/JS dashboard (`Overview`, `Services`, `Storage`, `Backups`, plus conditional `Skills`, `Jobs`, `CI`, and `Log` pages) with strict CSP and zero external dependencies.
  - `?demo=1` preview mode backed by `demo/data.json` using safe demo fixtures.
- **Hardened Docker Compose deployment (`deploy/`):**
  - Non-root, read-only containers for collector (`python:3.12.8-alpine3.21`) and web (`nginxinc/nginx-unprivileged:1.27.3-alpine`) bound to `127.0.0.1:8080` by default.
  - Strict nginx security headers (`GET`/`HEAD` only, `Cache-Control: no-store` on `/data.json`) and optional HTTP Basic Auth via `deploy/auth/.htpasswd`.
- **Windows desktop app (`desktop/`):**
  - Tauri v2 application reusing `web/` in a compact `820x600` window with a Settings dialog (`data.json` URL, optional Basic Auth, poll interval, TLS option, test connection).
  - System tray icon (`good`/`warn`/`bad`/`unknown`), quick menu, close-to-tray, and Windows notifications when monitored services or containers transition from UP to DOWN.
- **CI/CD & project documentation:**
  - GitHub Actions workflows for collector tests, secret/private-IP scanning, Docker build validation, HTML/CSP static checks, and Windows `.msi`/`.exe` release builds.
  - Added `README.md`, `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, `LICENSE` (MIT), and `.gitignore`.

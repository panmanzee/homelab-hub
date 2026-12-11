# Contributing to Homelab Hub

Thank you for helping improve Homelab Hub! This project aims to stay small, readable, generic, and safe by default.

## Guiding Principles

- **Everything adjustable in `config.yaml`:** Never hardcode hostnames, IPs, paths, or personal service names.
- **Zero-dependency core:** `collector/homelab_hub_collect.py` uses Python 3.10+ standard library modules only, and `web/` uses plain HTML/CSS/JS with no external CDNs, fonts, or build step.
- **Safe by default:** Keep all integrations read-only, keep `extras` off by default, preserve TLS verification defaults, and never emit secrets into `data.json`.
- **Fake demo data only:** All examples, tests, and screenshots must use RFC 5737 documentation IPs (`192.0.2.x`) and placeholder names (`example.lan`, `pve1`, `web-app`).

## Development Setup

- **Collector & Web:** Python 3.10+ (3.12 recommended) and `pytest` for tests.
- **Containers (optional):** Docker and Docker Compose v2.
- **Desktop App (optional, Windows):** Rust stable toolchain, Microsoft Edge WebView2, and Node.js 22 with `@tauri-apps/cli@^2`.

Preview the frontend locally without running a collector using demo mode:

```bash
python3 -m http.server 8080 --bind 127.0.0.1
# Open http://127.0.0.1:8080/web/?demo=1
```

## Running Tests & Checks

Run these checks from the repository root before opening a pull request:

```bash
# Collector test suite
python3 -m pytest -v collector/tests
# (Fallback if pytest is not installed)
python3 -m unittest discover -s collector/tests -v

# Validate the example config
python3 collector/homelab_hub_collect.py --config collector/config.example.yaml --check-config

# Validate Docker Compose configuration (if Docker is installed)
docker compose -f deploy/docker-compose.yml config -q

# Desktop Rust unit tests
cargo test --manifest-path desktop/src-tauri/Cargo.toml
```

## Pull Request Checklist

- [ ] No private hostnames, RFC 1918 / CGNAT IP addresses, tailnet names, tokens, or personal container names appear anywhere in tracked files or tests.
- [ ] `collector/tests` passes without network access (use local fake servers/files in tests).
- [ ] Changes to `web/` preserve the strict Content Security Policy (no inline `<script>`, no inline `on*` handlers, no external URLs, no `innerHTML` / `outerHTML` / `document.write` / `eval(`).
- [ ] Any new `config.yaml` option has a safe default and is documented in `collector/config.example.yaml` and `README.md`.
- [ ] `CHANGELOG.md` includes a concise note under Unreleased (or the target release) for user-visible changes.

## Optional Extras Plugins

If you are adding an optional feed or integration that is specific to one tool or workflow, implement it as a read-only plugin under `collector/extras/` rather than adding hard requirements to the core collector. See [collector/extras/README.md](collector/extras/README.md).

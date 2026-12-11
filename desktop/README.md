# Homelab Hub Desktop

Lightweight Windows desktop client for Homelab Hub built with **Tauri v2** and the shared `../web/` UI.

## Features

- Small compact window (`820x600`, resizable down to `420x460`) reusing `../web/`
- Settings dialog for the `data.json` URL (`http://` or `https://`) and optional HTTP Basic Auth (stored in Windows Credential Manager via `keyring`)
- System tray icon reflecting live status (`good`, `warn`, `bad`, `unknown`) with quick menu (`Show`, `Refresh Now`, `Settings...`, `Quit`)
- Native Windows notifications when a monitored URL or container transitions from UP to DOWN
- Zero telemetry, no shell or filesystem plugin capabilities (`core:event:allow-listen`, `core:event:allow-unlisten`, and `notification:default` only)

## Building on Windows

Prerequisites: Rust stable toolchain, Microsoft Edge WebView2 (preinstalled on Windows 10/11), and `@tauri-apps/cli` v2 (or `tauri-cli` v2).

```powershell
cd desktop
npx --yes @tauri-apps/cli@2.13.0 build -- --locked
```

Installers are written to `desktop/src-tauri/target/release/bundle/msi/` and `desktop/src-tauri/target/release/bundle/nsis/`. (`SHA256SUMS.txt` is only produced by CI in `dist-installers/` via `.github/workflows/desktop.yml` for GitHub Releases.)

## Unsigned Installers

The Windows installers are not code-signed, so SmartScreen will show an "unknown publisher" warning. `SHA256SUMS.txt` only detects corrupted or incomplete downloads; it does not prove authenticity since it is published alongside the installers.

## Running Rust Unit Tests

```powershell
cd desktop/src-tauri
cargo test --locked
```

# Optional Extras Plugins

This folder holds optional Python collector plugins (for example, custom feeds,
scheduled job readers, or quota scripts).

**Disabled by default:** `extras.enabled` is `false` in `config.yaml`, so no
files in this directory are imported or executed unless explicitly enabled.

## Plugin Interface

Any `*.py` file in this directory (except files starting with `_`) can define a
top-level `collect(context)` function:

```python
def collect(context: dict) -> dict:
    """Return JSON-serializable data for data.json['extras'][plugin_name]."""
    # context keys:
    #   now: ISO-8601 timestamp string
    #   timeout_s: bounded float timeout allocated to this plugin
    #   config: dict from extras.config.<plugin_name> in config.yaml
    return {"status": "ok", "items": []}
```

## Rules

- Keep plugins **read-only** and fast; respect `context["timeout_s"]`.
- Never return tokens, passwords, secrets, or private keys. All plugin output
  passes through the collector's `redact()` step, which drops secret-looking
  keys and scrubs secret-looking values before writing `data.json`.

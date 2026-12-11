#!/usr/bin/env python3
"""Homelab Hub open-source collector (Python 3.10+ stdlib only).

Reads config.yaml, collects read-only status from configured sources
(host, proxmox, docker, services, backups, optional extras plugins),
redacts secret-looking keys/values, and writes data.json atomically.
"""

from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import fnmatch
import glob
import http.client
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import socket
import ssl
import string
import sys
import tempfile
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

HEALTH_RE = re.compile(r"\((?:health:\s*)?(healthy|unhealthy|starting)\)")
INT_RE = re.compile(r"^[+-]?(?:0|[1-9][0-9]*)$")
FLOAT_RE = re.compile(r"^[+-]?(?:0|[1-9][0-9]*)\.[0-9]+$")
CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
KEY_SEP_RE = re.compile(r"[_.\-\s/]+")

SECRET_KEY_WORDS = frozenset({
    "auth",
    "authorization",
    "apikey",
    "bearer",
    "cookie",
    "cookies",
    "credential",
    "credentials",
    "jwt",
    "key",
    "keys",
    "pass",
    "passphrase",
    "passwd",
    "password",
    "passwords",
    "privatekey",
    "pwd",
    "secret",
    "secretkey",
    "secrets",
    "token",
    "tokens",
})

SECRET_KEY_SUBSTRINGS = (
    "token",
    "password",
    "passwd",
    "passphrase",
    "secret",
    "apikey",
    "private_key",
    "secret_key",
    "access_key",
    "credential",
    "authorization",
)

PVE_NODE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
SENSITIVE_QUERY_KEYS = frozenset({
    "key",
    "api_key",
    "apikey",
    "token",
    "auth",
    "sig",
    "signature",
    "secret",
    "access_token",
    "password",
    "passwd",
    "pwd",
})

SECRET_VALUE_RE = re.compile(
    r"(?:"
    r"ghp_[A-Za-z0-9]{10,}|"
    r"github_pat_[A-Za-z0-9_]{10,}|"
    r"gh[opsur]_[A-Za-z0-9]{10,}|"
    r"glpat-[A-Za-z0-9_-]{10,}|"
    r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{10,}|"
    r"xox[bp]-[A-Za-z0-9-]{10,}|"
    r"(?-i:(?:AKIA|ASIA)[0-9A-Z]{16})|"
    r"tskey-[A-Za-z0-9-]+|"
    r"(?-i:eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*)|"
    r"PVEAPIToken=[^\s]+|"
    r"-----BEGIN (?:[A-Z ]*PRIVATE KEY(?: BLOCK)?|PGP (?:PRIVATE|SECRET) KEY BLOCK)-----|"
    r"(?:password|passwd|pwd|token|secret|api_key|apikey)\s*[=:]\s*\S+|"
    r"(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}|"
    r"://[^/\s:@]+(?::[^/\s@]*)?@|"
    r"[?&](?:key|api_key|apikey|token|auth|sig|signature|secret|access_token|password|passwd|pwd)=[^&\s#]+"
    r")",
    re.IGNORECASE,
)

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_SERVICE_BODY_BYTES = 64 * 1024

DEFAULT_CONFIG: dict[str, Any] = {
    "collector": {
        "output": "./data.json",
        "timeout_s": 25.0,
        "http_timeout_s": 5.0,
        "max_workers": 8,
    },
    "sources": {
        "host": {
            "enabled": True,
            "proc_root": "/proc",
            "sys_hwmon_glob": "/sys/class/hwmon/*",
            "cpu_sample_s": 0.2,
            "hostname": None,
        },
        "proxmox": {
            "enabled": False,
            "url": "",
            "nodes": [],
            "token_env": "PVE_API_TOKEN",
            "token_file": None,
            "tls_verify": True,
            "ca_path": None,
            "timeout_s": None,
            "include_lxc": True,
            "include_qemu": True,
            "include_storage": True,
        },
        "docker": {
            "enabled": False,
            "targets": [],
            "timeout_s": None,
            "tls_verify": True,
            "ca_path": None,
        },
        "services": {
            "enabled": True,
            "timeout_s": None,
            "tls_verify": True,
            "ca_path": None,
            "targets": [],
        },
        "backups": {
            "enabled": True,
            "max_age_hours": 30.0,
            "dirs": [],
        },
    },
    "extras": {
        "enabled": False,
        "dir": "./extras",
        "timeout_s": 5.0,
        "allow": [],
        "config": {},
    },
    "ui": {
        "title": "Homelab Hub",
        "refresh_s": 60,
        "stale_after_s": 900,
        "colors": {
            "accent": "#e2728f",
            "good": "#7fd6a8",
            "warn": "#f0c36b",
            "bad": "#f2879a",
        },
        "pages": [
            "overview",
            "services",
            "storage",
            "backups",
            "skills",
            "jobs",
            "ci",
            "log",
        ],
        "hidden_pages": [],
    },
    "links": [],
}


class ConfigError(ValueError):
    """Raised when config.yaml is malformed or has invalid types."""


# ---------------------------------------------------------------------------
# Stdlib-only YAML subset parser for config.yaml
# ---------------------------------------------------------------------------


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if in_double:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
            continue
        if in_single:
            if ch == "'":
                in_single = False
            continue
        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch == "#" and (idx == 0 or line[idx - 1].isspace()):
            return line[:idx]
    return line


def _split_top_level(text: str, sep: str) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    depth_sq = 0
    depth_cu = 0
    for ch in text:
        if in_double:
            cur.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
            continue
        if in_single:
            cur.append(ch)
            if ch == "'":
                in_single = False
            continue
        if ch == "'":
            in_single = True
            cur.append(ch)
        elif ch == '"':
            in_double = True
            cur.append(ch)
        elif ch == "[":
            depth_sq += 1
            cur.append(ch)
        elif ch == "]":
            depth_sq = max(0, depth_sq - 1)
            cur.append(ch)
        elif ch == "{":
            depth_cu += 1
            cur.append(ch)
        elif ch == "}":
            depth_cu = max(0, depth_cu - 1)
            cur.append(ch)
        elif ch == sep and depth_sq == 0 and depth_cu == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def _split_key_value(text: str) -> tuple[str, str] | None:
    """Split 'key: value' on the first top-level ':' followed by whitespace or EOL."""
    in_single = False
    in_double = False
    escaped = False
    depth_sq = 0
    depth_cu = 0
    n = len(text)
    for idx, ch in enumerate(text):
        if in_double:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
            continue
        if in_single:
            if ch == "'":
                in_single = False
            continue
        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch == "[":
            depth_sq += 1
        elif ch == "]":
            depth_sq = max(0, depth_sq - 1)
        elif ch == "{":
            depth_cu += 1
        elif ch == "}":
            depth_cu = max(0, depth_cu - 1)
        elif ch == ":" and depth_sq == 0 and depth_cu == 0:
            if idx + 1 == n or text[idx + 1].isspace():
                return text[:idx].strip(), text[idx + 1 :].strip()
    return None


def _unquote(raw: str, line_no: int) -> str:
    if raw.startswith('"'):
        if len(raw) < 2 or not raw.endswith('"'):
            raise ConfigError(f"Line {line_no}: unterminated double-quoted string")
        inner = raw[1:-1]
        out: list[str] = []
        i = 0
        while i < len(inner):
            if inner[i] == "\\" and i + 1 < len(inner):
                nxt = inner[i + 1]
                escapes = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"'}
                out.append(escapes.get(nxt, nxt))
                i += 2
            else:
                out.append(inner[i])
                i += 1
        return "".join(out)
    if raw.startswith("'"):
        if len(raw) < 2 or not raw.endswith("'"):
            raise ConfigError(f"Line {line_no}: unterminated single-quoted string")
        return raw[1:-1].replace("''", "'")
    return raw


def _parse_scalar(raw: str, line_no: int) -> Any:
    s = raw.strip()
    if not s:
        return None
    if (s.startswith('"') and len(s) >= 1) or (s.startswith("'") and len(s) >= 1):
        return _unquote(s, line_no)
    if s.startswith("["):
        if not s.endswith("]"):
            raise ConfigError(f"Line {line_no}: unterminated inline list")
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item, line_no) for item in _split_top_level(inner, ",") if item.strip()]
    if s.startswith("{"):
        if not s.endswith("}"):
            raise ConfigError(f"Line {line_no}: unterminated inline mapping")
        inner = s[1:-1].strip()
        if not inner:
            return {}
        out: dict[str, Any] = {}
        for item in _split_top_level(inner, ","):
            if not item.strip():
                continue
            kv = _split_key_value(item.strip())
            if kv is None:
                raise ConfigError(f"Line {line_no}: invalid inline mapping item {item!r}")
            k_raw, v_raw = kv
            k = _unquote(k_raw, line_no) if k_raw[:1] in ('"', "'") else k_raw
            out[str(k)] = _parse_scalar(v_raw, line_no)
        return out
    low = s.lower()
    if low in ("null", "~"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    if INT_RE.match(s):
        return int(s)
    if FLOAT_RE.match(s):
        return float(s)
    return s


def _tokenize_yaml(text: str) -> list[tuple[int, str, int]]:
    tokens: list[tuple[int, str, int]] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        if "\t" in raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))]:
            raise ConfigError(f"Line {line_no}: tabs are not allowed for YAML indentation")
        cleaned = _strip_yaml_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        content = cleaned[indent:]
        if content in ("---", "..."):
            continue
        tokens.append((indent, content, line_no))
    return tokens


def _is_seq_line(content: str) -> bool:
    return content == "-" or content.startswith("- ")


def _parse_block(tokens: list[tuple[int, str, int]], idx: int, indent: int) -> tuple[Any, int]:
    if idx >= len(tokens):
        return None, idx
    cur_indent, cur_content, cur_line = tokens[idx]
    if cur_indent < indent:
        return None, idx
    if _is_seq_line(cur_content):
        return _parse_seq(tokens, idx, cur_indent)
    if _split_key_value(cur_content) is not None:
        return _parse_map(tokens, idx, cur_indent)
    raise ConfigError(f"Line {cur_line}: unexpected scalar {cur_content!r}")


def _parse_seq(tokens: list[tuple[int, str, int]], idx: int, seq_indent: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    n = len(tokens)
    while idx < n:
        ind, content, line_no = tokens[idx]
        if ind < seq_indent:
            break
        if ind > seq_indent:
            raise ConfigError(f"Line {line_no}: unexpected indentation inside list")
        if not _is_seq_line(content):
            break
        after_dash = content[1:]
        if not after_dash.strip():
            idx += 1
            if idx < n and tokens[idx][0] > seq_indent:
                val, idx = _parse_block(tokens, idx, tokens[idx][0])
            else:
                val = None
            items.append(val)
            continue

        spaces = len(after_dash) - len(after_dash.lstrip(" "))
        rest = after_dash[spaces:]
        kv = _split_key_value(rest)
        if kv is not None:
            virtual_indent = seq_indent + 1 + spaces
            synthetic = [(virtual_indent, rest, line_no)] + tokens[idx + 1 :]
            val, consumed = _parse_map(synthetic, 0, virtual_indent)
            idx = idx + consumed
            items.append(val)
            continue

        items.append(_parse_scalar(rest, line_no))
        idx += 1
    return items, idx


def _parse_map(tokens: list[tuple[int, str, int]], idx: int, map_indent: int) -> tuple[dict[str, Any], int]:
    mapping: dict[str, Any] = {}
    n = len(tokens)
    while idx < n:
        ind, content, line_no = tokens[idx]
        if ind < map_indent:
            break
        if ind > map_indent:
            raise ConfigError(f"Line {line_no}: unexpected indentation in mapping")
        if _is_seq_line(content):
            break
        kv = _split_key_value(content)
        if kv is None:
            raise ConfigError(f"Line {line_no}: expected 'key: value', got {content!r}")
        k_raw, v_raw = kv
        key = _unquote(k_raw, line_no) if k_raw[:1] in ('"', "'") else k_raw
        if not key:
            raise ConfigError(f"Line {line_no}: empty mapping key")
        idx += 1
        if v_raw:
            mapping[key] = _parse_scalar(v_raw, line_no)
        else:
            if idx < n:
                nxt_ind, nxt_content, _ = tokens[idx]
                if nxt_ind > map_indent:
                    val, idx = _parse_block(tokens, idx, nxt_ind)
                    mapping[key] = val
                elif nxt_ind == map_indent and _is_seq_line(nxt_content):
                    val, idx = _parse_seq(tokens, idx, map_indent)
                    mapping[key] = val
                else:
                    mapping[key] = None
            else:
                mapping[key] = None
    return mapping, idx


def parse_yaml_lite(text: str) -> dict[str, Any]:
    """Parse a clean YAML config subset (or JSON) using Python stdlib only."""
    stripped = text.lstrip()
    if not stripped:
        return {}
    if stripped.startswith("{"):
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"Invalid JSON config: {exc}") from exc
        if not isinstance(obj, dict):
            raise ConfigError("Top-level config must be a mapping")
        return obj
    tokens = _tokenize_yaml(text)
    if not tokens:
        return {}
    result, next_idx = _parse_block(tokens, 0, tokens[0][0])
    if next_idx < len(tokens):
        _, content, line_no = tokens[next_idx]
        raise ConfigError(f"Line {line_no}: trailing content {content!r}")
    if not isinstance(result, dict):
        raise ConfigError("Top-level config must be a YAML mapping")
    return result


def _deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in overrides.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        elif v is not None:
            out[k] = copy.deepcopy(v)
    return out


def _is_valid_pve_node(node: str) -> bool:
    return bool(node) and node not in (".", "..") and bool(PVE_NODE_RE.match(node))


def _require_pos_num(val: Any, name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or float(val) <= 0:
        raise ConfigError(f"{name} must be a positive number")
    return float(val)


def _check_token_file_perms(path_str: str) -> str | None:
    """Return an error reason if token_file exists on POSIX with group/world perms."""
    if os.name != "posix":
        return None
    try:
        st = os.stat(path_str)
    except OSError:
        return None
    if st.st_mode & 0o077:
        return "token_file permissions too permissive (require 0600 or 0400)"
    return None


def _normalize_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize config structure with safe defaults."""
    for top_key in ("collector", "sources", "extras", "ui"):
        if not isinstance(cfg.get(top_key), dict):
            raise ConfigError(f"'{top_key}' must be a mapping")
    if not isinstance(cfg.get("links"), list):
        raise ConfigError("'links' must be a list")
    for idx, lnk in enumerate(cfg["links"]):
        if not isinstance(lnk, dict):
            raise ConfigError(f"links[{idx}] must be a mapping")

    c_cfg = cfg["collector"]
    if not isinstance(c_cfg.get("output"), str) or not c_cfg["output"].strip():
        raise ConfigError("collector.output must be a non-empty string")
    _require_pos_num(c_cfg.get("timeout_s"), "collector.timeout_s")
    http_timeout = _require_pos_num(c_cfg.get("http_timeout_s"), "collector.http_timeout_s")
    mw = c_cfg.get("max_workers")
    if isinstance(mw, bool) or not isinstance(mw, int) or mw <= 0:
        raise ConfigError("collector.max_workers must be a positive integer")

    sources = cfg["sources"]
    for src_name in ("host", "proxmox", "docker", "services", "backups"):
        src = sources.get(src_name)
        if not isinstance(src, dict):
            raise ConfigError(f"sources.{src_name} must be a mapping")
        if not isinstance(src.get("enabled"), bool):
            raise ConfigError(f"sources.{src_name}.enabled must be a boolean")

    pve_cfg = sources["proxmox"]
    if not isinstance(pve_cfg.get("url"), str):
        raise ConfigError("sources.proxmox.url must be a string")
    if not isinstance(pve_cfg.get("nodes"), list) or not all(isinstance(n, str) for n in pve_cfg["nodes"]):
        raise ConfigError("sources.proxmox.nodes must be a list of strings")
    for n in pve_cfg["nodes"]:
        if n.strip() and not _is_valid_pve_node(n.strip()):
            raise ConfigError(f"sources.proxmox.nodes contains invalid node name: {n!r}")
    if pve_cfg.get("token_file") is not None and not isinstance(pve_cfg.get("token_file"), str):
        raise ConfigError("sources.proxmox.token_file must be a string or null")
    if pve_cfg.get("enabled") and pve_cfg.get("token_file"):
        perm_err = _check_token_file_perms(pve_cfg["token_file"])
        if perm_err:
            raise ConfigError(f"sources.proxmox: {perm_err}")

    for src_name in ("proxmox", "docker", "services"):
        src = sources[src_name]
        if src.get("timeout_s") is None:
            src["timeout_s"] = http_timeout
        else:
            _require_pos_num(src["timeout_s"], f"sources.{src_name}.timeout_s")

    docker_cfg = sources["docker"]
    if not isinstance(docker_cfg.get("targets"), list):
        raise ConfigError("sources.docker.targets must be a list")
    for idx, t in enumerate(docker_cfg["targets"]):
        if not isinstance(t, dict):
            raise ConfigError(f"sources.docker.targets[{idx}] must be a mapping")

    if not docker_cfg.get("targets"):
        legacy_url = docker_cfg.get("url") or docker_cfg.get("socket")
        if legacy_url:
            docker_cfg["targets"] = [
                {
                    "name": str(docker_cfg.get("name") or "docker"),
                    "url": str(legacy_url),
                    "tls_verify": bool(docker_cfg.get("tls_verify", True)),
                    "ca_path": docker_cfg.get("ca_path"),
                    "timeout_s": docker_cfg.get("timeout_s"),
                }
            ]

    svc_cfg = sources["services"]
    if not isinstance(svc_cfg.get("targets"), list):
        raise ConfigError("sources.services.targets must be a list")
    for idx, t in enumerate(svc_cfg["targets"]):
        if not isinstance(t, dict):
            raise ConfigError(f"sources.services.targets[{idx}] must be a mapping")

    bk_cfg = sources["backups"]
    _require_pos_num(bk_cfg.get("max_age_hours"), "sources.backups.max_age_hours")
    if not isinstance(bk_cfg.get("dirs"), list):
        raise ConfigError("sources.backups.dirs must be a list")
    for idx, d in enumerate(bk_cfg["dirs"]):
        if not isinstance(d, dict):
            raise ConfigError(f"sources.backups.dirs[{idx}] must be a mapping")

    ex_cfg = cfg["extras"]
    if not isinstance(ex_cfg.get("enabled"), bool):
        raise ConfigError("extras.enabled must be a boolean")
    if not isinstance(ex_cfg.get("dir"), str):
        raise ConfigError("extras.dir must be a string")
    _require_pos_num(ex_cfg.get("timeout_s"), "extras.timeout_s")
    if not isinstance(ex_cfg.get("allow"), list):
        raise ConfigError("extras.allow must be a list")
    if not isinstance(ex_cfg.get("config"), dict):
        raise ConfigError("extras.config must be a mapping")

    ui_cfg = cfg["ui"]
    if not isinstance(ui_cfg.get("pages"), list):
        raise ConfigError("ui.pages must be a list")
    if not isinstance(ui_cfg.get("hidden_pages"), list):
        raise ConfigError("ui.hidden_pages must be a list")
    if not isinstance(ui_cfg.get("colors"), dict):
        raise ConfigError("ui.colors must be a mapping")
    return cfg


def load_config(path: str | Path | None, *, missing_ok: bool = False) -> dict[str, Any]:
    """Load config.yaml (or JSON) and merge with safe defaults."""
    if path is None:
        return _normalize_config(copy.deepcopy(DEFAULT_CONFIG))
    p = Path(path)
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        if missing_ok:
            return _normalize_config(copy.deepcopy(DEFAULT_CONFIG))
        raise ConfigError(f"Config file not found: {p}") from exc
    except OSError as exc:
        raise ConfigError(f"Cannot read config file {p}: {exc}") from exc

    parsed = parse_yaml_lite(raw)
    merged = _deep_merge(DEFAULT_CONFIG, parsed)
    merged["_config_dir"] = str(p.resolve().parent)
    return _normalize_config(merged)


# ---------------------------------------------------------------------------
# Redaction (drop secret keys + scrub secret values)
# ---------------------------------------------------------------------------


def is_secret_key(key: str) -> bool:
    """Return True if a dict key name looks like it holds a secret."""
    k = str(key).strip()
    if not k:
        return False
    low = k.lower()
    if any(sub in low for sub in SECRET_KEY_SUBSTRINGS):
        return True
    camel_split = CAMEL_SPLIT_RE.sub("_", k)
    parts = [part.lower() for part in KEY_SEP_RE.split(camel_split) if part]
    return any(part in SECRET_KEY_WORDS for part in parts)


def _scrub_string(value: str, extra_secrets: tuple[str, ...]) -> str:
    for secret in extra_secrets:
        if secret and len(secret) >= 4 and secret in value:
            value = value.replace(secret, "[redacted]")
    if SECRET_VALUE_RE.search(value):
        return "[redacted]"
    return value


def redact(obj: Any, extra_secrets: list[str] | tuple[str, ...] | set[str] | None = None) -> Any:
    """Recursively drop secret-looking dict keys and scrub secret-looking values."""
    secrets = tuple(sorted({s for s in (extra_secrets or ()) if isinstance(s, str) and len(s) >= 4}, key=len, reverse=True))
    return _redact_inner(obj, secrets)


def _redact_inner(obj: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(obj, str):
        return _scrub_string(obj, secrets)
    if isinstance(obj, (list, tuple)):
        return [_redact_inner(v, secrets) for v in obj]
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            k_str = str(k)
            if is_secret_key(k_str):
                continue
            out[k_str] = _redact_inner(v, secrets)
        return out
    return obj


# ---------------------------------------------------------------------------
# Helpers: TLS, HTTP, atomic writes, URL sanitization
# ---------------------------------------------------------------------------


def _build_ssl_context(tls_verify: bool = True, ca_path: str | None = None) -> ssl.SSLContext:
    if not tls_verify:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if ca_path:
        return ssl.create_default_context(cafile=str(ca_path))
    return ssl.create_default_context()


def _strip_url_userinfo(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if not parsed.username and not parsed.password:
        return url
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port is not None else host
    return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def _sanitize_display_url(url: str) -> str:
    """Strip userinfo and sensitive query parameters from URLs stored in data.json."""
    stripped = _strip_url_userinfo(url)
    parsed = urllib.parse.urlsplit(stripped)
    if not parsed.query:
        return stripped
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    cleaned: list[tuple[str, str]] = []
    changed = False
    for k, v in pairs:
        if k.lower() in SENSITIVE_QUERY_KEYS:
            changed = True
            continue
        cleaned.append((k, v))
    if not changed:
        return stripped
    new_query = urllib.parse.urlencode(cleaned)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment))


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect policy handler blocking unauthorized schemes, downgrades, cross-host redirects, and header leaks."""

    def __init__(
        self,
        *,
        allow_redirects: bool,
        allowed_schemes: tuple[str, ...],
        block_https_downgrade: bool = True,
        allowed_host: str | None = None,
    ) -> None:
        self.allow_redirects = allow_redirects
        self.allowed_schemes = tuple(s.lower() for s in allowed_schemes)
        self.block_https_downgrade = block_https_downgrade
        self.allowed_host = allowed_host.lower() if allowed_host else None

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        if not self.allow_redirects:
            if fp is not None:
                fp.close()
            raise urllib.error.HTTPError(req.full_url, code, f"redirect disabled: {msg}", headers, None)

        old_scheme = urllib.parse.urlsplit(req.full_url).scheme.lower()
        new_parts = urllib.parse.urlsplit(newurl)
        new_scheme = new_parts.scheme.lower()
        if new_scheme not in self.allowed_schemes:
            if fp is not None:
                fp.close()
            raise urllib.error.URLError(f"disallowed redirect scheme: {new_scheme or 'none'}")
        if self.block_https_downgrade and old_scheme == "https" and new_scheme != "https":
            if fp is not None:
                fp.close()
            raise urllib.error.URLError("blocked HTTPS to HTTP redirect downgrade")

        if self.allowed_host is not None:
            new_host = (new_parts.hostname or "").lower()
            if new_host != self.allowed_host:
                return None

        clean_url = _strip_url_userinfo(newurl)
        new_req = super().redirect_request(req, fp, code, msg, headers, clean_url)
        if new_req is not None:
            for hdr_dict in (new_req.headers, new_req.unredirected_hdrs):
                for hdr_key in list(hdr_dict.keys()):
                    if hdr_key.lower() in ("authorization", "proxy-authorization", "cookie"):
                        del hdr_dict[hdr_key]
        return new_req

    def http_error_302(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
    ) -> Any:
        if not self.allow_redirects:
            return None
        if "location" in headers:
            newurl = headers["location"]
        elif "uri" in headers:
            newurl = headers["uri"]
        else:
            return None

        urlparts = urllib.parse.urlparse(newurl)
        if urlparts.scheme and urlparts.scheme.lower() not in self.allowed_schemes:
            if fp is not None:
                fp.close()
            raise urllib.error.URLError(f"disallowed redirect scheme: {urlparts.scheme.lower()}")

        if not urlparts.path and urlparts.netloc:
            urlparts = urlparts._replace(path="/")
        newurl = urllib.parse.urlunparse(urlparts)
        newurl = urllib.parse.quote(newurl, encoding="iso-8859-1", safe=string.punctuation)
        newurl = urllib.parse.urljoin(req.full_url, newurl)

        new = self.redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return None

        if hasattr(req, "redirect_dict"):
            visited = new.redirect_dict = req.redirect_dict
            if visited.get(newurl, 0) >= self.max_repeats or len(visited) >= self.max_redirections:
                if fp is not None:
                    fp.close()
                raise urllib.error.HTTPError(req.full_url, code, self.inf_msg + msg, headers, None)
        else:
            visited = new.redirect_dict = req.redirect_dict = {}
        visited[newurl] = visited.get(newurl, 0) + 1

        # Close body directly instead of stdlib's unbounded fp.read() so redirects cannot bypass size caps.
        if fp is not None:
            fp.close()

        return self.parent.open(new, timeout=getattr(req, "timeout", socket._GLOBAL_DEFAULT_TIMEOUT))

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _build_http_opener(
    *,
    ctx: ssl.SSLContext | None,
    allow_redirects: bool,
    allowed_schemes: tuple[str, ...],
    block_https_downgrade: bool = True,
    allowed_host: str | None = None,
) -> urllib.request.OpenerDirector:
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.UnknownHandler())
    opener.add_handler(urllib.request.HTTPHandler())
    opener.add_handler(urllib.request.HTTPSHandler(context=ctx))
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    opener.add_handler(
        _SafeRedirectHandler(
            allow_redirects=allow_redirects,
            allowed_schemes=allowed_schemes,
            block_https_downgrade=block_https_downgrade,
            allowed_host=allowed_host,
        )
    )
    return opener


def _read_bounded(resp: Any, max_bytes: int) -> bytes:
    data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("response too large")
    return data


def _http_get_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout_s: float = 5.0,
    tls_verify: bool = True,
    ca_path: str | None = None,
    allowed_schemes: tuple[str, ...] = ("https",),
    allow_redirects: bool = False,
) -> Any:
    parsed_url = urllib.parse.urlsplit(url)
    scheme = parsed_url.scheme.lower()
    if scheme not in allowed_schemes:
        raise ValueError(f"disallowed URL scheme: {scheme or 'none'}")
    req = urllib.request.Request(
        url,
        method="GET",
        headers={"Accept": "application/json", "User-Agent": "homelab-hub/0.1", **(headers or {})},
    )
    ctx = _build_ssl_context(tls_verify=tls_verify, ca_path=ca_path) if "https" in allowed_schemes else None
    opener = _build_http_opener(
        ctx=ctx,
        allow_redirects=allow_redirects,
        allowed_schemes=allowed_schemes,
        block_https_downgrade=True,
        allowed_host=(parsed_url.hostname or "").lower() or None if not tls_verify else None,
    )
    with opener.open(req, timeout=max(0.2, float(timeout_s))) as resp:
        raw = _read_bounded(resp, MAX_RESPONSE_BYTES)
    return json.loads(raw.decode("utf-8"))


class _UnixHTTPConnection(http.client.HTTPConnection):
    """Minimal stdlib HTTP/1.1 client over a local Unix domain socket."""

    def __init__(self, socket_path: str, timeout: float = 5.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def _unix_get_json(socket_path: str, path: str, timeout_s: float = 5.0) -> Any:
    conn = _UnixHTTPConnection(socket_path, timeout=max(0.2, float(timeout_s)))
    try:
        conn.request("GET", path, headers={"Host": "localhost", "Accept": "application/json"})
        resp = conn.getresponse()
        raw = _read_bounded(resp, MAX_RESPONSE_BYTES)
        if resp.status >= 400:
            raise urllib.error.HTTPError(f"unix://{socket_path}{path}", resp.status, resp.reason, resp.headers, None)
        return json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


def atomic_write_json(path: str | Path, data: Any, *, mode: int = 0o644, indent: int = 2) -> None:
    """Write JSON atomically via a same-directory temporary file and os.replace."""
    target = Path(path)
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=str(parent),
            prefix=f".{target.name}.tmp.",
            encoding="utf-8",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            json.dump(data, tmp, indent=indent)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


def _read_text(path: str | Path) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _cpu_sample(proc_stat_path: str | Path) -> tuple[int, int, int] | None:
    txt = _read_text(proc_stat_path)
    if not txt:
        return None
    total_all = None
    idle_all = None
    cpus = 0
    for line in txt.splitlines():
        if line.startswith("cpu "):
            vals = [int(x) for x in line.split()[1:] if x.isdigit()]
            if len(vals) >= 4:
                idle_all = vals[3] + (vals[4] if len(vals) > 4 else 0)
                total_all = sum(vals)
        elif re.match(r"^cpu\d+\s", line):
            cpus += 1
    if total_all is None or idle_all is None:
        return None
    return total_all, idle_all, cpus


def _read_hwmon_temp(sys_hwmon_glob: str) -> float | None:
    preferred: list[float] = []
    any_temps: list[float] = []
    for hw_dir in sorted(glob.glob(sys_hwmon_glob)):
        name = (_read_text(os.path.join(hw_dir, "name")) or "").strip()
        for tfile in sorted(glob.glob(os.path.join(hw_dir, "temp*_input"))):
            raw = (_read_text(tfile) or "").strip()
            if raw.lstrip("-").isdigit():
                val = int(raw) / 1000.0
                any_temps.append(val)
                if name in ("coretemp", "k10temp", "cpu_thermal", "zenpower"):
                    preferred.append(val)
    pool = preferred or any_temps
    return round(max(pool), 1) if pool else None


def collect_host(cfg: dict[str, Any], errors: list[str]) -> dict[str, Any]:
    """Collect host CPU, memory, swap, load, uptime, and temperature from /proc."""
    proc_root = str(cfg.get("proc_root") or "/proc")
    hwmon_glob = str(cfg.get("sys_hwmon_glob") or "/sys/class/hwmon/*")
    sample_delay = max(0.0, min(2.0, float(cfg.get("cpu_sample_s") if cfg.get("cpu_sample_s") is not None else 0.2)))

    uptime_txt = _read_text(os.path.join(proc_root, "uptime"))
    if uptime_txt is None:
        errors.append("host: /proc/uptime unreadable")
        uptime_s = 0
    else:
        try:
            uptime_s = int(float(uptime_txt.split()[0]))
        except (ValueError, IndexError):
            uptime_s = 0

    load_txt = _read_text(os.path.join(proc_root, "loadavg")) or "0 0 0"
    load: list[float] = []
    for tok in load_txt.split()[:3]:
        try:
            load.append(float(tok))
        except ValueError:
            load.append(0.0)
    while len(load) < 3:
        load.append(0.0)

    meminfo: dict[str, int] = {}
    for line in (_read_text(os.path.join(proc_root, "meminfo")) or "").splitlines():
        if ":" in line:
            k, rest = line.split(":", 1)
            parts = rest.strip().split()
            if parts and parts[0].isdigit():
                meminfo[k.strip()] = int(parts[0]) * 1024

    mem_total = meminfo.get("MemTotal", 0)
    mem_avail = meminfo.get(
        "MemAvailable",
        meminfo.get("MemFree", 0) + meminfo.get("Buffers", 0) + meminfo.get("Cached", 0),
    )
    mem_used = max(0, mem_total - mem_avail) if mem_total else 0
    swap_total = meminfo.get("SwapTotal", 0)
    swap_used = max(0, swap_total - meminfo.get("SwapFree", 0)) if swap_total else 0

    stat_path = os.path.join(proc_root, "stat")
    s1 = _cpu_sample(stat_path)
    if s1 and sample_delay > 0:
        time.sleep(sample_delay)
    s2 = _cpu_sample(stat_path)
    cpu_pct = 0.0
    if s1 and s2 and (s2[0] - s1[0]) > 0:
        dt = s2[0] - s1[0]
        di = s2[1] - s1[1]
        cpu_pct = round(max(0.0, min(100.0, 100.0 * (dt - di) / dt)), 1)

    cpu_count = (s2[2] if s2 and s2[2] > 0 else (s1[2] if s1 and s1[2] > 0 else 0)) or (os.cpu_count() or 1)
    hostname = str(cfg.get("hostname") or "").strip() or socket.gethostname()

    return {
        "hostname": hostname,
        "uptime_s": uptime_s,
        "load": load,
        "cpu_pct": cpu_pct,
        "cpu_count": cpu_count,
        "mem": {"total": mem_total, "used": mem_used, "available": mem_avail},
        "swap": {"total": swap_total, "used": swap_used},
        "temp_c": _read_hwmon_temp(hwmon_glob),
        "guests": [],
    }


def _resolve_proxmox_token(
    cfg: dict[str, Any],
    env: dict[str, str],
    known_secrets: list[str],
    errors: list[str] | None = None,
) -> str | None:
    token = ""
    raw_env_name = cfg.get("token_env", "PVE_API_TOKEN")
    token_env = str(raw_env_name).strip() if raw_env_name is not None else ""
    if token_env:
        token = str(env.get(token_env) or "").strip()
    if not token and cfg.get("token_file"):
        tok_path = str(cfg["token_file"])
        perm_err = _check_token_file_perms(tok_path)
        if perm_err:
            if errors is not None:
                errors.append(f"proxmox: {perm_err}")
            return None
        raw = _read_text(tok_path)
        if raw:
            token = raw.strip()
    if not token:
        return None
    raw_token = token
    if token.startswith("PVEAPIToken="):
        token = token[len("PVEAPIToken=") :]
    known_secrets.append(raw_token)
    if token != raw_token:
        known_secrets.append(token)
    if "=" in token:
        known_secrets.append(token.rsplit("=", 1)[1])
    return token


def collect_proxmox(
    cfg: dict[str, Any],
    errors: list[str],
    known_secrets: list[str],
    *,
    env: dict[str, str] | None = None,
    deadline: float | None = None,
    http_get_json: Any = _http_get_json,
) -> dict[str, Any]:
    """Collect Proxmox nodes, guests (LXC/QEMU), and storage pools via PVEAuditor HTTPS API."""
    base_url = str(cfg.get("url") or "").strip().rstrip("/")
    if not base_url:
        errors.append("proxmox: missing url")
        return {"nodes": [], "guests": [], "storage": []}
    parsed_pve = urllib.parse.urlsplit(base_url)
    if parsed_pve.username or parsed_pve.password:
        errors.append("proxmox: disallowed userinfo in url")
        return {"nodes": [], "guests": [], "storage": []}

    token = _resolve_proxmox_token(cfg, env if env is not None else dict(os.environ), known_secrets, errors)
    if not token:
        if not any(e.startswith("proxmox: token_file") for e in errors):
            errors.append("proxmox: missing API token")
        return {"nodes": [], "guests": [], "storage": []}

    tls_verify = bool(cfg.get("tls_verify", True))
    ca_path = str(cfg["ca_path"]) if cfg.get("ca_path") else None
    req_timeout = float(cfg.get("timeout_s") or 5.0)
    headers = {"Authorization": f"PVEAPIToken={token}"}

    def get_pve(api_path: str) -> Any:
        timeout = req_timeout
        if deadline is not None:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("collector budget exceeded")
            timeout = min(timeout, rem)
        payload = http_get_json(
            f"{base_url}{api_path}",
            headers=headers,
            timeout_s=timeout,
            tls_verify=tls_verify,
            ca_path=ca_path,
            allowed_schemes=("https",),
        )
        if isinstance(payload, dict) and "data" in payload:
            return payload["data"]
        return payload

    configured_nodes = [str(n) for n in (cfg.get("nodes") or []) if str(n).strip()]
    nodes_out: list[dict[str, Any]] = []
    guests_out: list[dict[str, Any]] = []
    storage_out: list[dict[str, Any]] = []

    try:
        nodes_raw = get_pve("/api2/json/nodes") or []
    except urllib.error.HTTPError as exc:
        errors.append(f"proxmox: HTTP {exc.code}")
        return {"nodes": [], "guests": [], "storage": []}
    except (urllib.error.URLError, ssl.SSLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
        errors.append(f"proxmox: {type(exc).__name__}")
        return {"nodes": [], "guests": [], "storage": []}

    node_rows = [row for row in nodes_raw if isinstance(row, dict) and row.get("node")]
    if configured_nodes:
        wanted = set(configured_nodes)
        node_names = [n for n in configured_nodes if n]
        by_name = {str(r["node"]): r for r in node_rows}
    else:
        node_names = [str(r["node"]) for r in node_rows]
        by_name = {str(r["node"]): r for r in node_rows}

    include_lxc = bool(cfg.get("include_lxc", True))
    include_qemu = bool(cfg.get("include_qemu", True))
    include_storage = bool(cfg.get("include_storage", True))

    for node in node_names:
        if not _is_valid_pve_node(node):
            errors.append("proxmox: invalid node name")
            continue
        quoted_node = urllib.parse.quote(node, safe="")
        summary = by_name.get(node, {})
        node_info: dict[str, Any] = {
            "node": node,
            "status": str(summary.get("status") or "unknown"),
            "cpu_pct": round(float(summary.get("cpu") or 0.0) * 100.0, 1),
            "cpu_count": int(summary.get("maxcpu") or 0),
            "mem": {
                "used": int(summary.get("mem") or 0),
                "total": int(summary.get("maxmem") or 0),
            },
            "uptime_s": int(summary.get("uptime") or 0),
        }

        try:
            st = get_pve(f"/api2/json/nodes/{quoted_node}/status")
            if isinstance(st, dict):
                mem_obj = st.get("memory") if isinstance(st.get("memory"), dict) else {}
                swap_obj = st.get("swap") if isinstance(st.get("swap"), dict) else {}
                cpuinfo = st.get("cpuinfo") if isinstance(st.get("cpuinfo"), dict) else {}
                if st.get("cpu") is not None:
                    node_info["cpu_pct"] = round(float(st.get("cpu") or 0.0) * 100.0, 1)
                if cpuinfo.get("cpus"):
                    node_info["cpu_count"] = int(cpuinfo["cpus"])
                if mem_obj.get("total"):
                    mem_total = int(mem_obj.get("total") or 0)
                    mem_used = int(mem_obj.get("used") or 0)
                    mem_avail = int(mem_obj.get("free") or max(0, mem_total - mem_used))
                    node_info["mem"] = {"total": mem_total, "used": mem_used, "available": mem_avail}
                if swap_obj:
                    node_info["swap"] = {
                        "total": int(swap_obj.get("total") or 0),
                        "used": int(swap_obj.get("used") or 0),
                    }
                if st.get("uptime") is not None:
                    node_info["uptime_s"] = int(st.get("uptime") or 0)
                if isinstance(st.get("loadavg"), list):
                    node_info["load"] = [float(x) for x in st["loadavg"][:3]]
                if node_info["status"] == "unknown":
                    node_info["status"] = "online"
        except Exception as exc:
            errors.append(f"proxmox/{node}/status: {type(exc).__name__}")

        nodes_out.append(node_info)

        for kind, enabled in (("lxc", include_lxc), ("qemu", include_qemu)):
            if not enabled:
                continue
            try:
                rows = get_pve(f"/api2/json/nodes/{quoted_node}/{kind}") or []
                for g in rows:
                    if not isinstance(g, dict) or g.get("vmid") is None:
                        continue
                    guests_out.append({
                        "vmid": int(g["vmid"]),
                        "name": str(g.get("name") or f"{kind}-{g['vmid']}"),
                        "status": str(g.get("status") or "unknown"),
                        "type": kind,
                        "node": node,
                    })
            except Exception as exc:
                errors.append(f"proxmox/{node}/{kind}: {type(exc).__name__}")

        if include_storage:
            try:
                pools = get_pve(f"/api2/json/nodes/{quoted_node}/storage") or []
                for p in pools:
                    if not isinstance(p, dict) or not p.get("storage"):
                        continue
                    total = int(p.get("total") or 0)
                    used = int(p.get("used") or 0)
                    avail = int(p.get("avail") or 0)
                    if p.get("used_fraction") is not None:
                        pct = round(float(p["used_fraction"]) * 100.0, 2)
                    elif total > 0:
                        pct = round(100.0 * used / total, 2)
                    else:
                        pct = 0.0
                    storage_out.append({
                        "name": str(p["storage"]),
                        "type": str(p.get("type") or "unknown"),
                        "status": "active" if p.get("active", 1) else "inactive",
                        "total": total,
                        "used": used,
                        "avail": avail,
                        "pct": pct,
                        "node": node,
                    })
            except Exception as exc:
                errors.append(f"proxmox/{node}/storage: {type(exc).__name__}")

    guests_out.sort(key=lambda g: g["vmid"])
    return {"nodes": nodes_out, "guests": guests_out, "storage": storage_out}


def _extract_health(status: str) -> str | None:
    m = HEALTH_RE.search(status or "")
    return m.group(1) if m else None


def collect_docker(
    cfg: dict[str, Any],
    errors: list[str],
    *,
    deadline: float | None = None,
    unix_get_json: Any = _unix_get_json,
    http_get_json: Any = _http_get_json,
) -> list[dict[str, Any]]:
    """Collect read-only container summaries via local Docker socket or socket-proxy URL."""
    containers: list[dict[str, Any]] = []
    default_timeout = float(cfg.get("timeout_s") or 5.0)
    default_verify = bool(cfg.get("tls_verify", True))
    default_ca = cfg.get("ca_path")

    for target in cfg.get("targets") or []:
        if not isinstance(target, dict):
            continue
        label = str(target.get("name") or "docker")
        raw_url = str(target.get("url") or target.get("socket") or "").strip()
        if not raw_url:
            continue
        if deadline is not None and time.monotonic() >= deadline:
            errors.append(f"docker/{label}: timeout")
            break

        timeout = float(target.get("timeout_s") or default_timeout)
        if deadline is not None:
            timeout = max(0.2, min(timeout, deadline - time.monotonic()))

        try:
            if raw_url.startswith("/") or raw_url.startswith("unix://"):
                sock_path = raw_url[len("unix://") :] if raw_url.startswith("unix://") else raw_url
                rows = unix_get_json(sock_path, "/containers/json?all=1", timeout_s=timeout)
            else:
                parsed_docker = urllib.parse.urlsplit(raw_url)
                if parsed_docker.username or parsed_docker.password:
                    errors.append(f"docker/{label}: disallowed userinfo in url")
                    continue
                base = raw_url.rstrip("/")
                verify = bool(target.get("tls_verify", default_verify))
                ca = str(target["ca_path"]) if target.get("ca_path") else (str(default_ca) if default_ca else None)
                rows = http_get_json(
                    f"{base}/containers/json?all=1",
                    timeout_s=timeout,
                    tls_verify=verify,
                    ca_path=ca,
                    allowed_schemes=("http", "https"),
                )
        except urllib.error.HTTPError as exc:
            errors.append(f"docker/{label}: HTTP {exc.code}")
            continue
        except (OSError, ssl.SSLError, TimeoutError, ValueError, json.JSONDecodeError, urllib.error.URLError) as exc:
            errors.append(f"docker/{label}: {type(exc).__name__}")
            continue

        if not isinstance(rows, list):
            errors.append(f"docker/{label}: bad json")
            continue

        for c in rows:
            if not isinstance(c, dict):
                continue
            names = c.get("Names") or []
            if isinstance(names, list) and names:
                cname = str(names[0]).lstrip("/")
            else:
                cname = str(c.get("Name") or c.get("Id") or "")[:12]
            status = str(c.get("Status") or "")
            containers.append({
                "ct": label,
                "name": cname,
                "image": str(c.get("Image") or ""),
                "state": str(c.get("State") or ""),
                "status": status,
                "health": _extract_health(status),
            })

    return containers


def _check_single_service(
    target: dict[str, Any],
    default_timeout: float,
    default_verify: bool,
    default_ca: str | None,
    deadline: float | None,
) -> dict[str, Any]:
    name = str(target.get("name") or target.get("url") or "service")
    raw_url = str(target.get("url") or "").strip()
    safe_url = _strip_url_userinfo(raw_url)
    display_url = _sanitize_display_url(raw_url)
    scope = str(target.get("scope") or "lan")
    method = str(target.get("method") or "GET").upper()
    if method not in ("GET", "HEAD"):
        method = "GET"

    parsed = urllib.parse.urlsplit(raw_url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return {"name": name, "url": display_url, "scope": scope, "ok": False, "code": None, "ms": 0}

    timeout = float(target.get("timeout_s") or default_timeout)
    if deadline is not None:
        rem = deadline - time.monotonic()
        if rem <= 0:
            return {"name": name, "url": display_url, "scope": scope, "ok": False, "code": None, "ms": 0}
        timeout = max(0.2, min(timeout, rem))

    verify = bool(target.get("tls_verify", default_verify))
    ca = str(target["ca_path"]) if target.get("ca_path") else (str(default_ca) if default_ca else None)
    expected = target.get("expected_status")
    if isinstance(expected, int):
        expected_set = {expected}
    elif isinstance(expected, list):
        expected_set = {int(x) for x in expected if isinstance(x, (int, str)) and str(x).isdigit()}
    else:
        expected_set = None

    allow_redirects = not bool(expected_set and (expected_set & {301, 302, 303, 307, 308}))
    t0 = time.monotonic()
    req = urllib.request.Request(safe_url, method=method, headers={"User-Agent": "homelab-hub/0.1"})
    ctx = _build_ssl_context(tls_verify=verify, ca_path=ca)
    opener = _build_http_opener(
        ctx=ctx,
        allow_redirects=allow_redirects,
        allowed_schemes=("http", "https"),
        block_https_downgrade=True,
        allowed_host=(parsed.hostname or "").lower(),
    )
    code: int | None = None
    ok = False
    try:
        with opener.open(req, timeout=timeout) as resp:
            code = int(getattr(resp, "status", 200))
            if method == "GET":
                resp.read(MAX_SERVICE_BODY_BYTES)
            ok = (code in expected_set) if expected_set is not None else (200 <= code < 400)
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
        ok = (code in expected_set) if expected_set is not None else (200 <= code < 400)
        exc.close()
    except (urllib.error.URLError, ssl.SSLError, TimeoutError, OSError, ValueError):
        code = None
        ok = False
    ms = int((time.monotonic() - t0) * 1000)
    return {"name": name, "url": display_url, "scope": scope, "ok": ok, "code": code, "ms": ms}


def _failed_service_result(target: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": str(target.get("name") or target.get("url") or "service"),
        "url": _sanitize_display_url(str(target.get("url") or "")),
        "scope": str(target.get("scope") or "lan"),
        "ok": False,
        "code": None,
        "ms": 0,
    }


def collect_services(
    cfg: dict[str, Any],
    *,
    max_workers: int = 8,
    deadline: float | None = None,
    checker: Any = None,
) -> list[dict[str, Any]]:
    """Run bounded HTTP(S) checks against configured service targets using daemon workers."""
    targets = [t for t in (cfg.get("targets") or []) if isinstance(t, dict) and t.get("url")]
    if not targets:
        return []

    default_timeout = float(cfg.get("timeout_s") or 5.0)
    default_verify = bool(cfg.get("tls_verify", True))
    default_ca = str(cfg["ca_path"]) if cfg.get("ca_path") else None

    workers = max(1, min(int(max_workers), len(targets)))
    work_q: queue.Queue[tuple[int, dict[str, Any]]] = queue.Queue()
    for idx, t in enumerate(targets):
        work_q.put((idx, t))
    done_q: queue.Queue[tuple[int, dict[str, Any]]] = queue.Queue()

    def _worker() -> None:
        while True:
            try:
                idx, t = work_q.get_nowait()
            except queue.Empty:
                return
            try:
                if checker is not None:
                    res = checker(t)
                else:
                    res = _check_single_service(t, default_timeout, default_verify, default_ca, deadline)
            except Exception:
                res = _failed_service_result(t)
            done_q.put((idx, res))

    for _ in range(workers):
        threading.Thread(target=_worker, daemon=True).start()

    max_target_timeout = max(float(t.get("timeout_s") or default_timeout) for t in targets)
    wait_deadline = deadline if deadline is not None else (time.monotonic() + max(default_timeout, max_target_timeout) + 2.0)

    results: list[dict[str, Any] | None] = [None] * len(targets)
    received = 0
    while received < len(targets):
        rem = wait_deadline - time.monotonic()
        if rem <= 0:
            break
        try:
            idx, res = done_q.get(timeout=rem)
        except queue.Empty:
            break
        results[idx] = res
        received += 1

    return [
        res if res is not None else _failed_service_result(targets[idx])
        for idx, res in enumerate(results)
    ]


def collect_backups(
    cfg: dict[str, Any],
    now_dt: datetime,
    errors: list[str],
) -> dict[str, Any]:
    """Check newest file (or snapshot directory) age in each configured backup directory."""
    default_max_age = float(cfg.get("max_age_hours") or 30.0)
    now_ts = now_dt.timestamp()
    items: list[dict[str, Any]] = []

    for entry_cfg in cfg.get("dirs") or []:
        if not isinstance(entry_cfg, dict):
            continue
        raw_path = str(entry_cfg.get("path") or "").strip()
        if not raw_path:
            continue
        name = str(entry_cfg.get("name") or Path(raw_path).name or "backups")
        pattern = str(entry_cfg.get("pattern") or "*")
        include_dirs = bool(entry_cfg.get("include_dirs", False))
        max_age_h = float(entry_cfg.get("max_age_hours") or default_max_age)

        newest_name: str | None = None
        newest_mtime: float | None = None
        newest_size: int | None = None

        try:
            with os.scandir(raw_path) as it:
                for de in it:
                    if de.name.startswith(".") and not pattern.startswith("."):
                        continue
                    if not fnmatch.fnmatch(de.name, pattern):
                        continue
                    try:
                        is_file = de.is_file(follow_symlinks=False)
                        is_dir = de.is_dir(follow_symlinks=False)
                        if not (is_file or (include_dirs and is_dir)):
                            continue
                        st = de.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if newest_mtime is None or st.st_mtime > newest_mtime:
                        newest_mtime = st.st_mtime
                        newest_name = de.name
                        newest_size = st.st_size if is_file else None
        except OSError as exc:
            errors.append(f"backups/{name}: {type(exc).__name__}")
            items.append({
                "name": name,
                "newest": None,
                "newest_at": None,
                "age_h": None,
                "size": None,
                "offsite": False,
                "offsite_at": None,
                "ok": False,
            })
            continue

        if newest_mtime is None:
            items.append({
                "name": name,
                "newest": None,
                "newest_at": None,
                "age_h": None,
                "size": None,
                "offsite": False,
                "offsite_at": None,
                "ok": False,
            })
            continue

        age_h = round(max(0.0, (now_ts - newest_mtime) / 3600.0), 1)
        items.append({
            "name": name,
            "newest": newest_name,
            "newest_at": datetime.fromtimestamp(newest_mtime, tz=now_dt.tzinfo).isoformat(timespec="seconds"),
            "age_h": age_h,
            "size": newest_size,
            "offsite": False,
            "offsite_at": None,
            "ok": age_h <= max_age_h,
        })

    return {"items": items, "restic": {"configured": False, "note": "not configured"}}


def collect_extras(
    cfg: dict[str, Any],
    *,
    config_dir: str,
    now_iso: str,
    errors: list[str],
    deadline: float | None = None,
) -> dict[str, Any]:
    """Load and run optional extras plugins (strictly disabled by default)."""
    if not bool(cfg.get("enabled", False)):
        return {}

    raw_dir = str(cfg.get("dir") or "./extras")
    extras_path = Path(raw_dir)
    if not extras_path.is_absolute():
        extras_path = Path(config_dir) / extras_path

    if not extras_path.is_dir():
        errors.append("extras: directory not found")
        return {}

    allow = {str(x).strip() for x in (cfg.get("allow") or []) if str(x).strip()}
    plugin_timeout = float(cfg.get("timeout_s") or 5.0)
    plugin_cfgs = cfg.get("config") if isinstance(cfg.get("config"), dict) else {}
    out: dict[str, Any] = {}

    extras_root = extras_path.resolve()
    for py_file in sorted(extras_path.glob("*.py")):
        stem = py_file.stem
        if stem.startswith("_"):
            continue
        if allow and stem not in allow:
            continue
        if py_file.is_symlink():
            errors.append(f"extras/{stem}: symlink skipped")
            continue
        try:
            resolved = py_file.resolve()
        except OSError:
            errors.append(f"extras/{stem}: resolve failed")
            continue
        if not resolved.is_relative_to(extras_root) or not resolved.is_file():
            errors.append(f"extras/{stem}: path outside extras dir")
            continue
        if deadline is not None and time.monotonic() >= deadline:
            errors.append("extras: timeout")
            break

        rem = (deadline - time.monotonic()) if deadline is not None else plugin_timeout
        timeout = max(0.2, min(plugin_timeout, rem))

        def _load_and_run(
            mod_stem: str = stem,
            mod_path: Path = resolved,
            mod_timeout: float = timeout,
            mod_cfg: Any = copy.deepcopy(plugin_cfgs.get(stem, {})),
        ) -> Any:
            spec = importlib.util.spec_from_file_location(f"homelab_hub_extra_{mod_stem}", str(mod_path))
            if spec is None or spec.loader is None:
                raise ImportError("load failed")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            collect_fn = getattr(mod, "collect", None)
            if not callable(collect_fn):
                raise AttributeError("missing collect(context)")
            context = {
                "now": now_iso,
                "timeout_s": mod_timeout,
                "config": mod_cfg,
            }
            return collect_fn(context)

        try:
            result_box: dict[str, Any] = {}

            def _run_plugin() -> None:
                try:
                    result_box["res"] = _load_and_run()
                except Exception as exc:
                    result_box["exc"] = exc

            thread = threading.Thread(target=_run_plugin, daemon=True)
            thread.start()
            thread.join(timeout=timeout)
            if thread.is_alive():
                errors.append(f"extras/{stem}: timeout")
                continue
            if "exc" in result_box:
                raise result_box["exc"]
            res = result_box.get("res")

            if res is not None:
                out[stem] = res
        except Exception as exc:
            errors.append(f"extras/{stem}: {type(exc).__name__}")

    return out


# ---------------------------------------------------------------------------
# Orchestrator & CLI
# ---------------------------------------------------------------------------


KNOWN_UI_PAGES = (
    "overview",
    "services",
    "storage",
    "backups",
    "skills",
    "jobs",
    "ci",
    "log",
)


def _has_extra_section(extras: dict[str, Any], names: tuple[str, ...]) -> bool:
    for name in names:
        if name in extras and bool(extras[name]):
            return True
    for val in extras.values():
        if isinstance(val, dict):
            for name in names:
                if name in val and bool(val[name]):
                    return True
    return False


def _build_ui_payload(
    ui_cfg: dict[str, Any],
    sources_enabled: dict[str, bool],
) -> dict[str, Any]:
    """Build the data.json['ui'] block from config.yaml and enabled sources."""
    colors: dict[str, str] = {}
    for src in (ui_cfg.get("theme"), ui_cfg.get("colors")):
        if isinstance(src, dict):
            for k, v in src.items():
                if isinstance(v, str) and v.strip():
                    colors[str(k).strip()] = v.strip()
    if isinstance(ui_cfg.get("accent"), str) and ui_cfg["accent"].strip():
        colors["accent"] = ui_cfg["accent"].strip()

    hidden = {
        str(p).strip().lower()
        for p in (ui_cfg.get("hidden_pages") or [])
        if str(p).strip()
    }
    page_enabled = {
        "overview": True,
        "services": sources_enabled["services"] or sources_enabled["docker"],
        "storage": sources_enabled["storage"],
        "backups": sources_enabled["backups"],
        "skills": sources_enabled["skills"],
        "jobs": sources_enabled["jobs"],
        "ci": sources_enabled["ci"],
        "log": True,
    }

    raw_pages = ui_cfg.get("pages")
    if not isinstance(raw_pages, list) or not raw_pages:
        raw_pages = list(KNOWN_UI_PAGES)

    pages_out: list[str | dict[str, str]] = []
    seen_pages: set[str] = set()
    for entry in raw_pages:
        if isinstance(entry, dict):
            pid = str(entry.get("id") or entry.get("route") or "").strip().lower()
            custom_label = str(entry.get("label") or "").strip() or None
        else:
            pid = str(entry).strip().lower()
            custom_label = None
        if not pid or pid in seen_pages or pid not in page_enabled:
            continue
        if pid in hidden or not page_enabled[pid]:
            continue
        seen_pages.add(pid)
        pages_out.append({"id": pid, "label": custom_label} if custom_label else pid)

    if not pages_out:
        pages_out = ["overview"]

    title = str(ui_cfg.get("title") or "Homelab Hub").strip() or "Homelab Hub"
    try:
        refresh_s = max(5, min(3600, int(float(ui_cfg.get("refresh_s") or 60))))
    except (TypeError, ValueError):
        refresh_s = 60
    try:
        stale_after_s = max(30, int(float(ui_cfg.get("stale_after_s") or 900)))
    except (TypeError, ValueError):
        stale_after_s = 900

    return {
        "title": title,
        "refresh_s": refresh_s,
        "stale_after_s": stale_after_s,
        "colors": colors,
        "pages": pages_out,
        "sources": sources_enabled,
    }


def build_data(
    config: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
    env: dict[str, str] | None = None,
    proxmox_http_get: Any = _http_get_json,
    docker_unix_get: Any = _unix_get_json,
    docker_http_get: Any = _http_get_json,
    service_checker: Any = None,
) -> dict[str, Any]:
    """Run enabled sources within a bounded runtime and return redacted payload."""
    t_start = time.monotonic()
    cfg = _normalize_config(_deep_merge(DEFAULT_CONFIG, config or {}))
    c_cfg = cfg["collector"]
    total_timeout = max(1.0, float(c_cfg.get("timeout_s") or 25.0))
    deadline = t_start + total_timeout
    max_workers = max(1, min(32, int(c_cfg.get("max_workers") or 8)))

    now_dt = now or datetime.now().astimezone()
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    now_iso = now_dt.isoformat(timespec="seconds")

    errors: list[str] = []
    known_secrets: list[str] = []
    sources_cfg = cfg["sources"]

    # 1. Host (/proc)
    if bool(sources_cfg["host"].get("enabled", True)):
        host = collect_host(sources_cfg["host"], errors)
    else:
        host = {
            "hostname": str(sources_cfg["host"].get("hostname") or socket.gethostname()),
            "uptime_s": 0,
            "load": [0.0, 0.0, 0.0],
            "cpu_pct": 0.0,
            "cpu_count": 1,
            "mem": {"total": 0, "used": 0, "available": 0},
            "swap": {"total": 0, "used": 0},
            "temp_c": None,
            "guests": [],
        }

    # 2. Proxmox (HTTPS API)
    pve_data: dict[str, Any] = {"nodes": [], "guests": [], "storage": []}
    if bool(sources_cfg["proxmox"].get("enabled", False)):
        if time.monotonic() < deadline:
            pve_data = collect_proxmox(
                sources_cfg["proxmox"],
                errors,
                known_secrets,
                env=env,
                deadline=deadline,
                http_get_json=proxmox_http_get,
            )
            host["guests"] = pve_data["guests"]
            if not bool(sources_cfg["host"].get("enabled", True)) and pve_data["nodes"]:
                n0 = pve_data["nodes"][0]
                host["hostname"] = str(sources_cfg["host"].get("hostname") or n0.get("node") or host["hostname"])
                host["cpu_pct"] = n0.get("cpu_pct", 0.0)
                host["cpu_count"] = n0.get("cpu_count", 1)
                host["uptime_s"] = n0.get("uptime_s", 0)
                if isinstance(n0.get("mem"), dict):
                    host["mem"] = n0["mem"]
                if isinstance(n0.get("swap"), dict):
                    host["swap"] = n0["swap"]
                if isinstance(n0.get("load"), list):
                    host["load"] = n0["load"]
        else:
            errors.append("proxmox: runtime budget exceeded")

    # 3. Docker (socket or socket-proxy)
    containers: list[dict[str, Any]] = []
    if bool(sources_cfg["docker"].get("enabled", False)):
        if time.monotonic() < deadline:
            containers = collect_docker(
                sources_cfg["docker"],
                errors,
                deadline=deadline,
                unix_get_json=docker_unix_get,
                http_get_json=docker_http_get,
            )
        else:
            errors.append("docker: runtime budget exceeded")

    # 4. Services (HTTP checks)
    urls: list[dict[str, Any]] = []
    if bool(sources_cfg["services"].get("enabled", True)):
        if time.monotonic() < deadline:
            urls = collect_services(
                sources_cfg["services"],
                max_workers=max_workers,
                deadline=deadline,
                checker=service_checker,
            )
        else:
            errors.append("services: runtime budget exceeded")

    # 5. Backups (dir age)
    if bool(sources_cfg["backups"].get("enabled", True)):
        backups = collect_backups(sources_cfg["backups"], now_dt, errors)
    else:
        backups = {"items": [], "restic": {"configured": False, "note": "disabled"}}

    # 6. Extras plugins (off by default)
    config_dir = str(cfg.get("_config_dir") or os.getcwd())
    extras = collect_extras(
        cfg["extras"],
        config_dir=config_dir,
        now_iso=now_iso,
        errors=errors,
        deadline=deadline,
    )

    links = [
        {"name": str(lnk["name"]), "url": _sanitize_display_url(str(lnk["url"]))}
        for lnk in (cfg.get("links") or [])
        if isinstance(lnk, dict) and lnk.get("name") and lnk.get("url")
    ]

    sources_enabled = {
        "host": bool(sources_cfg["host"].get("enabled", True)),
        "proxmox": bool(sources_cfg["proxmox"].get("enabled", False)),
        "docker": bool(sources_cfg["docker"].get("enabled", False)),
        "services": bool(sources_cfg["services"].get("enabled", True)),
        "storage": (
            (bool(sources_cfg["proxmox"].get("enabled", False)) and bool(sources_cfg["proxmox"].get("include_storage", True)))
            or bool(pve_data["storage"])
        ),
        "backups": bool(sources_cfg["backups"].get("enabled", True)),
        "extras": bool(cfg["extras"].get("enabled", False)),
        "skills": _has_extra_section(extras, ("skills",)),
        "jobs": _has_extra_section(extras, ("cron", "jobs")),
        "ci": _has_extra_section(extras, ("github", "ci")),
        "quota": _has_extra_section(extras, ("quota",)),
    }
    ui_payload = _build_ui_payload(cfg.get("ui") or {}, sources_enabled)

    payload: dict[str, Any] = {
        "generated_at": now_iso,
        "ui": ui_payload,
        "collector": {
            "seconds": round(time.monotonic() - t_start, 2),
            "errors": errors,
        },
        "host": host,
        "proxmox": {"nodes": pve_data["nodes"]},
        "storage": {
            "disks": [],
            "pvesm": pve_data["storage"],
            "lvs": [],
        },
        "services": {
            "containers": containers,
            "urls": urls,
        },
        "backups": backups,
        "links": links,
        "extras": extras,
    }
    return redact(payload, extra_secrets=known_secrets)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Collect Homelab Hub status into data.json.")
    ap.add_argument(
        "--config",
        default=None,
        help="Path to config.yaml (defaults to ./config.yaml if present, else safe defaults).",
    )
    ap.add_argument(
        "--out",
        default=None,
        help="Output JSON path (overrides collector.output in config.yaml).",
    )
    ap.add_argument(
        "--check-config",
        action="store_true",
        help="Validate config.yaml and exit without collecting.",
    )
    args = ap.parse_args(argv)

    try:
        if args.config is not None:
            cfg = load_config(args.config, missing_ok=False)
        elif "HOMELAB_HUB_CONFIG" in os.environ and os.environ["HOMELAB_HUB_CONFIG"].strip():
            cfg = load_config(os.environ["HOMELAB_HUB_CONFIG"].strip(), missing_ok=False)
        else:
            cfg = load_config("config.yaml", missing_ok=True)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1

    if args.check_config:
        return 0

    out_path = args.out or str(cfg["collector"].get("output") or "./data.json")
    data = build_data(cfg)
    atomic_write_json(out_path, data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

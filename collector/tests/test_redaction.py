"""Tests guaranteeing no token/password/secret/key values ever reach output."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

COLLECTOR_DIR = Path(__file__).resolve().parents[1]
if str(COLLECTOR_DIR) not in sys.path:
    sys.path.insert(0, str(COLLECTOR_DIR))

import homelab_hub_collect as mod  # noqa: E402


class TestRedaction(unittest.TestCase):
    def test_drops_secret_keys_and_preserves_safe_keys(self) -> None:
        sample = {
            "hostname": "pve1",
            "token": "tok-1",
            "api_token": "tok-2",
            "pveToken": "tok-3",
            "password": "pw-1",
            "db_passwd": "pw-2",
            "userPwd": "pw-3",
            "secret": "sec-1",
            "clientSecret": "sec-2",
            "key": "key-1",
            "api_key": "key-2",
            "apiKey": "key-3",
            "ssh_key": "key-4",
            "private_key": "key-5",
            "authorization": "Bearer xyz",
            "credentials": {"username": "admin", "passphrase": "abc"},
            "nested": [
                {"name": "web-app", "auth_header": "Basic abc", "ok": True},
            ],
        }
        cleaned = mod.redact(sample)
        self.assertEqual(cleaned["hostname"], "pve1")
        self.assertEqual(cleaned["nested"], [{"name": "web-app", "ok": True}])
        serialized = json.dumps(cleaned)
        for forbidden in (
            "tok-1",
            "tok-2",
            "tok-3",
            "pw-1",
            "pw-2",
            "pw-3",
            "sec-1",
            "sec-2",
            "key-1",
            "key-2",
            "key-3",
            "key-4",
            "key-5",
            "Bearer",
            "Basic",
            "credentials",
            "password",
            "secret",
            "token",
        ):
            self.assertNotIn(forbidden, serialized)

    def test_scrubs_secret_values_under_benign_keys(self) -> None:
        sample = {
            "notes": [
                "ghp_1234567890abcdef123456",
                "github_pat_1234567890abcdef",
                "glpat-1234567890abcdefgh",
                "sk-proj1234567890abcdef",
                "AKIA1234567890ABCDEF",
                "ASIA1234567890ABCDEF",
                "tskey-auth-abcdef123456",
                "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sig_part_abc123",
                "PVEAPIToken=hub@pve!col=deadbeef-0000",
                "Bearer supersecretvalue123",
                "https://admin:hunter2@web-app.example.lan/path",
                "https://onlysecret@web-app.example.lan/path",
                "https://web-app.example.lan/hook?key=secret123",
                "https://web-app.example.lan/hook?foo=1&auth=secret123",
                "https://web-app.example.lan/hook?sig=abcdef123456",
                "-----BEGIN RSA PRIVATE KEY-----\nMIIE...",
                "-----BEGIN PGP PRIVATE KEY BLOCK-----\nlQOY...",
                "token=my_inline_secret",
                "password=my_inline_pw",
            ],
            "safe_msg": "All systems operational on pve1",
        }
        cleaned = mod.redact(sample)
        for item in cleaned["notes"]:
            self.assertEqual(item, "[redacted]")
        self.assertEqual(cleaned["safe_msg"], "All systems operational on pve1")

    def test_strip_url_userinfo_ipv6_and_query_sanitization(self) -> None:
        self.assertEqual(
            mod._strip_url_userinfo("http://user:pw@[::1]:8080/health?v=1"),
            "http://[::1]:8080/health?v=1",
        )
        self.assertEqual(
            mod._strip_url_userinfo("http://[::1]:8080/health"),
            "http://[::1]:8080/health",
        )
        self.assertEqual(
            mod._sanitize_display_url("https://user:pw@[::1]:8443/hook?v=1&key=secret&auth=tok&sig=xyz"),
            "https://[::1]:8443/hook?v=1",
        )

    def test_pve_api_token_prefix_redacts_bare_uuid(self) -> None:
        bare_uuid = "deadbeef-cafe-1234-5678-000011112222"
        prefixed = f"PVEAPIToken=hub@pve!col={bare_uuid}"

        def fake_pve_get(url, **kwargs):
            raise ValueError(f"leak {bare_uuid}")

        cfg = {
            "sources": {
                "host": {"enabled": False, "hostname": "pve1"},
                "proxmox": {
                    "enabled": True,
                    "url": "https://pve1.example.lan:8006",
                    "token_env": "PVE_API_TOKEN",
                },
                "services": {"enabled": False, "targets": []},
                "backups": {"enabled": False, "dirs": []},
            },
            "extras": {"enabled": False},
        }
        payload = mod.build_data(
            cfg,
            env={"PVE_API_TOKEN": prefixed},
            proxmox_http_get=fake_pve_get,
        )
        raw_json = json.dumps(payload)
        self.assertNotIn(bare_uuid, raw_json)
        self.assertNotIn(prefixed, raw_json)

    def test_known_secrets_scrubbed_even_without_prefix(self) -> None:
        raw_secret = "9f86d081-demo-secret-uuid-0000"
        cleaned = mod.redact(
            {"error": f"request failed using {raw_secret} on pve1"},
            extra_secrets=[raw_secret],
        )
        self.assertNotIn(raw_secret, cleaned["error"])
        self.assertIn("[redacted]", cleaned["error"])

    def test_end_to_end_build_data_never_emits_secrets(self) -> None:
        pve_secret = "super-secret-pve-uuid-1234"
        pve_token = f"hub@pve!collector={pve_secret}"

        with tempfile.TemporaryDirectory() as td:
            extras_dir = Path(td) / "extras"
            extras_dir.mkdir()
            (extras_dir / "leaky.py").write_text(
                (
                    "def collect(context):\n"
                    "    return {\n"
                    "        'status': 'ok',\n"
                    "        'token': 'plugin-tok-val',\n"
                    "        'password': 'plugin-pw-val',\n"
                    "        'secret': 'plugin-sec-val',\n"
                    "        'api_key': 'plugin-key-val',\n"
                    "        'key': 'plugin-raw-key',\n"
                    "        'msg': 'leaked Bearer abcdefgh123456',\n"
                    "    }\n"
                ),
                encoding="utf-8",
            )

            def fake_pve_get(url, **kwargs):
                raise ValueError(f"unexpected {pve_secret}")

            cfg = {
                "sources": {
                    "host": {"enabled": False, "hostname": "pve1"},
                    "proxmox": {
                        "enabled": True,
                        "url": "https://pve1.example.lan:8006",
                        "token_env": "PVE_API_TOKEN",
                    },
                    "services": {"enabled": False, "targets": []},
                    "backups": {"enabled": False, "dirs": []},
                },
                "extras": {"enabled": True, "dir": str(extras_dir)},
            }
            payload = mod.build_data(
                cfg,
                env={"PVE_API_TOKEN": pve_token},
                proxmox_http_get=fake_pve_get,
            )
            raw_json = json.dumps(payload)
            for leaked in (
                pve_secret,
                pve_token,
                "plugin-tok-val",
                "plugin-pw-val",
                "plugin-sec-val",
                "plugin-key-val",
                "plugin-raw-key",
                "abcdefgh123456",
            ):
                self.assertNotIn(leaked, raw_json)
            self.assertEqual(payload["extras"]["leaky"]["status"], "ok")
            self.assertEqual(payload["extras"]["leaky"]["msg"], "[redacted]")


if __name__ == "__main__":
    unittest.main()

"""Tests for config.yaml parsing, defaults, and CLI config validation."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

COLLECTOR_DIR = Path(__file__).resolve().parents[1]
if str(COLLECTOR_DIR) not in sys.path:
    sys.path.insert(0, str(COLLECTOR_DIR))

import homelab_hub_collect as mod  # noqa: E402


class TestConfigParsing(unittest.TestCase):
    def test_example_config_parses_with_safe_defaults(self) -> None:
        cfg = mod.load_config(COLLECTOR_DIR / "config.example.yaml")
        self.assertFalse(cfg["extras"]["enabled"])
        self.assertFalse(cfg["sources"]["proxmox"]["enabled"])
        self.assertTrue(cfg["sources"]["proxmox"]["tls_verify"])
        self.assertFalse(cfg["sources"]["docker"]["enabled"])
        self.assertTrue(cfg["sources"]["host"]["enabled"])
        self.assertEqual(cfg["sources"]["proxmox"]["nodes"], ["pve1"])
        self.assertEqual(len(cfg["sources"]["docker"]["targets"]), 2)
        self.assertEqual(cfg["sources"]["services"]["targets"][0]["name"], "web-app")
        self.assertEqual(cfg["sources"]["services"]["targets"][0]["expected_status"], [200])

    def test_yaml_subset_types_comments_and_quotes(self) -> None:
        raw = """
        # Top comment
        collector:
          output: "./out/data.json" # inline comment
          timeout_s: 12.5
          max_workers: 4
        sources:
          proxmox:
            enabled: true
            url: "https://pve1.example.lan:8006/#frag"
            ca_path: null
            nodes: ["pve1", "pve2"]
          services:
            targets:
            - name: "web-app"
              url: 'https://web-app.example.lan/health?a=1#keep'
              expected_status: [200, 204]
            - name: api
              url: http://192.0.2.10:8080/health
              tls_verify: false
        """
        parsed = mod.parse_yaml_lite(raw)
        self.assertEqual(parsed["collector"]["timeout_s"], 12.5)
        self.assertEqual(parsed["collector"]["max_workers"], 4)
        self.assertTrue(parsed["sources"]["proxmox"]["enabled"])
        self.assertEqual(parsed["sources"]["proxmox"]["url"], "https://pve1.example.lan:8006/#frag")
        self.assertIsNone(parsed["sources"]["proxmox"]["ca_path"])
        self.assertEqual(parsed["sources"]["proxmox"]["nodes"], ["pve1", "pve2"])
        targets = parsed["sources"]["services"]["targets"]
        self.assertEqual(targets[0]["url"], "https://web-app.example.lan/health?a=1#keep")
        self.assertEqual(targets[0]["expected_status"], [200, 204])
        self.assertFalse(targets[1]["tls_verify"])

    def test_json_config_is_accepted(self) -> None:
        parsed = mod.parse_yaml_lite('{"collector": {"timeout_s": 10}, "links": [{"name": "App", "url": "https://web-app.example.lan"}]}')
        self.assertEqual(parsed["collector"]["timeout_s"], 10)
        self.assertEqual(parsed["links"][0]["name"], "App")

    def test_missing_config_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "nope.yaml"
            cfg = mod.load_config(missing, missing_ok=True)
            self.assertFalse(cfg["extras"]["enabled"])
            with self.assertRaises(mod.ConfigError):
                mod.load_config(missing, missing_ok=False)

    def test_malformed_yaml_raises_config_error(self) -> None:
        for bad in (
            "collector:\n\ttimeout_s: 5\n",
            'collector:\n  output: "unterminated\n',
            "- just_a_list\n",
            "collector:\n  items: [1, 2\n",
        ):
            with self.assertRaises(mod.ConfigError):
                mod.parse_yaml_lite(bad)

    def test_cli_check_config(self) -> None:
        rc_ok = mod.main(["--config", str(COLLECTOR_DIR / "config.example.yaml"), "--check-config"])
        self.assertEqual(rc_ok, 0)
        with tempfile.TemporaryDirectory() as td:
            rc_bad = mod.main(["--config", str(Path(td) / "missing.yaml"), "--check-config"])
            self.assertEqual(rc_bad, 1)

    def test_ui_config_and_source_filtering(self) -> None:
        cfg = {
            "sources": {
                "host": {"enabled": False, "hostname": "pve1"},
                "proxmox": {"enabled": False},
                "docker": {"enabled": False},
                "services": {"enabled": True, "targets": []},
                "backups": {"enabled": False, "dirs": []},
            },
            "extras": {"enabled": False},
            "ui": {
                "title": "Demo Lab",
                "refresh_s": 30,
                "accent": "#38bdf8",
                "pages": ["log", "backups", "services", "storage", "skills", "overview"],
                "hidden_pages": ["log"],
            },
        }
        payload = mod.build_data(cfg)
        ui = payload["ui"]
        self.assertEqual(ui["title"], "Demo Lab")
        self.assertEqual(ui["refresh_s"], 30)
        self.assertEqual(ui["colors"]["accent"], "#38bdf8")
        # storage, backups, skills disabled; log force-hidden -> preserves configured order
        self.assertEqual(ui["pages"], ["services", "overview"])
        self.assertFalse(ui["sources"]["proxmox"])
        self.assertTrue(ui["sources"]["services"])

    def test_schema_validation_rejects_bad_types_and_bad_nodes(self) -> None:
        bad_configs = [
            '{"sources": "x"}',
            '{"collector": {"timeout_s": -1}}',
            '{"collector": {"max_workers": "8"}}',
            '{"links": "not-a-list"}',
            '{"sources": {"proxmox": {"nodes": ["../access"]}}}',
        ]
        with tempfile.TemporaryDirectory() as td:
            for idx, raw in enumerate(bad_configs):
                p = Path(td) / f"bad_{idx}.json"
                p.write_text(raw, encoding="utf-8")
                with self.assertRaises(mod.ConfigError):
                    mod.load_config(p, missing_ok=False)
                self.assertEqual(mod.main(["--config", str(p), "--check-config"]), 1)

    def test_http_timeout_s_wiring_and_override(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cfg.yaml"
            p.write_text(
                "collector:\n"
                "  http_timeout_s: 12\n"
                "sources:\n"
                "  services:\n"
                "    timeout_s: 3\n",
                encoding="utf-8",
            )
            cfg = mod.load_config(p, missing_ok=False)
            self.assertEqual(cfg["sources"]["proxmox"]["timeout_s"], 12.0)
            self.assertEqual(cfg["sources"]["docker"]["timeout_s"], 12.0)
            self.assertEqual(cfg["sources"]["services"]["timeout_s"], 3)

    def test_homelab_hub_config_env_missing_fails(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as td:
            missing = str(Path(td) / "missing.yaml")
            old = os.environ.get("HOMELAB_HUB_CONFIG")
            os.environ["HOMELAB_HUB_CONFIG"] = missing
            try:
                self.assertEqual(mod.main(["--check-config"]), 1)
            finally:
                if old is None:
                    os.environ.pop("HOMELAB_HUB_CONFIG", None)
                else:
                    os.environ["HOMELAB_HUB_CONFIG"] = old

    def test_check_config_rejects_permissive_token_file(self) -> None:
        import os

        if os.name != "posix":
            self.skipTest("POSIX permissions test")
        with tempfile.TemporaryDirectory() as td:
            tok = Path(td) / "pve.token"
            tok.write_text("hub@pve!col=secret\n", encoding="utf-8")
            os.chmod(tok, 0o644)
            cfg_file = Path(td) / "cfg.json"
            cfg_file.write_text(
                f'{{"sources": {{"proxmox": {{"enabled": true, "url": "https://pve1.example.lan:8006", "token_file": "{tok}"}}}}}}',
                encoding="utf-8",
            )
            self.assertEqual(mod.main(["--config", str(cfg_file), "--check-config"]), 1)
            os.chmod(tok, 0o600)
            self.assertEqual(mod.main(["--config", str(cfg_file), "--check-config"]), 0)


if __name__ == "__main__":
    unittest.main()

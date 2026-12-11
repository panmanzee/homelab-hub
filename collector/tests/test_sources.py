"""Tests for each collector source using local fakes (no network)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest

COLLECTOR_DIR = Path(__file__).resolve().parents[1]
if str(COLLECTOR_DIR) not in sys.path:
    sys.path.insert(0, str(COLLECTOR_DIR))

import homelab_hub_collect as mod  # noqa: E402


class _FakeServiceHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        elif self.path == "/unavail":
            self.send_response(503)
            self.end_headers()
            self.wfile.write(b"down")
        elif self.path == "/auth":
            self.send_response(401)
            self.end_headers()
        elif self.path == "/slow":
            time.sleep(0.8)
            self.send_response(200)
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def do_HEAD(self) -> None:  # noqa: N802
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


class _FakeDockerTCPHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/containers/json?all=1":
            body = json.dumps([
                {
                    "Id": "abc123456789",
                    "Names": ["/web-app"],
                    "Image": "nginx:1.27-alpine",
                    "State": "running",
                    "Status": "Up 2 days (healthy)",
                    "Labels": {"secret_label": "should-never-appear"},
                },
                {
                    "Id": "def987654321",
                    "Names": ["/worker"],
                    "Image": "python:3.12-alpine",
                    "State": "exited",
                    "Status": "Exited (1) 5 minutes ago",
                },
            ]).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


class _FakeUnixDockerHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        request_line = self.rfile.readline(4096).decode("ascii", errors="replace")
        while True:
            hdr = self.rfile.readline(4096)
            if not hdr or hdr in (b"\r\n", b"\n"):
                break
        if request_line.startswith("GET /containers/json?all=1"):
            body = json.dumps([
                {
                    "Id": "111222333444",
                    "Names": ["/reverse-proxy"],
                    "Image": "caddy:2-alpine",
                    "State": "running",
                    "Status": "Up 4 hours (starting)",
                }
            ]).encode("utf-8")
            resp = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
                + body
            )
            self.wfile.write(resp)
        else:
            self.wfile.write(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")


class TestSources(unittest.TestCase):
    def test_host_from_fake_proc_and_hwmon(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proc = Path(td) / "proc"
            hw = Path(td) / "hwmon0"
            proc.mkdir()
            hw.mkdir()
            (proc / "uptime").write_text("12345.67 890.0\n", encoding="utf-8")
            (proc / "loadavg").write_text("0.42 0.31 0.25 1/120 500\n", encoding="utf-8")
            (proc / "meminfo").write_text(
                "MemTotal:        8000000 kB\n"
                "MemAvailable:    6000000 kB\n"
                "SwapTotal:       2000000 kB\n"
                "SwapFree:        1500000 kB\n",
                encoding="utf-8",
            )
            (proc / "stat").write_text(
                "cpu  1000 0 200 8800 0 0 0 0 0 0\n"
                "cpu0 500 0 100 4400 0 0 0 0 0 0\n"
                "cpu1 500 0 100 4400 0 0 0 0 0 0\n",
                encoding="utf-8",
            )
            (hw / "name").write_text("coretemp\n", encoding="utf-8")
            (hw / "temp1_input").write_text("47500\n", encoding="utf-8")

            errs: list[str] = []
            host = mod.collect_host(
                {
                    "proc_root": str(proc),
                    "sys_hwmon_glob": str(Path(td) / "hwmon*"),
                    "cpu_sample_s": 0.0,
                    "hostname": "pve1",
                },
                errs,
            )
            self.assertEqual(errs, [])
            self.assertEqual(host["hostname"], "pve1")
            self.assertEqual(host["uptime_s"], 12345)
            self.assertEqual(host["load"], [0.42, 0.31, 0.25])
            self.assertEqual(host["cpu_count"], 2)
            self.assertEqual(host["mem"]["total"], 8000000 * 1024)
            self.assertEqual(host["mem"]["used"], 2000000 * 1024)
            self.assertEqual(host["swap"]["used"], 500000 * 1024)
            self.assertEqual(host["temp_c"], 47.5)

    def test_proxmox_with_fake_api_and_token_file(self) -> None:
        calls: list[dict] = []

        def fake_http_get(url, *, headers=None, timeout_s=5.0, tls_verify=True, ca_path=None, allowed_schemes=("https",)):
            calls.append({
                "url": url,
                "headers": headers,
                "tls_verify": tls_verify,
                "ca_path": ca_path,
                "allowed_schemes": allowed_schemes,
            })
            if url.endswith("/api2/json/nodes"):
                return {"data": [{"node": "pve1", "status": "online", "cpu": 0.15, "maxcpu": 4, "mem": 2048, "maxmem": 8192, "uptime": 3600}]}
            if url.endswith("/api2/json/nodes/pve1/status"):
                return {"data": {"cpu": 0.22, "uptime": 3605, "loadavg": ["0.20", "0.15", "0.10"], "cpuinfo": {"cpus": 4}, "memory": {"total": 8192, "used": 4096, "free": 4096}}}
            if url.endswith("/api2/json/nodes/pve1/lxc"):
                return {"data": [{"vmid": 101, "name": "web-app", "status": "running"}]}
            if url.endswith("/api2/json/nodes/pve1/qemu"):
                return {"data": [{"vmid": 201, "name": "files-vm", "status": "stopped"}]}
            if url.endswith("/api2/json/nodes/pve1/storage"):
                return {"data": [{"storage": "local-lvm", "type": "lvmthin", "active": 1, "total": 1000, "used": 250, "avail": 750, "used_fraction": 0.25}]}
            raise AssertionError(f"unexpected URL: {url}")

        with tempfile.TemporaryDirectory() as td:
            tok_file = Path(td) / "pve.token"
            tok_file.write_text("hub@pve!collector=00000000-0000-0000-0000-000000000001\n", encoding="utf-8")
            os.chmod(tok_file, 0o600)
            ca_file = Path(td) / "ca.pem"
            ca_file.write_text("FAKE-CA", encoding="utf-8")

            errs: list[str] = []
            secrets: list[str] = []
            res = mod.collect_proxmox(
                {
                    "url": "https://pve1.example.lan:8006",
                    "token_env": "UNSET_PVE_ENV",
                    "token_file": str(tok_file),
                    "tls_verify": True,
                    "ca_path": str(ca_file),
                    "timeout_s": 4,
                },
                errs,
                secrets,
                env={},
                http_get_json=fake_http_get,
            )
            self.assertEqual(errs, [])
            self.assertEqual(len(res["nodes"]), 1)
            self.assertEqual(res["nodes"][0]["cpu_pct"], 22.0)
            self.assertEqual([g["name"] for g in res["guests"]], ["web-app", "files-vm"])
            self.assertEqual(res["storage"][0]["pct"], 25.0)
            self.assertTrue(all(c["tls_verify"] is True and c["ca_path"] == str(ca_file) for c in calls))
            self.assertEqual(calls[0]["headers"]["Authorization"], "PVEAPIToken=hub@pve!collector=00000000-0000-0000-0000-000000000001")

    def test_docker_unix_socket_and_proxy_http(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sock_path = str(Path(td) / "docker.sock")
            unix_srv = socketserver.ThreadingUnixStreamServer(sock_path, _FakeUnixDockerHandler)
            tcp_srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeDockerTCPHandler)
            t1 = threading.Thread(target=unix_srv.serve_forever, daemon=True)
            t2 = threading.Thread(target=tcp_srv.serve_forever, daemon=True)
            t1.start()
            t2.start()
            try:
                port = tcp_srv.server_address[1]
                errs: list[str] = []
                ctrs = mod.collect_docker(
                    {
                        "targets": [
                            {"name": "pve1-docker", "url": f"unix://{sock_path}"},
                            {"name": "app-host", "url": f"http://127.0.0.1:{port}"},
                        ]
                    },
                    errs,
                )
                self.assertEqual(errs, [])
                self.assertEqual(len(ctrs), 3)
                by_name = {c["name"]: c for c in ctrs}
                self.assertEqual(by_name["reverse-proxy"]["health"], "starting")
                self.assertEqual(by_name["web-app"]["health"], "healthy")
                self.assertEqual(by_name["worker"]["state"], "exited")
                self.assertNotIn("should-never-appear", json.dumps(ctrs))
            finally:
                unix_srv.shutdown()
                unix_srv.server_close()
                tcp_srv.shutdown()
                tcp_srv.server_close()

    def test_services_http_checks_and_timeouts(self) -> None:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeServiceHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            port = srv.server_address[1]
            res = mod.collect_services({
                "timeout_s": 2,
                "targets": [
                    {"name": "web-app", "url": f"http://127.0.0.1:{port}/health", "scope": "lan"},
                    {"name": "down-app", "url": f"http://127.0.0.1:{port}/unavail", "scope": "lan"},
                    {"name": "auth-app", "url": f"http://user:pw@127.0.0.1:{port}/auth", "expected_status": [401]},
                    {"name": "slow-app", "url": f"http://127.0.0.1:{port}/slow", "timeout_s": 0.2},
                    {"name": "bad-scheme", "url": "file:///etc/passwd"},
                ],
            })
            by_name = {r["name"]: r for r in res}
            self.assertTrue(by_name["web-app"]["ok"])
            self.assertEqual(by_name["web-app"]["code"], 200)
            self.assertFalse(by_name["down-app"]["ok"])
            self.assertEqual(by_name["down-app"]["code"], 503)
            self.assertTrue(by_name["auth-app"]["ok"])
            self.assertNotIn("user:pw", by_name["auth-app"]["url"])
            self.assertFalse(by_name["slow-app"]["ok"])
            self.assertIsNone(by_name["slow-app"]["code"])
            self.assertFalse(by_name["bad-scheme"]["ok"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_backups_newest_file_age(self) -> None:
        now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            fresh_dir = Path(td) / "fresh"
            stale_dir = Path(td) / "stale"
            fresh_dir.mkdir()
            stale_dir.mkdir()

            old_f = fresh_dir / "backup-old.tar.gz"
            new_f = fresh_dir / "backup-new.tar.gz"
            dot_f = fresh_dir / ".hidden.tar.gz"
            old_f.write_bytes(b"123")
            new_f.write_bytes(b"123456")
            dot_f.write_bytes(b"999")
            os.utime(old_f, ((now - timedelta(hours=40)).timestamp(),) * 2)
            os.utime(new_f, ((now - timedelta(hours=3)).timestamp(),) * 2)
            os.utime(dot_f, (now.timestamp(),) * 2)

            stale_f = stale_dir / "snap.tar.gz"
            stale_f.write_bytes(b"1")
            os.utime(stale_f, ((now - timedelta(hours=48)).timestamp(),) * 2)

            errs: list[str] = []
            res = mod.collect_backups(
                {
                    "max_age_hours": 30,
                    "dirs": [
                        {"name": "web-app", "path": str(fresh_dir), "pattern": "*.tar.gz"},
                        {"name": "archive", "path": str(stale_dir), "pattern": "*.tar.gz"},
                        {"name": "missing", "path": str(Path(td) / "missing")},
                    ],
                },
                now,
                errs,
            )
            by_name = {i["name"]: i for i in res["items"]}
            self.assertTrue(by_name["web-app"]["ok"])
            self.assertEqual(by_name["web-app"]["newest"], "backup-new.tar.gz")
            self.assertEqual(by_name["web-app"]["age_h"], 3.0)
            self.assertEqual(by_name["web-app"]["size"], 6)
            self.assertFalse(by_name["archive"]["ok"])
            self.assertEqual(by_name["archive"]["age_h"], 48.0)
            self.assertFalse(by_name["missing"]["ok"])
            self.assertEqual(len(errs), 1)

    def test_extras_off_by_default_and_bounded_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            extras_dir = Path(td) / "extras"
            extras_dir.mkdir()
            sentinel = Path(td) / "ran.txt"
            (extras_dir / "sample.py").write_text(
                (
                    "from pathlib import Path\n"
                    f"SENTINEL = Path({str(sentinel)!r})\n"
                    "def collect(context):\n"
                    "    SENTINEL.write_text('ran', encoding='utf-8')\n"
                    "    return {'count': context['config'].get('n', 0)}\n"
                ),
                encoding="utf-8",
            )
            (extras_dir / "slow.py").write_text(
                "import time\ndef collect(context):\n    time.sleep(1.5)\n    return {'ok': True}\n",
                encoding="utf-8",
            )

            errs: list[str] = []
            off_res = mod.collect_extras(
                {"enabled": False, "dir": str(extras_dir)},
                config_dir=td,
                now_iso="2026-12-10T12:00:00+00:00",
                errors=errs,
            )
            self.assertEqual(off_res, {})
            self.assertFalse(sentinel.exists())

            on_res = mod.collect_extras(
                {
                    "enabled": True,
                    "dir": "./extras",
                    "timeout_s": 0.2,
                    "allow": ["sample", "slow"],
                    "config": {"sample": {"n": 7}},
                },
                config_dir=td,
                now_iso="2026-12-10T12:00:00+00:00",
                errors=errs,
            )
            self.assertTrue(sentinel.exists())
            self.assertEqual(on_res, {"sample": {"count": 7}})
            self.assertTrue(any("extras/slow: timeout" in e for e in errs))

    def test_atomic_write_json_leaves_no_temp_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "sub" / "data.json"
            mod.atomic_write_json(out_path, {"ok": True, "host": {"hostname": "pve1"}})
            mod.atomic_write_json(out_path, {"ok": True, "host": {"hostname": "pve1-v2"}})
            files = [p.name for p in out_path.parent.iterdir()]
            self.assertEqual(files, ["data.json"])
            loaded = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["host"]["hostname"], "pve1-v2")

    def test_proxmox_https_tls_verify_and_custom_ca(self) -> None:
        if not shutil.which("openssl"):
            self.skipTest("openssl not installed")

        class _FakePveHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.headers.get("Authorization") != "PVEAPIToken=hub@pve!col=demo-secret-1":
                    self.send_response(401)
                    self.end_headers()
                    return
                if self.path == "/api2/json/nodes":
                    body = json.dumps({"data": [{"node": "pve1", "status": "online", "cpu": 0.1, "maxcpu": 2, "mem": 100, "maxmem": 200, "uptime": 60}]}).encode("utf-8")
                elif self.path == "/api2/json/nodes/pve1/status":
                    body = json.dumps({"data": {"cpu": 0.1, "uptime": 60, "cpuinfo": {"cpus": 2}, "memory": {"total": 200, "used": 100, "free": 100}}}).encode("utf-8")
                elif self.path in ("/api2/json/nodes/pve1/lxc", "/api2/json/nodes/pve1/qemu", "/api2/json/nodes/pve1/storage"):
                    body = b'{"data": []}'
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

        with tempfile.TemporaryDirectory() as td:
            cert_path = Path(td) / "server.pem"
            key_path = Path(td) / "server.key"
            ext_path = Path(td) / "ext.cnf"
            ext_path.write_text(
                "[req]\ndistinguished_name=dn\nx509_extensions=v3\nprompt=no\n"
                "[dn]\nCN=127.0.0.1\n"
                "[v3]\nsubjectAltName=IP:127.0.0.1,DNS:localhost\n",
                encoding="utf-8",
            )
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-keyout",
                    str(key_path),
                    "-out",
                    str(cert_path),
                    "-days",
                    "1",
                    "-config",
                    str(ext_path),
                ],
                check=True,
                capture_output=True,
            )

            srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakePveHandler)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
            srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                port = srv.server_address[1]
                env = {"PVE_API_TOKEN": "hub@pve!col=demo-secret-1"}

                # 1. Fails TLS verification when custom CA is not provided
                errs_untrusted: list[str] = []
                res_untrusted = mod.collect_proxmox(
                    {"url": f"https://127.0.0.1:{port}", "tls_verify": True, "timeout_s": 3},
                    errs_untrusted,
                    [],
                    env=env,
                )
                self.assertEqual(res_untrusted["nodes"], [])
                self.assertTrue(errs_untrusted)

                # 2. Succeeds when custom ca_path is provided
                errs_ok: list[str] = []
                res_ok = mod.collect_proxmox(
                    {
                        "url": f"https://127.0.0.1:{port}",
                        "tls_verify": True,
                        "ca_path": str(cert_path),
                        "timeout_s": 3,
                    },
                    errs_ok,
                    [],
                    env=env,
                )
                self.assertEqual(errs_ok, [])
                self.assertEqual(res_ok["nodes"][0]["node"], "pve1")
            finally:
                srv.shutdown()
                srv.server_close()

    def test_proxmox_rejects_permissive_token_file_and_node_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tok = Path(td) / "pve.token"
            tok.write_text("hub@pve!col=secret-uuid-1234\n", encoding="utf-8")
            if os.name == "posix":
                os.chmod(tok, 0o644)
                errs_perm: list[str] = []
                res_perm = mod.collect_proxmox(
                    {"url": "https://pve1.example.lan:8006", "token_env": "UNSET", "token_file": str(tok)},
                    errs_perm,
                    [],
                    env={},
                )
                self.assertEqual(res_perm["nodes"], [])
                self.assertTrue(any("permissions" in e for e in errs_perm))
                os.chmod(tok, 0o600)

        seen_paths: list[str] = []

        def fake_get(url, **kwargs):
            seen_paths.append(url)
            if url.endswith("/api2/json/nodes"):
                return {
                    "data": [
                        {"node": "../access/users", "status": "online"},
                        {"node": "..", "status": "online"},
                        {"node": "pve/evil", "status": "online"},
                        {"node": "pve1", "status": "online"},
                    ]
                }
            if "/nodes/pve1/" in url:
                return {"data": {} if url.endswith("/status") else []}
            raise AssertionError(f"traversal leaked to API path: {url}")

        errs_trav: list[str] = []
        res_trav = mod.collect_proxmox(
            {"url": "https://pve1.example.lan:8006", "token_env": "PVE_API_TOKEN"},
            errs_trav,
            [],
            env={"PVE_API_TOKEN": "hub@pve!col=secret"},
            http_get_json=fake_get,
        )
        self.assertEqual([n["node"] for n in res_trav["nodes"]], ["pve1"])
        self.assertTrue(any("invalid node name" in e for e in errs_trav))
        self.assertFalse(any("access" in u or "evil" in u for u in seen_paths))

    def test_redirect_policies_and_max_response_bytes(self) -> None:
        import urllib.error
        import urllib.request

        trap_hits: list[dict] = []

        class _TrapHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                trap_hits.append({"path": self.path, "auth": self.headers.get("Authorization")})
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

        trap_srv = ThreadingHTTPServer(("127.0.0.1", 0), _TrapHandler)
        trap_port = trap_srv.server_address[1]

        class _RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith("/to-trap"):
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{trap_port}/secret-trap")
                    self.end_headers()
                elif self.path.startswith("/to-cross-host"):
                    self.send_response(302)
                    self.send_header("Location", f"http://localhost:{trap_port}/secret-trap")
                    self.end_headers()
                elif self.path.startswith("/same-host-huge-redir"):
                    payload = b"x" * (mod.MAX_RESPONSE_BYTES + 1024)
                    self.send_response(302)
                    self.send_header("Location", "/final-ok")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    try:
                        self.wfile.write(payload)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                elif self.path == "/final-ok":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"ok")
                elif self.path.startswith("/to-ftp"):
                    self.send_response(302)
                    self.send_header("Location", "ftp://127.0.0.1/file")
                    self.end_headers()
                elif self.path.startswith("/huge"):
                    payload = b"x" * (mod.MAX_RESPONSE_BYTES + 100)
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

        redir_srv = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
        redir_port = redir_srv.server_address[1]
        t_trap = threading.Thread(target=trap_srv.serve_forever, daemon=True)
        t_redir = threading.Thread(target=redir_srv.serve_forever, daemon=True)
        t_trap.start()
        t_redir.start()
        try:
            # 1. _http_get_json with allow_redirects=False blocks redirect & never leaks Authorization
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                mod._http_get_json(
                    f"http://127.0.0.1:{redir_port}/to-trap",
                    headers={"Authorization": "PVEAPIToken=secret"},
                    allowed_schemes=("http",),
                    allow_redirects=False,
                )
            self.assertEqual(ctx.exception.code, 302)
            self.assertEqual(trap_hits, [])

            # 2. _http_get_json enforces MAX_RESPONSE_BYTES
            with self.assertRaises(ValueError):
                mod._http_get_json(
                    f"http://127.0.0.1:{redir_port}/huge",
                    allowed_schemes=("http",),
                )

            # 3. collect_services blocks ftp:// redirect
            svc_res = mod.collect_services({
                "timeout_s": 2,
                "targets": [{"name": "ftp-redir", "url": f"http://127.0.0.1:{redir_port}/to-ftp"}],
            })
            self.assertFalse(svc_res[0]["ok"])
            self.assertIsNone(svc_res[0]["code"])

            # 4. _SafeRedirectHandler blocks https->http downgrade and strips auth/cookie headers
            handler = mod._SafeRedirectHandler(
                allow_redirects=True,
                allowed_schemes=("http", "https"),
                block_https_downgrade=True,
            )
            https_req = urllib.request.Request(
                "https://pve1.example.lan/start",
                headers={"Authorization": "Bearer abc", "Cookie": "sid=1"},
            )
            with self.assertRaises(urllib.error.URLError):
                handler.redirect_request(https_req, None, 302, "Found", {}, f"http://127.0.0.1:{trap_port}/")

            safe_redir_req = handler.redirect_request(
                https_req, None, 302, "Found", {}, "https://other.example.lan/end"
            )
            self.assertIsNotNone(safe_redir_req)
            self.assertNotIn("Authorization", safe_redir_req.headers)
            self.assertNotIn("Cookie", safe_redir_req.headers)

            # 5. collect_services keeps redirects on same host, never carries tls_verify:false cross-host,
            #    and does not allow huge redirect bodies to bypass the response cap.
            svc_cross = mod.collect_services({
                "timeout_s": 2,
                "targets": [
                    {
                        "name": "cross-default",
                        "url": f"http://127.0.0.1:{redir_port}/to-cross-host",
                        "tls_verify": False,
                    },
                    {
                        "name": "cross-expect-200",
                        "url": f"http://127.0.0.1:{redir_port}/to-cross-host",
                        "expected_status": [200],
                    },
                    {
                        "name": "same-huge-redir",
                        "url": f"http://127.0.0.1:{redir_port}/same-host-huge-redir",
                        "expected_status": [200],
                    },
                ],
            })
            by_name = {r["name"]: r for r in svc_cross}
            self.assertEqual(trap_hits, [])
            self.assertTrue(by_name["cross-default"]["ok"])
            self.assertEqual(by_name["cross-default"]["code"], 302)
            self.assertFalse(by_name["cross-expect-200"]["ok"])
            self.assertEqual(by_name["cross-expect-200"]["code"], 302)
            self.assertTrue(by_name["same-huge-redir"]["ok"])
            self.assertEqual(by_name["same-huge-redir"]["code"], 200)

            same_host_handler = mod._SafeRedirectHandler(
                allow_redirects=True,
                allowed_schemes=("http", "https"),
                block_https_downgrade=True,
                allowed_host="pve1.example.lan",
            )
            self.assertIsNone(
                same_host_handler.redirect_request(
                    https_req, None, 302, "Found", {}, "https://other.example.lan/end"
                )
            )
        finally:
            redir_srv.shutdown()
            redir_srv.server_close()
            trap_srv.shutdown()
            trap_srv.server_close()

    def test_docker_rejects_userinfo_in_url(self) -> None:
        errs: list[str] = []
        ctrs = mod.collect_docker(
            {"targets": [{"name": "proxy", "url": "http://user:pw@127.0.0.1:9999"}]},
            errs,
        )
        self.assertEqual(ctrs, [])
        self.assertTrue(any("disallowed userinfo" in e for e in errs))

    def test_proxmox_rejects_userinfo_in_url(self) -> None:
        errs: list[str] = []
        called = False

        def fail_if_called(*args, **kwargs):
            nonlocal called
            called = True
            raise AssertionError("http_get_json should not be called")

        res = mod.collect_proxmox(
            {"url": "https://user:pw@pve1.example.lan:8006", "token_env": "PVE_API_TOKEN"},
            errs,
            [],
            env={"PVE_API_TOKEN": "hub@pve!col=secret"},
            http_get_json=fail_if_called,
        )
        self.assertFalse(called)
        self.assertEqual(res, {"nodes": [], "guests": [], "storage": []})
        self.assertTrue(any("disallowed userinfo" in e for e in errs))

    def test_services_timeout_and_exception_fallbacks_sanitize_url(self) -> None:
        def boom_or_hang(target):
            if target["name"] == "boom":
                raise RuntimeError("boom")
            time.sleep(1.0)
            return {"name": target["name"], "url": "unexpected", "ok": True, "code": 200, "ms": 1}

        res = mod.collect_services(
            {
                "timeout_s": 0.2,
                "targets": [
                    {"name": "boom", "url": "https://user:pw@app.example.lan/hook?v=1&token=sec123&key=k1"},
                    {"name": "hang", "url": "https://user:pw@app.example.lan/slow?v=2&auth=sec456&sig=s1"},
                ],
            },
            deadline=time.monotonic() + 0.15,
            checker=boom_or_hang,
        )
        by_name = {r["name"]: r for r in res}
        self.assertFalse(by_name["boom"]["ok"])
        self.assertEqual(by_name["boom"]["url"], "https://app.example.lan/hook?v=1")
        self.assertFalse(by_name["hang"]["ok"])
        self.assertEqual(by_name["hang"]["url"], "https://app.example.lan/slow?v=2")

    def test_host_hwmon_relative_symlink_under_sys_mount(self) -> None:
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks unsupported")
        with tempfile.TemporaryDirectory() as td:
            sys_root = Path(td) / "host" / "sys"
            proc_root = Path(td) / "host" / "proc"
            dev_hwmon = sys_root / "devices" / "platform" / "coretemp.0" / "hwmon" / "hwmon0"
            class_hwmon = sys_root / "class" / "hwmon"
            dev_hwmon.mkdir(parents=True)
            class_hwmon.mkdir(parents=True)
            proc_root.mkdir(parents=True)
            (proc_root / "uptime").write_text("100.0 50.0\n", encoding="utf-8")
            (proc_root / "loadavg").write_text("0.10 0.10 0.10 1/50 100\n", encoding="utf-8")
            (proc_root / "meminfo").write_text("MemTotal: 1000 kB\nMemAvailable: 500 kB\n", encoding="utf-8")
            (proc_root / "stat").write_text("cpu 100 0 0 900\n", encoding="utf-8")
            (dev_hwmon / "name").write_text("coretemp\n", encoding="utf-8")
            (dev_hwmon / "temp1_input").write_text("51200\n", encoding="utf-8")
            os.symlink("../../devices/platform/coretemp.0/hwmon/hwmon0", class_hwmon / "hwmon0")

            errs: list[str] = []
            host = mod.collect_host(
                {
                    "proc_root": str(proc_root),
                    "sys_hwmon_glob": str(class_hwmon / "*"),
                    "cpu_sample_s": 0.0,
                },
                errs,
            )
            self.assertEqual(errs, [])
            self.assertEqual(host["temp_c"], 51.2)

    def test_hung_service_and_extras_do_not_stall_process_exit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            extras_dir = Path(td) / "extras"
            extras_dir.mkdir()
            (extras_dir / "hung.py").write_text(
                "import time\ndef collect(context):\n    time.sleep(30)\n    return {'ok': True}\n",
                encoding="utf-8",
            )

            svc_script = (
                "import json, sys, time\n"
                f"sys.path.insert(0, {str(COLLECTOR_DIR)!r})\n"
                "import homelab_hub_collect as mod\n"
                "def sleeping_check(t):\n"
                "    time.sleep(30)\n"
                "    return {'name': t['name'], 'url': t['url'], 'scope': 'lan', 'ok': True, 'code': 200, 'ms': 0}\n"
                "cfg = {\n"
                "    'collector': {'timeout_s': 1.0, 'http_timeout_s': 0.2, 'max_workers': 2},\n"
                "    'sources': {\n"
                "        'host': {'enabled': False},\n"
                "        'proxmox': {'enabled': False},\n"
                "        'docker': {'enabled': False},\n"
                "        'backups': {'enabled': False},\n"
                "        'services': {'enabled': True, 'targets': [{'name': 'hung-svc', 'url': 'https://svc.example.lan/health?token=abc'}]},\n"
                "    },\n"
                "    'extras': {'enabled': False},\n"
                "}\n"
                "print(json.dumps(mod.build_data(cfg, service_checker=sleeping_check)))\n"
            )
            t0 = time.monotonic()
            svc_proc = subprocess.run(
                [sys.executable, "-c", svc_script],
                capture_output=True,
                text=True,
                timeout=4.0,
                check=True,
            )
            self.assertLess(time.monotonic() - t0, 3.5)
            svc_payload = json.loads(svc_proc.stdout)
            self.assertFalse(svc_payload["services"]["urls"][0]["ok"])
            self.assertEqual(svc_payload["services"]["urls"][0]["url"], "https://svc.example.lan/health")

            extras_script = (
                "import json, sys\n"
                f"sys.path.insert(0, {str(COLLECTOR_DIR)!r})\n"
                "import homelab_hub_collect as mod\n"
                "cfg = {\n"
                "    'collector': {'timeout_s': 1.0, 'http_timeout_s': 0.2, 'max_workers': 2},\n"
                "    'sources': {\n"
                "        'host': {'enabled': False},\n"
                "        'proxmox': {'enabled': False},\n"
                "        'docker': {'enabled': False},\n"
                "        'backups': {'enabled': False},\n"
                "        'services': {'enabled': False, 'targets': []},\n"
                "    },\n"
                f"    'extras': {{'enabled': True, 'dir': {str(extras_dir)!r}, 'timeout_s': 0.2}},\n"
                "}\n"
                "print(json.dumps(mod.build_data(cfg)))\n"
            )
            t1 = time.monotonic()
            extras_proc = subprocess.run(
                [sys.executable, "-c", extras_script],
                capture_output=True,
                text=True,
                timeout=4.0,
                check=True,
            )
            self.assertLess(time.monotonic() - t1, 3.5)
            extras_payload = json.loads(extras_proc.stdout)
            self.assertTrue(any("extras/hung: timeout" in e for e in extras_payload["collector"]["errors"]))

    def test_backups_skips_symlinks(self) -> None:
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks unsupported")
        now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            bk_dir = Path(td) / "backups"
            outside_dir = Path(td) / "outside"
            bk_dir.mkdir()
            outside_dir.mkdir()
            real_old = bk_dir / "real.tar.gz"
            real_old.write_bytes(b"old")
            os.utime(real_old, ((now - timedelta(hours=40)).timestamp(),) * 2)

            outside_file = outside_dir / "fresh.tar.gz"
            outside_file.write_bytes(b"new")
            os.utime(outside_file, (now.timestamp(),) * 2)
            os.symlink(outside_file, bk_dir / "link-fresh.tar.gz")
            os.symlink(outside_dir, bk_dir / "link-dir.tar.gz")

            errs: list[str] = []
            res = mod.collect_backups(
                {
                    "max_age_hours": 30,
                    "dirs": [{"name": "bk", "path": str(bk_dir), "pattern": "*.tar.gz", "include_dirs": True}],
                },
                now,
                errs,
            )
            self.assertEqual(res["items"][0]["newest"], "real.tar.gz")
            self.assertFalse(res["items"][0]["ok"])

    def test_extras_skips_symlinks_and_times_out_slow_import(self) -> None:
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks unsupported")
        with tempfile.TemporaryDirectory() as td:
            extras_dir = Path(td) / "extras"
            outside_dir = Path(td) / "outside"
            extras_dir.mkdir()
            outside_dir.mkdir()
            sentinel = Path(td) / "evil.txt"
            evil = outside_dir / "evil.py"
            evil.write_text(
                f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('pwn', encoding='utf-8')\n"
                "def collect(ctx): return {'bad': True}\n",
                encoding="utf-8",
            )
            os.symlink(evil, extras_dir / "linked.py")

            slow_import = extras_dir / "slow_import.py"
            slow_import.write_text(
                "import time\ntime.sleep(1.5)\ndef collect(ctx): return {'ok': True}\n",
                encoding="utf-8",
            )

            errs: list[str] = []
            res = mod.collect_extras(
                {"enabled": True, "dir": str(extras_dir), "timeout_s": 0.2},
                config_dir=td,
                now_iso="2026-12-10T12:00:00+00:00",
                errors=errs,
            )
            self.assertEqual(res, {})
            self.assertFalse(sentinel.exists())
            self.assertTrue(any("symlink skipped" in e for e in errs))
            self.assertTrue(any("extras/slow_import: timeout" in e for e in errs))


if __name__ == "__main__":
    unittest.main()

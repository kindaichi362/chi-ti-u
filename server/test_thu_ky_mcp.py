"""Tests for thu_ky_mcp.py (connector MCP chỉ đọc cho thư ký).

    py -3 -I -m unittest discover -s D:\\chi-ti-u\\server -p "test_thu_ky_mcp.py"
"""

import datetime
import json
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import thu_ky_mcp  # noqa: E402

SECRET = "a" * 48
SEEN = []
POSTED = []


class FakeUpstream(BaseHTTPRequestHandler):
    def log_message(self, *a):
        return

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
        POSTED.append((self.path, self.headers.get("X-Secretary-Key"), body))
        if self.headers.get("X-Secretary-Key") != "df-key":
            code, out = 401, {"error": "unauthorized"}
        elif not body.get("title"):
            code, out = 400, {"error": "invalid_task", "detail": "title is required"}
        else:
            code, out = 201, {"id": "abc123", "pending": 1}
        raw = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        SEEN.append((self.path, self.headers.get("X-Secretary-Key")))
        if self.path.startswith("/fin"):
            ok = self.headers.get("X-Secretary-Key") == "fin-key"
            body = {"thang": [{"thang": "2026-12", "chi": 1000.0}], "path": self.path} if ok else {"error": "unauthorized"}
            code = 200 if ok else 401
        elif self.path.startswith("/tasks"):
            ok = self.headers.get("X-Secretary-Key") == "df-key"
            body = {"backup_at": "2026-12-01T06:00:00+07:00", "items": [
                {"title": "Nộp thuế", "due_at": "2026-11-28", "kind": "task"},
                {"title": "Họp sáng", "due_at": "2026-12-10T08:00:00+07:00", "kind": "event"},
                {"title": "Gọi kế toán", "due_at": "2026-12-10T15:00:00+07:00", "kind": "task"},
                {"title": "Đi khám", "due_at": "2026-12-14", "kind": "event"},
                {"title": "Gia hạn bảo hiểm", "due_at": "2027-01-20", "kind": "task"},
                {"title": "Đọc sách", "due_at": None, "kind": "task"},
            ]} if ok else {"error": "unauthorized"}
            code = 200 if ok else 401
        else:
            code, body = 404, {}
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class McpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="thu-ky-mcp-"))
        (cls.tmp / "path").write_text(SECRET + "\n", encoding="utf-8")
        (cls.tmp / "chitieu").write_text("fin-key", encoding="utf-8")
        (cls.tmp / "dailyflow").write_text("df-key", encoding="utf-8")
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstream)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        up = f"http://127.0.0.1:{cls.up.server_address[1]}"
        cls.old = (thu_ky_mcp.CRED_DIR, thu_ky_mcp.FINANCE_URL, thu_ky_mcp.TASKS_URL, thu_ky_mcp.INBOX_URL)
        thu_ky_mcp.INBOX_URL = up + "/inbox"
        thu_ky_mcp.CRED_DIR = cls.tmp
        thu_ky_mcp.FINANCE_URL = up + "/fin"
        thu_ky_mcp.TASKS_URL = up + "/tasks"
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), thu_ky_mcp.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        for s in (cls.httpd, cls.up):
            s.shutdown()
            s.server_close()
        thu_ky_mcp.CRED_DIR, thu_ky_mcp.FINANCE_URL, thu_ky_mcp.TASKS_URL, thu_ky_mcp.INBOX_URL = cls.old
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, path, body=None, method="POST", headers=None):
        data = None if body is None else json.dumps(body).encode()
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        h.update(headers or {})
        r = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            return e.code, None

    def rpc(self, method, params=None, mid=1):
        return self.req(f"/mcp/{SECRET}", {"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})

    def call(self, name, args=None):
        code, out = self.rpc("tools/call", {"name": name, "arguments": args or {}})
        self.assertEqual(code, 200)
        res = out["result"]
        return res, (json.loads(res["content"][0]["text"]) if not res["isError"] else res["content"][0]["text"])

    def test_wrong_path_is_404(self):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        self.assertEqual(self.req("/mcp/" + "b" * 48, body)[0], 404)
        self.assertEqual(self.req("/mcp", body)[0], 404)
        self.assertEqual(self.req("/", body)[0], 404)
        self.assertEqual(self.req(f"/mcp/{SECRET}x", body)[0], 404)

    def test_initialize_and_notification(self):
        code, out = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}})
        self.assertEqual(code, 200)
        self.assertEqual(out["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", out["result"]["capabilities"])
        code, out = self.rpc("initialize", {"protocolVersion": "1999-01-01"})
        self.assertEqual(out["result"]["protocolVersion"], thu_ky_mcp.SUPPORTED_VERSIONS[0])
        code, out = self.req(f"/mcp/{SECRET}", {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(code, 202)

    def test_tools_list_only_them_viec_writes(self):
        code, out = self.rpc("tools/list")
        tools = {t["name"]: t for t in out["result"]["tools"]}
        self.assertEqual(list(tools), ["chi_tieu", "viec_rieng", "them_viec"])
        self.assertTrue(tools["chi_tieu"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools["viec_rieng"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools["them_viec"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools["them_viec"]["annotations"]["destructiveHint"])

    def test_them_viec_posts_to_inbox_with_dailyflow_key(self):
        POSTED.clear()
        res, data = self.call("them_viec", {"tieu_de": " Gọi anh Nam ", "ngay": "2026-12-05", "gio": "09:00", "ghi_chu": "hỏi giá"})
        self.assertFalse(res["isError"])
        self.assertTrue(data["da_giao"])
        path, key, body = POSTED[-1]
        self.assertEqual((path, key), ("/inbox", "df-key"))
        self.assertEqual(body, {"title": "Gọi anh Nam", "date": "2026-12-05", "startTime": "09:00", "note": "hỏi giá"})

    def test_them_viec_invalid_is_tool_error(self):
        res, text = self.call("them_viec", {"tieu_de": ""})
        self.assertTrue(res["isError"])
        self.assertIn("title is required", text)

    def test_chatgpt_origin_allowed(self):
        self.assertEqual(self.req(f"/mcp/{SECRET}", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Origin": "https://chatgpt.com"})[0], 200)

    def test_chi_tieu_passes_key_and_clamped_params(self):
        SEEN.clear()
        res, data = self.call("chi_tieu", {"so_thang": 50, "so_ngay_giao_dich": "abc", "toi_da_giao_dich": 5})
        self.assertFalse(res["isError"])
        self.assertEqual(data["thang"][0]["chi"], 1000.0)
        path, key = SEEN[-1]
        self.assertEqual(key, "fin-key")
        self.assertIn("months=12", path)
        self.assertIn("days=45", path)
        self.assertIn("limit=5", path)

    def test_viec_rieng_grouping(self):
        now = datetime.datetime(2026, 12, 10, 9, 0, tzinfo=thu_ky_mcp.VN_TZ)
        payload = json.loads(urllib.request.urlopen(urllib.request.Request(thu_ky_mcp.TASKS_URL, headers={"X-Secretary-Key": "df-key"})).read())
        g = thu_ky_mcp.group_tasks(payload, now)
        self.assertEqual([i["tieu_de"] for i in g["qua_han"]], ["Nộp thuế", "Họp sáng"])
        self.assertEqual(g["qua_han"][0]["tre_ngay"], 12)
        self.assertEqual([i["tieu_de"] for i in g["hom_nay"]], ["Gọi kế toán"])
        self.assertEqual([i["tieu_de"] for i in g["7_ngay_toi"]], ["Đi khám"])
        self.assertEqual([i["tieu_de"] for i in g["sau_do"]], ["Gia hạn bảo hiểm"])
        self.assertEqual([i["tieu_de"] for i in g["khong_co_ngay"]], ["Đọc sách"])
        self.assertEqual(g["so_viec_chua_xong"], 6)
        self.assertEqual(g["dong_bo_luc"], "2026-12-01T06:00:00+07:00")
        res, data = self.call("viec_rieng")
        self.assertFalse(res["isError"])
        self.assertEqual(data["so_viec_chua_xong"], 6)

    def test_missing_key_is_tool_error_not_crash(self):
        (self.tmp / "chitieu").write_text("", encoding="utf-8")
        try:
            res, text = self.call("chi_tieu")
            self.assertTrue(res["isError"])
            self.assertIn("Thiếu khoá", text)
        finally:
            (self.tmp / "chitieu").write_text("fin-key", encoding="utf-8")

    def test_upstream_rejects_key(self):
        (self.tmp / "dailyflow").write_text("wrong", encoding="utf-8")
        try:
            res, text = self.call("viec_rieng")
            self.assertTrue(res["isError"])
            self.assertIn("401", text)
        finally:
            (self.tmp / "dailyflow").write_text("df-key", encoding="utf-8")

    def test_unknown_tool_and_method(self):
        code, out = self.rpc("tools/call", {"name": "xoa_du_lieu"})
        self.assertEqual(out["error"]["code"], -32602)
        code, out = self.rpc("sampling/createMessage")
        self.assertEqual(out["error"]["code"], -32601)

    def test_get_is_405_origin_checked_parse_error(self):
        self.assertEqual(self.req(f"/mcp/{SECRET}", method="GET")[0], 405)
        self.assertEqual(self.req(f"/mcp/{SECRET}", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.req(f"/mcp/{SECRET}", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Origin": "https://claude.ai"})[0], 200)
        r = urllib.request.Request(f"{self.base}/mcp/{SECRET}", data=b"{not json", headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(r, timeout=5)
        self.assertEqual(cm.exception.code, 400)

    def test_short_secret_disables_everything(self):
        (self.tmp / "path").write_text("short", encoding="utf-8")
        try:
            self.assertEqual(self.req("/mcp/short", {"jsonrpc": "2.0", "id": 1, "method": "ping"})[0], 404)
        finally:
            (self.tmp / "path").write_text(SECRET, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()

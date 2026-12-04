"""Connector MCP cho thư ký AI của anh Huy (claude.ai và ChatGPT custom connector).

- Nghe 127.0.0.1:8770, Caddy cấp HTTPS ở thuky.180-93-125-5.sslip.io.
- Đường dẫn bí mật: /mcp/<chuỗi trong credential "path">. Sai đường -> 404.
- Không đọc thẳng dữ liệu: gọi API thư ký của Chi tiêu (8766) và DailyFlow (8767) qua loopback
  bằng khoá thư ký do systemd LoadCredential cấp. Ghi duy nhất: them_viec bỏ việc mới vào hộp thư
  DailyFlow, điện thoại tự lấy về; không sửa hay xoá được gì.
- Chỉ dùng thư viện chuẩn Python 3. MCP Streamable HTTP, trả JSON (không SSE).
"""

import datetime
import hmac
import json
import os
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
except Exception:  # pragma: no cover
    VN_TZ = datetime.timezone(datetime.timedelta(hours=7))

PORT = int(os.environ.get("THU_KY_MCP_PORT", "8770"))
CRED_DIR = Path(os.environ.get("CREDENTIALS_DIRECTORY", "/run/credentials/thu-ky-mcp.service"))
FINANCE_URL = os.environ.get("THU_KY_FINANCE_URL", "http://127.0.0.1:8766/v1/secretary/finance/detail")
TASKS_URL = os.environ.get("THU_KY_TASKS_URL", "http://127.0.0.1:8767/v1/secretary/tasks")
INBOX_URL = os.environ.get("THU_KY_INBOX_URL", "http://127.0.0.1:8767/v1/secretary/inbox")
SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
ALLOWED_ORIGINS = ("https://claude.ai", "https://claude.com", "https://chatgpt.com", "https://chat.openai.com")
MAX_BODY = 1024 * 1024

SERVER_INFO = {"name": "thu-ky-thanh-phat", "title": "Thư ký Thành Phát: chi tiêu và việc riêng", "version": "1.1.0"}
INSTRUCTIONS = (
    "Dữ liệu riêng của anh Huy, chỉ đọc. chi_tieu: số liệu app Chi tiêu Thành Phát (VND, sao lưu mỗi đêm từ điện thoại; "
    "xem backup_at để biết độ mới). viec_rieng: việc và lịch riêng chưa xong từ app nhắc việc DailyFlow. "
    "them_viec: giao việc mới vào DailyFlow (điện thoại tự lấy về trong khoảng 15 phút). "
    "Dùng để báo cáo hằng ngày và đưa lời khuyên chi tiêu, sắp xếp việc. Không bịa số; thiếu dữ liệu thì nói thiếu."
)

TOOLS = [
    {
        "name": "chi_tieu",
        "title": "Chi tiêu Thành Phát",
        "description": (
            "Lấy số liệu tài chính cá nhân của anh Huy từ app Chi tiêu Thành Phát: thu/chi từng tháng (theo danh mục, theo nhóm), "
            "ngân sách tháng này, số dư từng tài khoản và thẻ tín dụng, tổng tài sản, vay nợ còn lại, mục tiêu tiết kiệm, "
            "khoản sắp đến hạn (hoá đơn, trả góp thẻ, nợ) kèm số tiền, và danh sách giao dịch gần đây (số tiền, danh mục, ghi chú, người nhận). "
            "Đơn vị VND. Dùng khi cần báo cáo chi tiêu, so tháng này với tháng trước, cảnh báo vượt ngân sách hoặc đưa lời khuyên tiền bạc."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "so_thang": {"type": "integer", "minimum": 1, "maximum": 12, "default": 3,
                             "description": "Số tháng tổng hợp, tính cả tháng này."},
                "so_ngay_giao_dich": {"type": "integer", "minimum": 1, "maximum": 366, "default": 45,
                                      "description": "Lấy giao dịch trong bao nhiêu ngày gần nhất."},
                "toi_da_giao_dich": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 300,
                                     "description": "Số giao dịch tối đa trả về, mới nhất trước."},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "Chi tiêu Thành Phát", "readOnlyHint": True, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "viec_rieng",
        "title": "Việc riêng (DailyFlow)",
        "description": (
            "Lấy việc và lịch riêng chưa xong của anh Huy từ app nhắc việc DailyFlow, đã chia sẵn: quá hạn, hôm nay, 7 ngày tới, sau đó, không có ngày. "
            "Mỗi việc có tiêu đề, hạn (giờ Việt Nam) và loại (task/event). Dùng cho bản tin sáng, nhắc việc và gợi ý sắp xếp thời gian."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"title": "Việc riêng (DailyFlow)", "readOnlyHint": True, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "them_viec",
        "title": "Giao việc vào DailyFlow",
        "description": (
            "Thêm một việc mới vào app nhắc việc DailyFlow trên điện thoại anh Huy. Việc vào thẳng danh sách, có nhắc giờ như việc anh tự nhập. "
            "Điện thoại lấy việc về khi mở app hoặc trong khoảng 15 phút. Mỗi lần gọi thêm một việc; gọi lặp lại sẽ tạo việc trùng. "
            "Chỉ thêm, không sửa hay xoá được việc cũ. Ngày theo giờ Việt Nam."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tieu_de": {"type": "string", "minLength": 1, "maxLength": 200, "description": "Tên việc, ngắn gọn."},
                "ngay": {"type": "string", "description": "Ngày làm, dạng YYYY-MM-DD. Bỏ trống nếu không có ngày."},
                "gio": {"type": "string", "description": "Giờ bắt đầu HH:mm (24 giờ). Cần có ngày. Bỏ trống nếu cả ngày."},
                "ghi_chu": {"type": "string", "maxLength": 1000, "description": "Ghi chú thêm (không bắt buộc)."},
            },
            "required": ["tieu_de"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Giao việc vào DailyFlow", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False},
    },
]


def read_cred(name):
    try:
        return (CRED_DIR / name).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def fetch_json(url, key_name):
    key = read_cred(key_name)
    if not key:
        raise RuntimeError(f"Thiếu khoá {key_name} trên máy chủ")
    req = urllib.request.Request(url, headers={"X-Secretary-Key": key, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Nguồn dữ liệu trả lỗi HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise RuntimeError("Không kết nối được nguồn dữ liệu trên máy chủ") from None


def clamp(v, lo, hi, default):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def tool_chi_tieu(args):
    from urllib.parse import urlencode
    q = urlencode({
        "months": clamp(args.get("so_thang"), 1, 12, 3),
        "days": clamp(args.get("so_ngay_giao_dich"), 1, 366, 45),
        "limit": clamp(args.get("toi_da_giao_dich"), 1, 1000, 300),
    })
    return fetch_json(f"{FINANCE_URL}?{q}", "chitieu")


def group_tasks(payload, now=None):
    now = now or datetime.datetime.now(VN_TZ)
    today = now.date()
    out = {"qua_han": [], "hom_nay": [], "7_ngay_toi": [], "sau_do": [], "khong_co_ngay": []}
    for it in payload.get("items", []) or []:
        if not isinstance(it, dict):
            continue
        due = it.get("due_at")
        item = {"tieu_de": it.get("title"), "han": due, "loai": it.get("kind")}
        if not due:
            out["khong_co_ngay"].append(item)
            continue
        try:
            if "T" in due:
                dt = datetime.datetime.fromisoformat(due).astimezone(VN_TZ)
                d, late = dt.date(), dt < now
            else:
                d = datetime.date.fromisoformat(due[:10])
                late = d < today
        except ValueError:
            out["khong_co_ngay"].append(item)
            continue
        if d < today or (d == today and late and "T" in due):
            item["tre_ngay"] = (today - d).days
            out["qua_han"].append(item)
        elif d == today:
            out["hom_nay"].append(item)
        elif d <= today + datetime.timedelta(days=7):
            out["7_ngay_toi"].append(item)
        else:
            out["sau_do"].append(item)
    return {
        "bay_gio": now.strftime("%Y-%m-%d %H:%M"),
        "dong_bo_luc": payload.get("snapshot_at") or payload.get("backup_at") or payload.get("synced_at"),
        "so_viec_chua_xong": sum(len(v) for v in out.values()),
        **out,
        "ghi_chu": "Chỉ có việc chưa xong. Việc lặp lại (hằng tuần) có thể hiện theo ngày gốc.",
    }


def tool_viec_rieng(_args):
    return group_tasks(fetch_json(TASKS_URL, "dailyflow"))


def post_json(url, key_name, payload):
    key = read_cred(key_name)
    if not key:
        raise RuntimeError(f"Thiếu khoá {key_name} trên máy chủ")
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST", headers={
        "X-Secretary-Key": key, "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read().decode("utf-8")).get("detail", "")
        except Exception:
            pass
        if e.code == 400:
            raise RuntimeError(f"Việc không hợp lệ: {detail or 'kiểm tra tên, ngày (YYYY-MM-DD), giờ (HH:mm)'}") from None
        if e.code == 429:
            raise RuntimeError("Hộp thư việc đã đầy (200 việc chưa về máy). Mở app DailyFlow để lấy việc về rồi thử lại.") from None
        raise RuntimeError(f"Nguồn dữ liệu trả lỗi HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise RuntimeError("Không kết nối được nguồn dữ liệu trên máy chủ") from None


def tool_them_viec(args):
    task = {k: str(args.get(k) or "").strip() for k in ("tieu_de", "ngay", "gio", "ghi_chu")}
    out = post_json(INBOX_URL, "dailyflow", {"title": task["tieu_de"], "date": task["ngay"],
                                             "startTime": task["gio"], "note": task["ghi_chu"]})
    return {"da_giao": True, "ma": out.get("id"), "viec_cho_ve_may": out.get("pending"),
            "ghi_chu": "Việc sẽ hiện trong DailyFlow khi anh mở app hoặc trong khoảng 15 phút."}


HANDLERS = {"chi_tieu": tool_chi_tieu, "viec_rieng": tool_viec_rieng, "them_viec": tool_them_viec}


def rpc_result(mid, result):
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def rpc_error(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def handle_message(msg):
    """Trả về dict phản hồi, hoặc None cho notification."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return rpc_error(None, -32600, "Invalid Request")
    mid = msg.get("id")
    method = msg.get("method")
    if "id" not in msg:
        return None  # notification (vd. notifications/initialized)
    params = msg.get("params") or {}
    if method == "initialize":
        want = params.get("protocolVersion")
        version = want if want in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
        return rpc_result(mid, {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                                "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS})
    if method == "ping":
        return rpc_result(mid, {})
    if method == "tools/list":
        return rpc_result(mid, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        fn = HANDLERS.get(name)
        if not fn:
            return rpc_error(mid, -32602, f"Unknown tool: {name}")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        try:
            data = fn(args)
            text = json.dumps(data, ensure_ascii=False)
            return rpc_result(mid, {"content": [{"type": "text", "text": text}], "isError": False})
        except RuntimeError as e:
            return rpc_result(mid, {"content": [{"type": "text", "text": str(e)}], "isError": True})
        except Exception:
            return rpc_result(mid, {"content": [{"type": "text", "text": "Lỗi nội bộ khi đọc dữ liệu"}], "isError": True})
    if method in ("resources/list", "prompts/list"):
        return rpc_result(mid, {method.split("/")[0]: []})
    return rpc_error(mid, -32601, f"Method not found: {method}")


class Handler(BaseHTTPRequestHandler):
    server_version = "ThuKyMCP/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # không ghi đường dẫn (có chuỗi bí mật)
        return

    def _ip(self):
        return self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()

    def _send(self, code, body=b"", ctype="application/json", extra=None):
        self.send_response(code)
        if body:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _path_ok(self):
        secret = read_cred("path")
        if len(secret) < 32:
            return False
        got = self.path.split("?")[0].rstrip("/")
        return hmac.compare_digest(got.encode(), f"/mcp/{secret}".encode())

    def _origin_ok(self):
        origin = self.headers.get("Origin")
        return origin is None or origin in ALLOWED_ORIGINS

    def do_POST(self):
        if not self._path_ok():
            self._send(404)
            return
        if not self._origin_ok():
            self._send(403)
            return
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            self._send(413)
            return
        try:
            msg = json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send(400, json.dumps(rpc_error(None, -32700, "Parse error")).encode())
            return
        if isinstance(msg, list):
            replies = [r for r in (handle_message(m) for m in msg) if r is not None]
            out = replies or None
        else:
            out = handle_message(msg)
        if isinstance(msg, dict) and msg.get("method") == "tools/call":
            print(f"tools/call {msg.get('params', {}).get('name')} from {self._ip()}", file=sys.stderr, flush=True)
        if out is None:
            self._send(202)
            return
        self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"))

    def do_GET(self):
        # Không mở luồng SSE: theo MCP, máy chủ trả 405 cho GET.
        self._send(405 if self._path_ok() else 404, extra={"Allow": "POST"} if self._path_ok() else None)

    def do_DELETE(self):
        self._send(405 if self._path_ok() else 404)

    do_PUT = do_PATCH = do_DELETE

    def do_HEAD(self):
        self._send(404)


def main():
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()

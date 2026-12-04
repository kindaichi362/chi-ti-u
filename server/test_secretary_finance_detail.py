"""Tests for GET /v1/secretary/finance/detail (thư ký AI, có số tiền).

    py -3 -I -m unittest D:\\chi-ti-u\\server\\test_secretary_finance_detail.py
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
from http.server import ThreadingHTTPServer
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import backup_server  # noqa: E402

VN = backup_server.VN_TZ


def ms(y, m, d, hh=12, mm=0):
    return int(datetime.datetime(y, m, d, hh, mm, tzinfo=VN).timestamp() * 1000)


NOW = datetime.datetime(2026, 12, 10, 9, 0, tzinfo=VN)

SAMPLE = {
    "format": "chi-tieu-snapshot",
    "version": 1,
    "databaseVersion": 10,
    "createdAt": ms(2026, 12, 10, 2, 30),
    "tables": {
        "accounts": [
            {"id": 1, "name": "Tiền mặt", "type": "CASH", "balance": 2000000.0, "isArchived": False, "isExcludedFromNetWorth": False},
            {"id": 2, "name": "VCB", "type": "BANK", "balance": 15000000.0, "accountNumberMasked": "0011001234567", "bankCode": "VCB"},
            {"id": 3, "name": "Thẻ TPBank", "type": "CREDIT_CARD", "balance": -3000000.0, "creditLimit": 30000000.0, "statementDay": 20, "dueDay": 5},
            {"id": 4, "name": "Ví cũ", "type": "E_WALLET", "balance": 999.0, "isArchived": True},
            {"id": 5, "name": "Sổ hưu", "type": "SAVINGS", "balance": 100000000.0, "isExcludedFromNetWorth": 1},
        ],
        "categories": [
            {"id": 10, "name": "Ăn uống", "type": "EXPENSE", "groupName": "Thiết yếu"},
            {"id": 11, "name": "Cà phê", "type": "EXPENSE", "parentId": 10},
            {"id": 12, "name": "Mua sắm", "type": "EXPENSE", "groupName": "Mong muốn"},
            {"id": 20, "name": "Lương", "type": "INCOME"},
        ],
        "transactions": [
            {"id": 1, "type": "EXPENSE", "amount": 100000.0, "sourceAccountId": 1, "categoryId": 10, "timestamp": ms(2026, 12, 2), "note": "Phở", "paymentStatus": "PAID"},
            {"id": 2, "type": "EXPENSE", "amount": 50000.0, "sourceAccountId": 1, "categoryId": 11, "timestamp": ms(2026, 12, 3), "paymentStatus": "PAID"},
            {"id": 3, "type": "EXPENSE", "amount": 2000000.0, "sourceAccountId": 3, "categoryId": 12, "timestamp": ms(2026, 12, 5), "payeeOrPayer": "Shop A", "paymentStatus": "PAID", "qrAccountNumber": "999888777666"},
            {"id": 4, "type": "INCOME", "amount": 20000000.0, "sourceAccountId": 2, "categoryId": 20, "timestamp": ms(2026, 12, 1), "paymentStatus": "PAID"},
            # Không tính: chuyển khoản, điều chỉnh, đã hủy, tiền gốc vay nợ
            {"id": 5, "type": "TRANSFER", "amount": 5000000.0, "sourceAccountId": 2, "destinationAccountId": 1, "timestamp": ms(2026, 12, 4), "paymentStatus": "PAID"},
            {"id": 6, "type": "ADJUSTMENT", "amount": 300000.0, "sourceAccountId": 1, "timestamp": ms(2026, 12, 4), "paymentStatus": "PAID"},
            {"id": 7, "type": "EXPENSE", "amount": 700000.0, "sourceAccountId": 1, "categoryId": 12, "timestamp": ms(2026, 12, 6), "paymentStatus": "CANCELLED"},
            {"id": 8, "type": "EXPENSE", "amount": 4000000.0, "sourceAccountId": 2, "timestamp": ms(2026, 12, 7), "paymentStatus": "PAID", "debtId": 1},
            # Tháng trước
            {"id": 9, "type": "EXPENSE", "amount": 400000.0, "sourceAccountId": 1, "categoryId": 10, "timestamp": ms(2026, 11, 15), "paymentStatus": "PAID"},
            # Quá cũ cho danh sách 60 ngày, vẫn nằm ngoài 3 tháng
            {"id": 10, "type": "EXPENSE", "amount": 1.0, "sourceAccountId": 1, "categoryId": 10, "timestamp": ms(2026, 6, 1), "paymentStatus": "PAID"},
        ],
        "budgets": [
            {"id": 1, "categoryId": 10, "amountLimit": 300000.0, "monthYear": "2026-12"},
            {"id": 2, "categoryId": 12, "amountLimit": 1000000.0, "monthYear": "2026-11"},
        ],
        "debts": [
            {"id": 1, "type": "I_OWE", "personName": "Anh Nam", "initialAmount": 10000000.0, "remainingAmount": 6000000.0, "dueDate": ms(2026, 12, 20), "isSettled": False},
            {"id": 2, "type": "OWED_TO_ME", "personName": "Bình", "initialAmount": 1000000.0, "remainingAmount": 0.0, "isSettled": True},
        ],
        "goals": [
            {"id": 1, "name": "Mua xe", "targetAmount": 50000000.0, "currentAmount": 10000000.0, "monthlyTarget": 5000000.0, "isCompleted": False},
        ],
        "recurring_bills": [
            {"id": 1, "name": "Tiền điện", "amount": 750000.0, "accountId": 2, "categoryId": 10, "dayOfMonth": 15, "nextDueDate": ms(2026, 12, 15), "isActive": 1},
        ],
        "card_installments": [
            {"id": 1, "cardId": 3, "name": "Điện thoại", "totalAmount": 12000000.0, "monthlyAmount": 1050000.0, "monthCount": 12, "paidMonths": 2, "firstDueDate": ms(2026, 10, 5)},
        ],
    },
}


class DetailExtractTest(unittest.TestCase):
    def setUp(self):
        self.r = backup_server.extract_secretary_finance_detail(SAMPLE, now_dt=NOW)

    def test_month_totals_follow_app_rules(self):
        dec = self.r["thang"][0]
        self.assertEqual(dec["thang"], "2026-12")
        self.assertEqual(dec["chi"], 2150000.0)  # 100k + 50k + 2tr; không tính chuyển, điều chỉnh, hủy, vay nợ
        self.assertEqual(dec["thu"], 20000000.0)
        self.assertEqual(dec["chenh_lech"], 17850000.0)
        self.assertEqual(dec["ngay_da_qua"], 10)
        self.assertEqual(dec["so_ngay_trong_thang"], 31)
        self.assertEqual([m["thang"] for m in self.r["thang"]], ["2026-12", "2026-11", "2026-10"])
        self.assertEqual(self.r["thang"][1]["chi"], 400000.0)

    def test_category_and_group(self):
        dec = self.r["thang"][0]
        cats = {c["danh_muc"]: c["so_tien"] for c in dec["chi_theo_danh_muc"]}
        self.assertEqual(cats, {"Mua sắm": 2000000.0, "Ăn uống": 100000.0, "Ăn uống / Cà phê": 50000.0})
        groups = {g["nhom"]: g["so_tien"] for g in dec["chi_theo_nhom"]}
        self.assertEqual(groups, {"Mong muốn": 2000000.0, "Thiết yếu": 150000.0})

    def test_budget_includes_child_categories(self):
        self.assertEqual(self.r["ngan_sach_thang_nay"], [{"danh_muc": "Ăn uống", "han_muc": 300000.0, "da_chi": 150000.0, "phan_tram": 50.0}])

    def test_accounts_and_net_worth(self):
        names = [a["ten"] for a in self.r["tai_khoan"]]
        self.assertNotIn("Ví cũ", names)  # đã lưu trữ
        self.assertEqual(self.r["tong_tai_san"], 14000000.0)  # 2tr + 15tr - 3tr, không tính sổ hưu
        vcb = next(a for a in self.r["tai_khoan"] if a["ten"] == "VCB")
        self.assertEqual(vcb["so_tk"], "****4567")
        card = next(a for a in self.r["tai_khoan"] if a["ten"] == "Thẻ TPBank")
        self.assertEqual(card["han_muc_the"], 30000000.0)

    def test_debts_goals_and_due_items(self):
        self.assertEqual(len(self.r["vay_no"]), 1)
        self.assertEqual(self.r["vay_no"][0]["con_lai"], 6000000.0)
        self.assertEqual(self.r["muc_tieu"][0]["da_co"], 10000000.0)
        due = [(d["loai"], d["han"], d["so_tien"]) for d in self.r["sap_den_han"]]
        self.assertEqual(due, [("tra_gop_the", "2026-12-05", 1050000.0), ("hoa_don", "2026-12-15", 750000.0), ("vay_no", "2026-12-20", 6000000.0)])

    def test_recent_transactions(self):
        g = self.r["giao_dich_gan_day"]
        ids_amounts = [t["so_tien"] for t in g["danh_sach"]]
        self.assertNotIn(1.0, ids_amounts)  # ngoài 60 ngày
        self.assertEqual(g["danh_sach"][0]["luc"][:10], "2026-12-07")  # mới nhất trước
        shop = next(t for t in g["danh_sach"] if t.get("nguoi_nhan_tra") == "Shop A")
        self.assertEqual(shop["so_tk_nhan"], "****7666")
        self.assertTrue(next(t for t in g["danh_sach"] if t["so_tien"] == 4000000.0)["la_vay_no"])
        self.assertEqual(next(t for t in g["danh_sach"] if t["so_tien"] == 700000.0)["trang_thai"], "CANCELLED")
        transfer = next(t for t in g["danh_sach"] if t["loai"] == "TRANSFER")
        self.assertEqual(transfer["den_tai_khoan"], "Tiền mặt")

    def test_limits_are_clamped(self):
        r = backup_server.extract_secretary_finance_detail(SAMPLE, now_dt=NOW, months=99, days=0, limit=1)
        self.assertEqual(len(r["thang"]), 12)
        self.assertEqual(r["giao_dich_gan_day"]["so_ngay"], 1)
        self.assertLessEqual(len(r["giao_dich_gan_day"]["danh_sach"]), 1)

    def test_empty_backup(self):
        r = backup_server.extract_secretary_finance_detail({}, now_dt=NOW)
        self.assertEqual(r["thang"][0]["chi"], 0.0)
        self.assertEqual(r["giao_dich_gan_day"]["danh_sach"], [])


class DetailEndpointTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="chi-tieu-detail-"))
        (cls.tmp / "latest.json").write_text(json.dumps(SAMPLE), encoding="utf-8")
        (cls.tmp / "token").write_text("backup-token", encoding="utf-8")
        (cls.tmp / "secretary.key").write_text("sec-key", encoding="utf-8")
        cls.old = (backup_server.DATA_DIR, backup_server.TOKEN_FILE, backup_server.SECRETARY_KEY_FILE)
        backup_server.DATA_DIR = cls.tmp
        backup_server.TOKEN_FILE = cls.tmp / "token"
        backup_server.SECRETARY_KEY_FILE = cls.tmp / "secretary.key"
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), backup_server.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        backup_server.DATA_DIR, backup_server.TOKEN_FILE, backup_server.SECRETARY_KEY_FILE = cls.old
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def get(self, path, headers=None, method="GET"):
        req = urllib.request.Request(self.base + path, headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_requires_secretary_key(self):
        self.assertEqual(self.get("/v1/secretary/finance/detail")[0], 401)
        self.assertEqual(self.get("/v1/secretary/finance/detail", {"X-Secretary-Key": "wrong"})[0], 401)
        # mã sao lưu không mở được đường thư ký
        self.assertEqual(self.get("/v1/secretary/finance/detail", {"X-Secretary-Key": "backup-token"})[0], 401)

    def test_ok_with_params(self):
        code, body = self.get("/v1/secretary/finance/detail?months=2&days=400&limit=3", {"X-Secretary-Key": "sec-key"})
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertEqual(len(data["thang"]), 2)
        self.assertEqual(data["giao_dich_gan_day"]["da_tra"], 3)

    def test_bad_params_fall_back(self):
        code, body = self.get("/v1/secretary/finance/detail?months=abc", {"X-Secretary-Key": "sec-key"})
        self.assertEqual(code, 200)
        self.assertEqual(len(json.loads(body)["thang"]), 3)

    def test_write_methods_do_not_touch_backup(self):
        before = (self.tmp / "latest.json").read_bytes()
        for m in ("PUT", "POST", "DELETE"):
            code, _ = self.get("/v1/secretary/finance/detail", {"X-Secretary-Key": "sec-key"}, method=m)
            self.assertIn(code, (401, 404, 405))
        self.assertEqual((self.tmp / "latest.json").read_bytes(), before)

    def test_backup_endpoint_unchanged(self):
        self.assertEqual(self.get("/v1/backup", {"Authorization": "Bearer backup-token"})[0], 200)


if __name__ == "__main__":
    unittest.main()

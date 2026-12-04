#!/bin/bash
# Đưa API chi tiết Chi tiêu + connector MCP thư ký lên VPS. Chạy bằng root trên VPS,
# sau khi đã chép backup_server.py, thu_ky_mcp.py vào /tmp/thu-ky-deploy/.
# Không in khoá hay chuỗi bí mật ra màn hình.
set -euo pipefail
SRC=/tmp/thu-ky-deploy
TS=$(date +%Y%m%d-%H%M%S)
BK=/opt/tpm-backup/thu-ky-$TS
mkdir -p "$BK"

# 1) Chi tiêu: thêm /v1/secretary/finance/detail
cp -a /opt/chi-tieu-backup/backup_server.py "$BK/"
python3 -m py_compile "$SRC/backup_server.py"
install -o root -g root -m 0644 "$SRC/backup_server.py" /opt/chi-tieu-backup/backup_server.py
systemctl restart chi-tieu-backup.service
sleep 1
systemctl is-active --quiet chi-tieu-backup.service || { echo "chi-tieu-backup không chạy, hoàn tác"; cp -a "$BK/backup_server.py" /opt/chi-tieu-backup/; systemctl restart chi-tieu-backup.service; exit 1; }
code=$(curl -s -o /dev/null -w '%{http_code}' -H "X-Secretary-Key: $(cat /etc/chi-tieu-backup/secretary.key)" "http://127.0.0.1:8766/v1/secretary/finance/detail?limit=1")
echo "chi tiết chi tiêu: HTTP $code"
[ "$code" = 200 ] || { echo "lỗi, hoàn tác"; cp -a "$BK/backup_server.py" /opt/chi-tieu-backup/; systemctl restart chi-tieu-backup.service; exit 1; }

# 2) Connector MCP
id thu-ky-mcp >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin thu-ky-mcp
mkdir -p /opt/thu-ky-mcp /etc/thu-ky-mcp
python3 -m py_compile "$SRC/thu_ky_mcp.py"
install -o root -g root -m 0644 "$SRC/thu_ky_mcp.py" /opt/thu-ky-mcp/thu_ky_mcp.py
if [ ! -s /etc/thu-ky-mcp/path.secret ]; then
  umask 077; openssl rand -hex 32 > /etc/thu-ky-mcp/path.secret
fi
chown root:root /etc/thu-ky-mcp/path.secret; chmod 0600 /etc/thu-ky-mcp/path.secret
cat > /etc/systemd/system/thu-ky-mcp.service <<'UNIT'
[Unit]
Description=Thu ky Thanh Phat - read-only MCP connector (chi tieu + viec rieng)
After=network.target chi-tieu-backup.service dailyflow-sync.service

[Service]
Type=simple
User=thu-ky-mcp
Group=thu-ky-mcp
ExecStart=/usr/bin/python3 /opt/thu-ky-mcp/thu_ky_mcp.py
LoadCredential=path:/etc/thu-ky-mcp/path.secret
LoadCredential=chitieu:/etc/chi-tieu-backup/secretary.key
LoadCredential=dailyflow:/etc/dailyflow-sync/secretary.key
Restart=always
RestartSec=5s
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
PrivateDevices=true
NoNewPrivileges=true
ProtectKernelTunables=true
ProtectControlGroups=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
CapabilityBoundingSet=
MemoryMax=128M

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now thu-ky-mcp.service
systemctl restart thu-ky-mcp.service
sleep 1
systemctl is-active thu-ky-mcp.service

# 3) Caddy
if ! grep -q '^thuky.180-93-125-5.sslip.io' /etc/caddy/Caddyfile; then
  cp -a /etc/caddy/Caddyfile "$BK/Caddyfile"
  cat >> /etc/caddy/Caddyfile <<'CADDY'

thuky.180-93-125-5.sslip.io {
    request_body {
        max_size 1MB
    }
    reverse_proxy 127.0.0.1:8770
    header Referrer-Policy "no-referrer"
    header X-Content-Type-Options "nosniff"
}
CADDY
  if ! caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1; then
    echo "Caddyfile lỗi, hoàn tác"; cp -a "$BK/Caddyfile" /etc/caddy/Caddyfile; exit 1
  fi
  systemctl reload caddy
fi
echo "sao lưu: $BK"

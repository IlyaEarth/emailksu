#!/usr/bin/env bash
# Установка «Рассылки» на сервер Ubuntu 22.04 (Timeweb Cloud).
# Ничего не удаляет, VPN (WireGuard) не трогает.
# Запуск: bash setup_server.sh   (или с адресом: bash setup_server.sh rassylka.домен.ru)
set -euo pipefail

echo "=== Установка Рассылки ==="

# 1. Пакеты
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip git nginx certbot python3-certbot-nginx curl

# 2. Код программы
if [ -d /opt/rassylka/.git ]; then
    git -C /opt/rassylka pull --ff-only
else
    git clone https://github.com/IlyaEarth/emailksu.git /opt/rassylka
fi
python3 -m venv /opt/rassylka/.venv
/opt/rassylka/.venv/bin/pip install -q --upgrade pip
/opt/rassylka/.venv/bin/pip install -q -r /opt/rassylka/requirements.txt

# 3. Пароль на вход в веб-интерфейс (случайный)
ACCESS_PASSWORD=$(head -c 24 /dev/urandom | base64 | tr -dc 'a-zA-Z0-9' | head -c 12)

# 4. Служба (постоянно работающая программа, перезапускается сама)
cat > /etc/systemd/system/rassylka.service <<EOF
[Unit]
Description=Rassylka (Yandex drafts web app)
After=network.target

[Service]
WorkingDirectory=/opt/rassylka
Environment=ACCESS_PASSWORD=$ACCESS_PASSWORD
Environment=BIND_HOST=127.0.0.1
ExecStart=/opt/rassylka/.venv/bin/python3 /opt/rassylka/yandex_web_app.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now rassylka >/dev/null 2>&1
systemctl restart rassylka

# 5. Адрес сайта и nginx
DOMAIN="${1:-}"
if [ -z "$DOMAIN" ]; then
    read -rp "Введите адрес сайта (например rassylka.вашдомен.ru): " DOMAIN < /dev/tty
fi

cat > /etc/nginx/sites-available/rassylka <<EOF
server {
    listen 80;
    server_name $DOMAIN;
    client_max_body_size 25m;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 300s;
    }
}
EOF
ln -sf /etc/nginx/sites-available/rassylka /etc/nginx/sites-enabled/rassylka
nginx -t -q && systemctl reload nginx

# Файрвол: если включён — открыть 80/443 (VPN-порт не трогаем)
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
    ufw allow 80/tcp >/dev/null
    ufw allow 443/tcp >/dev/null
fi

# 6. HTTPS-сертификат (сработает, если DNS уже указывает на этот сервер)
HTTPS_OK=1
echo "Получаю HTTPS-сертификат для $DOMAIN ..."
if ! certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos -m "admin@$DOMAIN" --redirect; then
    HTTPS_OK=0
fi

# 7. Ключ для автодеплоя из GitHub
mkdir -p /root/.ssh && chmod 700 /root/.ssh
[ -f /root/.ssh/github_deploy ] || ssh-keygen -t ed25519 -N "" -f /root/.ssh/github_deploy -q
touch /root/.ssh/authorized_keys && chmod 600 /root/.ssh/authorized_keys
PUB=$(cat /root/.ssh/github_deploy.pub)
grep -qF "$PUB" /root/.ssh/authorized_keys || echo "$PUB" >> /root/.ssh/authorized_keys

IP=$(curl -s -4 -m 10 ifconfig.me || echo "194.87.49.169")

echo
echo "======================================================"
echo "  ГОТОВО!"
echo
echo "  Адрес сайта:   https://$DOMAIN"
echo "  Логин:         admin (или любой)"
echo "  Пароль входа:  $ACCESS_PASSWORD"
echo
if [ "$HTTPS_OK" = 0 ]; then
echo "  ВНИМАНИЕ: HTTPS пока не получился — обычно это значит,"
echo "  что DNS-запись ещё не заработала. Подождите 10-30 минут"
echo "  и выполните:  certbot --nginx -d $DOMAIN"
echo
fi
echo "  Для автодеплоя из GitHub откройте в репозитории:"
echo "  Settings -> Secrets and variables -> Actions и добавьте:"
echo "    Secret  SERVER_HOST      = $IP"
echo "    Secret  SERVER_USER      = root"
echo "    Secret  SSH_PRIVATE_KEY  = ключ между линиями ниже"
echo "    Variable DEPLOY_ENABLED  = true   (вкладка Variables!)"
echo
echo "----- СКОПИРУЙТЕ ВСЁ МЕЖДУ ЛИНИЯМИ (включая BEGIN/END) -----"
cat /root/.ssh/github_deploy
echo "----- КОНЕЦ КЛЮЧА -----"
echo "======================================================"

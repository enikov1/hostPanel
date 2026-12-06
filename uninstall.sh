#!/usr/bin/env bash
# HostPanel — удаление панели с сервера.
# Файлы сайтов (/var/www), state.json, бэкапы и сертификаты НЕ трогаются.
set -euo pipefail
PANEL_HOME="${PANEL_HOME:-/opt/hostpanel}"
PANEL_TLS_PORT="${PANEL_TLS_PORT:-7222}"
case "$PANEL_TLS_PORT" in
    ''|*[!0-9]*) PANEL_TLS_PORT=7222 ;;
esac

echo "==> Остановка службы"
systemctl stop hostpanel 2>/dev/null || true
systemctl disable hostpanel 2>/dev/null || true
rm -f /etc/systemd/system/hostpanel.service
systemctl daemon-reload

echo "==> Удаление панели ($PANEL_HOME/panel)"
rm -rf "$PANEL_HOME/panel" "$PANEL_HOME/admin.txt" "$PANEL_HOME/admin.json"

echo "==> Удаление консольного клиента hcp"
rm -f /usr/local/bin/hcp /usr/local/bin/hcp-*

echo "==> Удаление nginx-фронта панели"
rm -f /etc/nginx/sites-enabled/hostpanel-admin.conf \
      /etc/nginx/sites-available/hostpanel-admin.conf \
      /etc/nginx/sites-enabled/hostpanel-admin \
      /etc/nginx/sites-available/hostpanel-admin
if command -v nginx >/dev/null 2>&1; then
    nginx -t >/dev/null 2>&1 && systemctl reload nginx || true
fi

echo "==> Удаление fail2ban и logrotate"
rm -f /etc/fail2ban/jail.d/hostpanel.local \
      /etc/fail2ban/filter.d/hostpanel.conf \
      /etc/fail2ban/jail.d/hostpanel-sites.local \
      /etc/fail2ban/filter.d/hostpanel-sites.conf \
      /etc/logrotate.d/hostpanel
if command -v fail2ban-client >/dev/null 2>&1; then
    fail2ban-client reload >/dev/null 2>&1 || true
fi

echo "==> Закрытие порта панели в ufw"
if command -v ufw >/dev/null 2>&1; then
    ufw delete allow "$PANEL_TLS_PORT/tcp" >/dev/null 2>&1 || true
fi

echo "Готово. Данные (state.json, бэкапы, сертификаты, логи) остались в"
echo "$PANEL_HOME. Пользователь hostpanel оставлен, чтобы не потерять"
echo "права на эти файлы; удалите его вручную после очистки каталога."
echo "Для полного удаления данных: rm -rf $PANEL_HOME"

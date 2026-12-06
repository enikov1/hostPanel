#!/bin/bash
# Ручное обновление HostPanel из готового архива.
#   bash update-server.sh 2.45.2
# Скрипт останавливает службу, проверяет архив, делает бэкап текущей панели
# и при неудачном запуске автоматически возвращает прежнюю версию.
set -euo pipefail

VER="${1:-}"
if [ -z "$VER" ]; then
    echo "использование: $0 <версия>  (например: $0 2.45.2)" >&2
    exit 1
fi
# версия — только цифры и точки: она попадает в имена путей
[[ "$VER" =~ ^[0-9]+(\.[0-9]+)+$ ]] || {
    echo "ОШИБКА: некорректная версия: $VER" >&2
    exit 1
}

ARCHIVE="/root/hostpanel-${VER}.tar.gz"
[ -f "$ARCHIVE" ] || {
    echo "ОШИБКА: нет архива $ARCHIVE" >&2
    exit 1
}

STAGE="$(mktemp -d /root/hp-update-XXXXXX)"
trap 'rm -rf "$STAGE"' EXIT
tar xzf "$ARCHIVE" -C "$STAGE"
SRC="$STAGE/hostpanel-$VER"
[ -f "$SRC/panel/server.py" ] || {
    echo "ОШИБКА: в архиве нет hostpanel-$VER/panel/server.py" >&2
    exit 1
}
[ -f "$SRC/VERSION" ] && [ "$(tr -d '[:space:]' < "$SRC/VERSION")" = "$VER" ] || {
    echo "ОШИБКА: VERSION внутри архива не совпадает с $VER" >&2
    exit 1
}

BACKUP="/opt/hostpanel/panel.bak-$(date +%Y%m%d-%H%M%S)"
NEW="/opt/hostpanel/panel.new"
OLD="/opt/hostpanel/panel.old"
rm -rf "$NEW" "$OLD"

echo "==> Остановка службы и бэкап текущей панели"
systemctl stop hostpanel 2>/dev/null || true
cp -a /opt/hostpanel/panel "$BACKUP"
cp -a "$SRC/panel" "$NEW"

echo "==> Замена файлов"
mv /opt/hostpanel/panel "$OLD"
mv "$NEW" /opt/hostpanel/panel

if systemctl start hostpanel && sleep 3 && \
        systemctl is-active --quiet hostpanel; then
    echo "$VER" > /opt/hostpanel/VERSION
    chown -R hostpanel:hostpanel /opt/hostpanel/panel /opt/hostpanel/VERSION
    chmod -R go-w /opt/hostpanel/panel
    rm -rf "$OLD"
    echo "==> Обновлено до $VER. Бэкап: $BACKUP"
else
    echo "ОШИБКА: панель не запустилась — возвращаю прежнюю версию" >&2
    rm -rf /opt/hostpanel/panel
    mv "$OLD" /opt/hostpanel/panel
    systemctl start hostpanel 2>/dev/null || true
    echo "Откат выполнен; бэкап: $BACKUP" >&2
    exit 1
fi

curl -fsS http://127.0.0.1:8080/api/login-state >/dev/null 2>&1 && \
    echo "==> HTTP-проверка панели пройдена" || \
    echo "ПРЕДУПРЕЖДЕНИЕ: /api/login-state не ответил" >&2

#!/usr/bin/env bash
# ============================================================
# Instala el hang watchdog anti-cuelgues (systemd, root).
# Uso: sudo bash install.sh
# Idempotente: se puede relanzar cuando quieras.
# ============================================================
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Ejecutar como root: sudo bash $0" >&2; exit 1; }
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_TOOLS="$HERE/../tools/decode_bert.py"

install -D -m 755 "$HERE/hang-watchdog.sh" /usr/local/sbin/hang-watchdog.sh
install -D -m 644 "$HERE/hang-watchdog.service" /etc/systemd/system/hang-watchdog.service
install -D -m 644 "$HERE/hang-watchdog.timer" /etc/systemd/system/hang-watchdog.timer
if [[ -f "$REPO_TOOLS" ]]; then
    install -D -m 755 "$REPO_TOOLS" /usr/local/libexec/hang-watchdog-decode.py
fi

systemctl daemon-reload
systemctl enable --now hang-watchdog.timer
# ejecución inmediata: forense del boot actual (incluye captura BERT)
systemctl start hang-watchdog.service

echo
echo "=== estado del timer ==="
systemctl list-timers hang-watchdog.timer --no-pager
echo
echo "=== watchdog.log (últimas líneas) ==="
tail -n 15 /var/log/hang-watchdog/watchdog.log 2>/dev/null || echo "(log vacío)"
echo
echo "OK. Logs: /var/log/hang-watchdog/  |  journal: journalctl -t hang-watchdog"
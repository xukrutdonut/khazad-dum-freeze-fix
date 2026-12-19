#!/usr/bin/env bash
# ============================================================
# hang-watchdog — Khazad-dum: detección de cuelgues y reinicios
# silenciosos (validación C-states + bug xe/RC6 GGTT).
#
# systemd timer (cada 5 min + al arrancar). Cada ejecución:
#   1. Heartbeat: epoch + fecha ISO + boot_id + uptime a
#      /var/log/hang-watchdog/heartbeats.log. Tras un cuelgue +
#      power-cycle manual, el hueco del log marca la ventana.
#   2. Forense de arranque (primera ejecución de cada boot, una vez
#      por boot_id):
#      a. BERT: si la tabla de errores de firmware está activa, se
#         copia y decodifica; dedup por sha256 (misma copia = no hay
#         crash nuevo; copia distinta = WARNING + decodificado).
#      b. Boot anterior: fin limpio (marcadores de shutdown en el
#         journal) o abrupto (posible cuelgue / reinicio silencioso).
#      c. Estado del crash kernel de kdump (armado o no).
#
# Logs: /var/log/hang-watchdog/watchdog.log + journal:
#   journalctl -t hang-watchdog
# Heartbeats: /var/log/hang-watchdog/heartbeats.log
# ============================================================
set -u

LOG_DIR=/var/log/hang-watchdog
HB="$LOG_DIR/heartbeats.log"
LOG="$LOG_DIR/watchdog.log"
DECODER=/usr/local/libexec/hang-watchdog-decode.py
[[ -f "$DECODER" ]] || DECODER=/home/arkantu/workspace/khazad-dum-freeze-fix/tools/decode_bert.py

mkdir -p "$LOG_DIR" 2>/dev/null || exit 0
chmod 755 "$LOG_DIR" 2>/dev/null || true

log() {
    printf '%s %s\n' "$(date -Is)" "$*" >> "$LOG"
    logger -t hang-watchdog -- "$*" 2>/dev/null || true
}

# --- 1. Heartbeat ----------------------------------------------
{
    printf '%s %s boot_id=%s uptime_s=%s\n' \
        "$(date +%s)" "$(date -Is)" \
        "$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)" \
        "$(cut -d' ' -f1 /proc/uptime 2>/dev/null)"
} >> "$HB"
# acotar el log (~20k líneas ≈ 70 días a intervalos de 5 min)
if [[ $(wc -l < "$HB" 2>/dev/null || echo 0) -gt 20000 ]]; then
    tail -n 10000 "$HB" > "$HB.tmp" && mv "$HB.tmp" "$HB"
fi

# --- 2. Forense de arranque (una vez por boot) ------------------
BOOT_ID="$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)"
MARKER="$LOG_DIR/.boot-analyzed-${BOOT_ID:0:8}"
[[ -f "$MARKER" ]] && exit 0
touch "$MARKER" 2>/dev/null || exit 0
ls -1t "$LOG_DIR"/.boot-analyzed-* 2>/dev/null | tail -n +31 | xargs -r rm -f

log "FORENSICS start (boot_id=${BOOT_ID:0:8})"

# 2a. BERT — reinicios silenciosos de firmware
BERT_SRC=/sys/firmware/acpi/tables/data/BERT
if [[ -e "$BERT_SRC" ]]; then
    SIZE="$(stat -c %s "$BERT_SRC" 2>/dev/null || echo '?')"
    NEW_HASH="$(sha256sum "$BERT_SRC" 2>/dev/null | cut -d' ' -f1)"
    PREV_FILE="$(ls -1t "$LOG_DIR"/bert-*.bin 2>/dev/null | head -1)"
    PREV_HASH=""
    [[ -n "$PREV_FILE" ]] && PREV_HASH="$(sha256sum "$PREV_FILE" | cut -d' ' -f1)"
    if [[ -n "$PREV_HASH" && "$NEW_HASH" == "$PREV_HASH" ]]; then
        log "BERT: tabla activa (${SIZE} B) pero idéntica a la última copia — sin crash nuevo"
    else
        DST="$LOG_DIR/bert-$(date +%Y%m%d-%H%M%S).bin"
        if cp "$BERT_SRC" "$DST" 2>/dev/null; then
            chmod 644 "$DST" 2>/dev/null || true
            log "BERT: REGISTRO NUEVO (${SIZE} B, sha256 ${NEW_HASH:0:16}...) -> $DST"
            if [[ -f "$DECODER" ]] && command -v python3 >/dev/null 2>&1; then
                DEC="${DST%.bin}-decoded.txt"
                if python3 "$DECODER" "$DST" > "$DEC" 2>&1; then
                    chmod 644 "$DEC" 2>/dev/null || true
                    log "BERT: decodificado -> $DEC"
                else
                    log "BERT: fallo decodificando (ver $DEC)"
                fi
            else
                log "BERT: decodificador no encontrado ($DECODER) — solo copia cruda"
            fi
        else
            log "BERT: tabla activa (${SIZE} B) pero no se pudo copiar (¿permisos?)"
        fi
    fi
else
    log "BERT: sin tabla activa (sin errores de firmware desde el último power-cycle)"
fi

# 2b. ¿Cómo terminó el boot anterior?
PREV="$(journalctl -b -1 -q --no-pager 2>/dev/null | tail -30)"
if [[ -z "$PREV" ]]; then
    log "PREV-BOOT: sin journal del boot anterior"
elif printf '%s\n' "$PREV" | grep -qiE 'systemd-shutdown|Journal stopped|shutdown|reboot|power[ -]?off|halt'; then
    log "PREV-BOOT: fin limpio (marcadores de shutdown presentes)"
else
    log "PREV-BOOT: WARNING — fin abrupto sin marcadores de shutdown (posible cuelgue o reinicio silencioso)"
    printf '%s\n' "$PREV" | sed 's/^/PREV-BOOT-LAST| /' >> "$LOG"
fi

# 2c. kdump
KEXEC="$(cat /sys/kernel/kexec_crash_loaded 2>/dev/null || echo '?')"
if [[ "$KEXEC" == "1" ]]; then
    log "KDUMP: crash kernel armado"
else
    log "KDUMP: WARNING — crash kernel NO armado (loaded=$KEXEC)"
fi

log "FORENSICS done"
exit 0
#!/usr/bin/env bash
# ============================================================
# X1 Carbon Gen 13 (Lunar Lake / ARL-P) — parche xe GGTT/RC6
# (force-wake en escrituras GGTT) — instalador Ubuntu/Debian (DKMS).
#
# Adaptado de install-arch.sh de:
#   https://github.com/jcartu/x1-carbon-gen13-lunar-lake-reboot-fix
# (fix de 2 partes: force-wake GGTT + DPT fuera de stolen memory;
#  la parte DPT ya viene resuelta upstream en >= 7.3 — XE_BO_FLAG_STOLEN
#  eliminado, DPT con XE_BO_FLAG_FORCE_WC por defecto — así que solo se
#  aplican los hunks de xe_ggtt.c, verificados hunks a hunks contra v7.3.1).
#
# El paquete DKMS debe estar en el MISMO directorio que este script:
#   ./xe-lnlfix-1.0/
#
# Uso:  sudo bash install-ubuntu.sh
# Idempotente: si el módulo ya está instalado con el marker correcto,
# se salta la compilación y solo refresca el initramfs.
# ============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PKG_SRC="$SCRIPT_DIR/xe-lnlfix-1.0"
PKG="xe-lnlfix"
PKGVER="1.0"
MARKER="lnlfix-1.0-forcewake-tlb"
KVER="$(uname -r)"
DKMS_DIR="/lib/modules/${KVER}/updates/dkms"

[[ $EUID -eq 0 ]] || { echo "Ejecutar como root: sudo bash $0" >&2; exit 1; }
[[ -d "$PKG_SRC" ]] || { echo "No existe el paquete DKMS: $PKG_SRC" >&2; exit 1; }
[[ -f "/usr/lib/modules/${KVER}/build/Makefile" ]] || { echo "Faltan headers del kernel ${KVER}" >&2; exit 1; }

# Re-ejecución idempotente: saltar compilación si el módulo ya está instalado con el marker
SKIP=0
for f in "$DKMS_DIR/xe.ko.zst" "$DKMS_DIR/xe.ko"; do
    if [[ -f "$f" && "$(modinfo -F version "$f" 2>/dev/null)" == "$MARKER" ]]; then
        SKIP=1
        echo "== Módulo ya instalado con marker ($f); se salta la compilación"
        break
    fi
done

if [[ $SKIP -eq 0 ]]; then
    echo "== 1/4  Instalando paquete DKMS (compila: unos minutos)"
    dkms remove -m "$PKG" -v "$PKGVER" --all >/dev/null 2>&1 || true
    rm -rf "/usr/src/${PKG}-${PKGVER}"
    cp -a "$PKG_SRC" "/usr/src/${PKG}-${PKGVER}"
    chmod +x "/usr/src/${PKG}-${PKGVER}/build.sh"
    dkms add -m "$PKG" -v "$PKGVER"
    dkms install -m "$PKG" -v "$PKGVER" -k "$KVER"

    echo "== 2/4  Verificando módulo instalado en disco"
    INSTALLED=""
    for f in "$DKMS_DIR/xe.ko.zst" "$DKMS_DIR/xe.ko"; do
        [[ -f "$f" ]] && { INSTALLED="$f"; break; }
    done
    [[ -n "$INSTALLED" ]] || { echo "ERROR: no hay xe.ko(.zst) en $DKMS_DIR" >&2; exit 1; }
    VER="$(modinfo -F version "$INSTALLED")"
    [[ "$VER" == "$MARKER" ]] || { echo "ERROR: marker='$VER', se esperaba '$MARKER'" >&2; exit 1; }
    echo "   OK: $INSTALLED -> $VER"
else
    echo "== 1-2/4  Saltados (módulo ya instalado)"
fi

echo "== 3/4  Actualizando initramfs (xe está en /etc/initramfs-tools/modules)"
update-initramfs -u -k "$KVER"

echo "== 4/4  Verificando la copia embebida en el initrd"
if lsinitramfs "/boot/initrd.img-${KVER}" 2>/dev/null | grep -q "updates/dkms/xe\.ko"; then
    echo "   OK: el initrd lleva updates/dkms/xe.ko (la parcheada)"
else
    echo "   AVISO: no se ve la copia parcheada en el initrd. Comprueba:"
    echo "     lsinitramfs /boot/initrd.img-${KVER} | grep xe.ko"
fi

cat <<EOF

== REINICIA cuando te convenga y verifica que el parche está activo:

   cat /sys/module/xe/version    # debe decir: $MARKER  (módulo EN EJECUCIÓN)
   modinfo -F version xe         # debe decir: $MARKER  (módulo en disco)

Si /sys/module/xe/version muestra el marker, el fix está activo y la
máquina debería dejar de reiniciarse sola.

Para deshacer (volver al módulo stock):
   sudo dkms remove -m ${PKG} -v ${PKGVER} --all
   sudo update-initramfs -u -k ${KVER}
   (dkms archiva el módulo stock de ${KVER} y lo restaura al desinstalar)
EOF
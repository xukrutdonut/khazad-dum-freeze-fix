# Khazad-dum (Arrow Lake-P): cuelgues duros por C-states y reinicios silenciosos por el bug de xe/RC6 — diagnóstico completo

Dos clases de fallo distintas en la misma máquina, ambas en la pila de
energía/GPU Intel. Una es de plataforma (C-states → cuelgues duros sin
traza), la otra es un bug de `drm/xe` (escrituras GGTT sin force-wake con
la GPU en RC6 → power-cycle del firmware sin traza). Esta repo documenta
el diagnóstico de ambas, la evidencia del registro BERT del crash del
19-dic-2026 y la solución.

## TL;DR

| Problema | Síntoma | Causa | Solución | Estado |
|---|---|---|---|---|
| Cuelgues duros | Freeze total, journal cortado a media frase, sin oops/panic/MCE, TCO no dispara | C-states profundos / ASPM PCIe en Arrow Lake-P | `intel_idle.max_cstate=1 pcie_aspm=off pcie_port_pm=off` | Mitigado desde 18-dic-2026 11:19, verificación 96 h en curso |
| Reinicios silenciosos | Reboot sin traza: journal cortado, kdump vacío, `BERT: Skipped 1 error records` en el boot siguiente | Bug `drm/xe`: escrituras GGTT PTE sin force-wake con GPU en RC6 → reset del PMC por firmware | Parche force-wake GGTT (`xe_ggtt.c`); la parte DPT ya viene resuelta upstream en ≥ 7.3 | **Aplicado y activo desde el boot del 19-dic-2026 12:34** (DKMS `xe-lnlfix`, ver "Aplicación en Ubuntu") |

**kdump no captura nada del segundo problema** porque no es un crash del
kernel: el firmware detecta un error fatal y reinicia la plataforma antes
de que el kernel pueda registrar nada. La única huella es el registro BERT.

## La máquina

- Khazad-dum: iGPU Intel Arrow Lake (PCI `8086:7d51`), driver `xe`
  (i915 excluido con `i915.force_probe=!7d51`).
- Kernel `7.3.0-15-generic` (Ubuntu 7.3.5), kdump-tools configurado
  (`crashkernel=...` + `kexec -p` con cmdline en `/var/crash/kexec_cmd`).

## Problema 1 — Cuelgues duros (C-states / ASPM)

**Síntomas**: freeze total (pantalla y ratón congelados), el journal del
boot anterior termina a media frase, sin oops, sin panic, sin MCE, pstore
vacío. El watchdog TCO (armado por PID 1, 113 s) no llega a disparar: la
CPU se detiene por debajo del sistema operativo → capa de plataforma
(firmware/gestión de energía), no del kernel.

**Contexto previo (oct-nov 2026)**: cuelgues por `TLB invalidation fence
timeout` del `xe` (bug `Wa_22016122933`, sin merge), parcheados en kernel
propio. El parche quitó los stalls de TLB pero los cuelgues en reposo
continuaron → la capa de debajo del kernel (ver sección "ARL + xe" de la
skill `homelab-system-troubleshooting` de Hermes).

**Mitigación** (GRUB `GRUB_CMDLINE_LINUX_DEFAULT`, activa desde el boot
del 18-dic-2026 11:19):

```
intel_idle.max_cstate=1   # prohíbe C-states profundos (núcleo)
pcie_aspm=off             # sin ASPM PCIe
pcie_port_pm=off          # sin runtime PM de puertos PCIe
intel_iommu=off iommu=off # DMAR fuera (parte del cmdline de mitigación)
```

**Verificación**: ventana de 96 h de uptime sin cuelgues, inicio
18-dic-2026 11:19, cierre 22-dic-2026 11:19, con comprobación diaria por
cron. A 18-dic-2026 11:45: en ventana. El evento del 19-dic-2026 05:41
**no fue un cuelgue** sino un reinicio silencioso (problema 2).

## Problema 2 — Reinicios silenciosos sin traza (xe GGTT/RC6)

**Evento 19-dic-2026 05:41**: la máquina se reinicia sin traza alguna.
Journal del boot anterior cortado a media frase; sin panic; **kdump no
produjo vmcore** (estaba armado). En el boot siguiente, dmesg:

```
BERT: [Hardware Error]: Skipped 1 error records
BERT: [Hardware Error]: Total records found: 1
```

**Por qué no hay traza de kernel**: el firmware detecta un error fatal y
hace power-cycle de la plataforma antes de que el kernel pueda registrar
nada. No es oops ni panic: kdump (que captura crashes del kernel) no ve
nada. La única huella es el registro BERT.

**Dónde está el registro**: el kernel omite en el log los registros BERT
de más de 1024 bytes (`drivers/acpi/apei/bert.c`); el registro completo
queda en `/sys/firmware/acpi/tables/data/BERT` (solo root) y es de **un
solo uso**: se sobreescribe con el próximo crash. Hay que copiarlo en el
minuto uno (`sudo cp ... /var/tmp/BERT-$(date +%F).bin`).

### El registro BERT, decodificado

22468 bytes = status block de 20 B (`error_severity=FATAL`,
`data_length=22448`) + 9 secciones. Layout **plano** de firmware Intel
cliente (sin cabecera de registro CPER): cada sección lleva el GUID al
principio — `GUID(16) + severity(u32)@16 + rev(u16)@20 + length(u32)@24`;
cabecera de 72 B si `rev >= 0x0300`, 64 B si no.

Las 9 secciones son **todas FATAL "Firmware Error Record Reference"**
(GUID `81212a96-09ed-4996-9471-8d729c8e69ed`, sección del capítulo 2.10
de UEFI 2.7 "Error Record Reference"), con tamaños
8224+8224+2592+72+544+1056+72+472+544 = 21800 B (+9×72 cabeceras +20
status = 22468 ✓). Ver `evidence/bert-decoded.txt` (salida de
`tools/decode_bert.py`) y `evidence/bert-crash-20261219.bin` (raw,
sha256 `bfb4183d73a8e56d46ca14a39fc8e69c11979431af2ff543c4de412a259b5720`).

**Comparación con el bug conocido upstream** (X1 Carbon Gen 13, Lunar
Lake): misma huella — secciones FATAL "Firmware Error Record Reference"
con el mismo GUID; allí 4 secciones (19408+3616+72+4128 B). Los tamaños
exactos dependen de plataforma/BIOS; lo que vale como firma es: un solo
registro BERT, FATAL, todas las secciones del mismo GUID.

### Causa raíz (drm/xe)

En Xe2 iGPU el driver escribe PTEs de GGTT sin retener el force-wake del
GT; con la GPU en RC6 (estado de Repositorio de Contacto 6) las
escrituras se pierden → reset global del PMC → power-cycle de la
plataforma. Se agrava con la DPT (page table de display) en stolen
memory. Arreglo upstream **no mergeado** a 7.3 (verificado en el árbol:
0 referencias a `force_wake` en `xe_ggtt.c`):

- Serie: <https://patchwork.freedesktop.org/series/169514/>
- Issue: <https://gitlab.freedesktop.org/drm/xe/kernel/-/issues/7513>

**Solución verificada upstream** (20 crashes → 0 tras aplicar los
parches): <https://github.com/jcartu/x1-carbon-gen13-lunar-lake-reboot-fix>
— dos parches: (1) envoltura `xe_with_force_wake` en las escrituras GGTT
PTE; (2) no usar stolen memory para la DPT. **No es fallo de hardware**:
allí se reprodujeron 20 crashes y 0 tras el parche; RMA inútil.

## Cmdline de mitigación actual (verificado en `/proc/cmdline`)

```
BOOT_IMAGE=/boot/vmlinuz-7.3.0-15-generic root=UUID=... ro
intel_iommu=off iommu=off intel_idle.max_cstate=1 quiet splash
pcie_aspm=off intel_iommu=off iommu=off xe.force_probe=7d51
i915.force_probe=!7d51 crashkernel=2G-4G:320M,... pcie_port_pm=off
```

Los duplicados de `intel_iommu`/`crashkernel` vienen de append sucesivos
a `GRUB_CMDLINE_LINUX_DEFAULT`; son inocuos. `xe.force_probe=7d51` +
`i915.force_probe=!7d51` fuerzan el driver `xe` para esta iGPU.

## Aplicación en Ubuntu (19-dic-2026)

El parche se ha aplicado como **módulo DKMS `xe-lnlfix/1.0`** sobre los
headers `7.3.0-15-generic`, sin recompilar el kernel. Contenido:

- `install-ubuntu.sh` — instalador (idempotente; requiere el paquete al
  lado). `sudo bash install-ubuntu.sh`.
- `xe-lnlfix-1.0/` — paquete DKMS: fuente `drm/xe` de `gregkh/linux`
  v7.3.1 con los hunks de force-wake aplicados + `build.sh` + `dkms.conf`
  (`AUTOINSTALL=yes`, sobrevive a updates de kernel).
- `patches/lnl-reboot-fix-v7.3.1-ggtt-only.patch` — los hunks aplicados
  (solo `xe_ggtt.c`), tal cual se aplicaron contra v7.3.1.

Decisiones de adaptación:

- **Solo el parche 1 (force-wake GGTT)**. El parche 2 (DPT fuera de
  stolen memory) **ya está resuelto upstream en ≥ 7.3**:
  `XE_BO_FLAG_STOLEN` fue eliminado y la DPT se asigna con
  `XE_BO_FLAG_FORCE_WC` por defecto (verificado en v7.3.1). Aplicar el
  parche 2 tal cual corrompe `xe_fb_pin.c` (la firma de
  `__xe_pin_fb_vma_dpt` cambió: 8 argumentos). El WA `22019338487`
  tampoco hace falta en esta plataforma.
- Un hunk del parche aplica con fuzz 1 en v7.3.1 (línea desplazada);
  el resto limpio (`patch -p1 --fuzz=3`).
- El paquete arrastra los headers de `i915/display` que `drm/xe`
  consume vía `compat-i915-headers`; `build.sh` resuelve los
  placeholders `@XEDIR@`/`@I915DISPLAY@` en tiempo de build DKMS.
- Marker de verificación: `modinfo -F version xe` →
  `lnlfix-1.0-forcewake-dpt`; tras el reinicio,
  `cat /sys/module/xe/version` debe imprimir lo mismo.
- `depmod` resuelve `updates` antes que `kernel` y `update-initramfs`
  embebe la copia parcheada (`xe` figura en
  `/etc/initramfs-tools/modules`).

Estado **verificado tras el reinicio del 19-dic-2026 12:34**: DKMS
`installed`; `modinfo -n xe` resuelve a
`/lib/modules/7.3.0-15-generic/updates/dkms/xe.ko.zst`; el initramfs
embebe la copia parcheada (`lsinitramfs` → `updates/dkms/xe.ko.zst`);
`/sys/module/xe/version` → `lnlfix-1.0-forcewake-dpt` (módulo en
ejecución = parcheado); kdump armado (`kexec_crash_loaded=1`).

Para deshacer: `sudo dkms remove -m xe-lnlfix -v 1.0 --all && sudo
update-initramfs -u` (dkms archiva el módulo stock y lo restaura).

## Watchdog anti-cuelgues (Khazad-dum, Ubuntu)

`hang-watchdog/` es un timer systemd de vigilancia de la máquina:

- **Heartbeat cada 5 min** (`/var/log/hang-watchdog/heartbeats.log`):
  epoch + fecha ISO + boot_id + uptime. Tras un cuelgue + power-cycle
  manual, el hueco del log marca la ventana exacta del freeze.
- **Forense en el primer execution de cada boot** (una vez por boot_id):
  - **BERT**: si la tabla de errores de firmware está activa, la copia y
    la decodifica (`tools/decode_bert.py`), con dedup por sha256 — una
    copia distinta a la anterior = reinicio silencioso nuevo (WARNING en
    el log).
  - **Boot anterior**: fin limpio (marcadores de shutdown en el journal)
    o abrupto (posible cuelgue/reinicio silencioso; vuelca las últimas
    líneas al log).
  - **kdump**: avisa si el crash kernel deja de estar armado.

Instalación (idempotente):

```bash
sudo bash hang-watchdog/install.sh
```

Logs: `/var/log/hang-watchdog/` (`watchdog.log`, `heartbeats.log`, copias
BERT crudas + decodificadas) y journal del sistema
(`journalctl -t hang-watchdog`).

## Pendiente

1. ~~Reiniciar y verificar el marker en `/sys/module/xe/version`~~ —
   hecho el 19-dic-2026 12:34: el marker es
   `lnlfix-1.0-forcewake-dpt`.
2. Comprobar que desaparecen los reinicios silenciosos: el watchdog
   `hang-watchdog/` captura y decodifica el BERT de cada boot; un
   registro distinto al anterior indicaría un crash nuevo (misma firma =
   el evento del 19-dic 05:41 re-serializado por el firmware).
3. Con la ventana de 96 h completada sin cuelgues (cierre
   22-dic-2026 11:19), decidir si relajar la mitigación de C-states
   (re-habilitar C-states de uno en uno midiendo temperatura/consumo) —
   el parche de xe ataca los reinicios, la mitigación de C-states
   ataca los cuelgues; son independientes.

## Referencias

- Solución upstream: <https://github.com/jcartu/x1-carbon-gen13-lunar-lake-reboot-fix>
- Patchwork drm/xe: <https://patchwork.freedesktop.org/series/169514/>
- Issue drm/xe#7513: <https://gitlab.freedesktop.org/drm/xe/kernel/-/issues/7513>
- Kernel: `drivers/acpi/apei/bert.c` (registro BERT, límite 1024 B en log)
- Skill Hermes `homelab-system-troubleshooting`, secciones "ARL + xe" y
  "Intel Arrow Lake iGPU: GPU HANGs con i915 → cambiar a xe".
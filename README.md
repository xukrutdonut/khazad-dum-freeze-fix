# Khazad-dum (Arrow Lake-P): cuelgues duros por C-states y bugs de la iGPU xe (GGTT/RC6 + TLB invalidation) — diagnóstico y solución

Tres clases de fallo distintas en la misma máquina, todas en la pila de
energía/GPU Intel: (1) **plataforma** — C-states profundos → cuelgues duros
sin traza; (2) **bug `drm/xe`** — escrituras GGTT sin force-wake con la GPU
en RC6 → power-cycle del firmware sin traza (huella BERT); (3) **bug
`drm/xe`** — la invalidación de TLB se estanca (`Wa_22016122933`) →
`TLB invalidation fence timeout` y cuelgue duro. Esta repo documenta el
diagnóstico de los tres, la evidencia (registro BERT del 19-dic y journal
del freeze TLB) y la solución: paquete DKMS `xe-lnlfix` con los dos parches
de xe + mitigación de C-states + watchdog anti-cuelgues.

## TL;DR

| Problema | Síntoma | Causa | Solución | Estado |
|---|---|---|---|---|
| Cuelgues duros | Freeze total, journal cortado a media frase, sin oops/panic/MCE, TCO no dispara | C-states profundos / ASPM PCIe en Arrow Lake-P | `intel_idle.max_cstate=1 pcie_aspm=off pcie_port_pm=off` | Mitigado desde 18-dic-2026 11:19, verificación 96 h en curso |
| Reinicios silenciosos | Reboot sin traza: journal cortado, kdump vacío, `BERT: Skipped 1 error records` en el boot siguiente | Bug `drm/xe`: escrituras GGTT PTE sin force-wake con GPU en RC6 → reset del PMC por firmware | Parche force-wake GGTT (`xe_ggtt.c`); la parte DPT ya viene resuelta upstream en ≥ 7.3 | **Aplicado y activo desde el boot del 19-dic-2026 12:34** (DKMS `xe-lnlfix`, ver "Aplicación en Ubuntu") |
| Cuelgue por TLB | Freeze duro; en el journal `*ERROR* TLB invalidation fence timeout` y corte abrupto; **sin** registro BERT | Bug `drm/xe` `Wa_22016122933`: memoria compartida CPU↔GuC del media GT mapeada cacheada en el CPU → lee vista rancia del CTB G2H y el fence de 2.25 s expira | Parche `Wa_22016122933` (mapeo coherente) integrado en el DKMS `xe-lnlfix` | **Aplicado y activo desde el boot del 19-dic-2026 17:17** |

**kdump no captura nada del reinicio silencioso (problema 2)** porque no es
un crash del kernel: el firmware detecta un error fatal y reinicia la
plataforma antes de que el kernel pueda registrar nada. La única huella es
el registro BERT. (El cuelgue por TLB —problema 3— sí deja traza en el
journal: el `*ERROR* TLB invalidation fence timeout`.)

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

**Contexto previo (oct-nov 2026)**: los cuelgues por `TLB invalidation
fence timeout` del `xe` (`Wa_22016122933`, sin merge) ya se habían visto y
parchado en kernel propio; ese parche eliminó los stalls de TLB, pero los
cuelgues *en reposo* siguieron, lo que apuntó a la capa de debajo del
kernel (C-states / firmware) — este Problema 1. El bug de TLB en sí es el
Problema 3; al ejecutar el kernel stock `7.3.0-15-generic` (sin ese
parche) reapareció el 19-dic-2026 y ahora se re-aplica vía DKMS (ver sección
"ARL + xe" de la skill `homelab-system-troubleshooting` de Hermes).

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

## Problema 3 — Cuelgues duros por `TLB invalidation fence timeout` (xe, `Wa_22016122933`)

**Evento 19-dic-2026 (el segundo freeze del día, con el force-wake GGTT ya
activo)**: la máquina volvió a congelarse (hard hang). El journal del boot
afectado (`daa891fe…`, 12:34:15 → 13:46:46) registra un único error de
kernel antes del corte abrupto:

```
xe 0000:00:02.0: [drm] *ERROR* TLB invalidation fence timeout, seqno=14068 recv=14067
```

(12:45:51; el journal termina a las 13:46:46 sin marcadores de shutdown,
sin oops y sin panic). Ver `evidence/tlb-freeze-20261219.log`.

**Cómo se distingue del Problema 2**: aquí el boot siguiente **no** deja
registro BERT (la tabla no está activa) — no es el power-cycle silencioso
del firmware por GGTT/RC6, que sí deja huella BERT. Es un cuelgue duro de
la GPU/driver, con traza en el journal.

**Causa raíz (`drm/xe`, `Wa_22016122933`)**: en plataformas con GT de
media autónomo y media version 13.00 (MTL/ARL), la memoria compartida
entre la CPU y el GuC del media GT **no** debe mapearse cacheada en el lado
CPU: si no, la CPU puede leer líneas de caché rancias de datos que el GuC
ya escribió. `i915` lo implementa como `Wa_22016122933`
(`intel_gt_needs_wa_22016122933()`, usado por `intel_guc_allocate_vma()` e
`intel_gt_coherent_map_type()`); `xe` nunca lo heredó. El síntoma visible
en ARL son acks de invalidación de TLB estancados ~2.3 s: el GuC escribe el
ack G2H a tiempo, pero la CPU sigue leyendo una vista (vacía) rancia del CTB
G2H hasta que la línea se expulsa sola de la caché, y el fence de 2.25 s
expira primero. El decode del log del GuC confirmó que el firmware
procesaba todas las invalidaciones puntualmente; sólo el media GT se veía
afectado. Tres máquinas afectadas: `7d51`, `7dd1` y Arc Pro 130T. Mapearlo
de forma coherente (en vez de uncached) es lo que arregla el bug.

**Solución**: parche `Wa_22016122933` (v6) — hace coherente el mapeo
CPU↔GuC mediante el flag `XE_BO_FLAG_NEEDS_UC` y la espera de coherencia de
TLB. Se integró en el paquete DKMS `xe-lnlfix` (junto al force-wake GGTT).
Ficheros tocados: `xe_guc.{c,h}`, `xe_guc_ads.c`, `xe_guc_ct.c`,
`xe_guc_engine_activity.c`, `xe_guc_log.c`, `xe_guc_pc.c` y
`xe_wa_oob.rules` (regla `22016122933 MEDIA_VERSION(1300)`). Parche en
`patches/lnl-tlb-fix-Wa_22016122933-v6.patch`.

**Adaptación al paquete DKMS**: el parche original usa rutas
`drivers/gpu/drm/xe/…` (árbol del kernel), pero la fuente del paquete es
plana; se remapearon las rutas con `sed 's|a/drivers/gpu/drm/xe/|a/|g'` y
se aplicó con `patch -p1 --fuzz=3`. Aplicó limpio sobre los 8 ficheros, sin
conflicto con el parche GGTT (que sólo toca `xe_ggtt.c`). Build de prueba
contra los headers `7.3.0-15`: exit 0. (Ojo: la versión inicial del
parche traía wrapping de correo que corrompía los hunks; se usó la v6, sin
wrapping.)

**Estado**: **activo desde el boot del 19-dic-2026 17:17** —
`/sys/module/xe/version` → `lnlfix-1.0-forcewake-tlb` (módulo en ejecución
con los dos parches). Boot posterior limpio, sin errores de TLB.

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

Los parches de xe se aplican como **módulo DKMS `xe-lnlfix/1.0`** sobre los
headers `7.3.0-15-generic`, sin recompilar el kernel. Contenido:

- `install-ubuntu.sh` — instalador (idempotente; requiere el paquete al
  lado). `sudo bash install-ubuntu.sh`.
- `xe-lnlfix-1.0/` — paquete DKMS: fuente `drm/xe` de `gregkh/linux`
  v7.3.1 con los **dos** parches aplicados — force-wake GGTT (`xe_ggtt.c`)
  y coherencia TLB `Wa_22016122933` (`xe_guc*`) — más `build.sh` +
  `dkms.conf` (`AUTOINSTALL=yes`, sobrevive a updates de kernel).
- `patches/lnl-reboot-fix-v7.3.1-ggtt-only.patch` — hunks de force-wake GGTT.
- `patches/lnl-tlb-fix-Wa_22016122933-v6.patch` — parche TLB `Wa_22016122933`
  (v6, la versión sin el wrapping de correo que corrompía la inicial).

Decisiones de adaptación:

- **GGTT**: sólo el parche 1 (force-wake). El parche 2 (DPT fuera de stolen
  memory) **ya está resuelto upstream en ≥ 7.3** (`XE_BO_FLAG_STOLEN`
  eliminado, DPT con `XE_BO_FLAG_FORCE_WC` por defecto). Aplicar el parche 2
  tal cual corrompe `xe_fb_pin.c` (la firma de `__xe_pin_fb_vma_dpt` cambió).
  El WA `22019338487` tampoco hace falta en esta plataforma.
- **TLB**: el parche `Wa_22016122933` no toca `xe_ggtt.c`, así que no solapa
  con el force-wake; ambos conviven en el mismo módulo. Sus rutas
  (`drivers/gpu/drm/xe/`) se remapearon a la fuente plana con sed.
- Un hunk del parche GGTT aplica con fuzz 1 en v7.3.1 (línea desplazada); el
  resto limpio (`patch -p1 --fuzz=3`).
- El paquete arrastra los headers de `i915/display` que `drm/xe` consume vía
  `compat-i915-headers`; `build.sh` resuelve los placeholders
  `@XEDIR@`/`@I915DISPLAY@` en tiempo de build DKMS.
- Marker de verificación: `modinfo -F version xe` →
  `lnlfix-1.0-forcewake-tlb`; tras el reinicio, `cat /sys/module/xe/version`
  debe imprimir lo mismo.
- `depmod` resuelve `updates` antes que `kernel` y `update-initramfs`
  embebe la copia parcheada (`xe` figura en `/etc/initramfs-tools/modules`).

Estado **verificado tras el reinicio del 19-dic-2026 17:17**: DKMS
`installed`; `/sys/module/xe/version` → `lnlfix-1.0-forcewake-tlb` (módulo
en ejecución = los dos parches); boot limpio, sin errores de TLB; kdump
armado. (El boot anterior, 12:34, ya tenía el force-wake GGTT activo pero
**no** el parche TLB — marker entonces `lnlfix-1.0-forcewake-dpt`—, y por
eso volvió a colgarse por TLB.)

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

1. ~~Reiniciar y verificar el marker en `/sys/module/xe/version`~~ — hecho:
   el 19-dic 12:34 con el force-wake GGTT (`lnlfix-1.0-forcewake-dpt`) y el
   19-dic 17:17 con los dos parches (`lnlfix-1.0-forcewake-tlb`, activo).
2. Comprobar que desaparecen **los tres** fallos: el watchdog
   `hang-watchdog/` captura y decodifica el BERT de cada boot y marca los
   fines abruptos. Un registro BERT nuevo indicaría un power-cycle GGTT/RC6;
   un `TLB invalidation fence timeout` en el journal indicaría que el
   parche TLB no basta.
3. Con la ventana de 96 h completada sin cuelgues (cierre
   22-dic-2026 11:19), decidir si relajar la mitigación de C-states
   (re-habilitar C-states de uno en uno midiendo temperatura/consumo) —
   los parches de xe atacan los reinicios y los cuelgues por TLB; la
   mitigación de C-states ataca los cuelgues en reposo; son independientes.

## Referencias

- Solución upstream (GGTT/RC6): <https://github.com/jcartu/x1-carbon-gen13-lunar-lake-reboot-fix>
- Patchwork drm/xe (GGTT force-wake): <https://patchwork.freedesktop.org/series/169514/>
- Issue drm/xe#7513 (GGTT/RC6): <https://gitlab.freedesktop.org/drm/xe/kernel/-/issues/7513>
- `Wa_22016122933` (TLB invalidation / coherencia CPU↔GuC del media GT):
  parche v6 en `patches/lnl-tlb-fix-Wa_22016122933-v6.patch`; sin merge en
  mainline a 7.3 (pedido en CachyOS issue #1036).
- Kernel: `drivers/acpi/apei/bert.c` (registro BERT, límite 1024 B en log)
- Skill Hermes `homelab-system-troubleshooting`, secciones "ARL + xe" y
  "Intel Arrow Lake iGPU: GPU HANGs con i915 → cambiar a xe".
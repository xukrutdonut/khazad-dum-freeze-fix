#!/usr/bin/env python3
"""Decodificador de registros CPER del BERT (Boot Error Record Table).

Uso: decode_bert.py <archivo_region_BERT>

El kernel (drivers/acpi/apei/bert.c) omite imprimir registros >= 1024 bytes
("Skipped N error records"), pero el volcado completo queda en
/sys/firmware/acpi/tables/data/BERT. Este script reproduce lo que habría
hecho cper_estatus_print(): cabecera del status block, cabecera CPER,
descriptores de sección y campos clave por tipo de sección.

Offsets verificados contra include/linux/cper.h y include/acpi/actbl1.h
de linux-headers-7.3.0-15-generic (structs __attribute__((packed))).
"""
import struct
import sys

SEV = {0: "RECOVERED", 1: "FATAL", 2: "CORRECTED", 3: "NONE"}
SEV_REC = {0: "Recovered", 1: "Fatal", 2: "Corrected", 3: "None"}

NOTIFY = {
    "2dce8bb1-bdd7-450e-b9ad-9cf4ebd4f890": "CMC (Corrected Machine Check)",
    "4e292f96-d843-4a55-a8c2-d481f27ebeee": "CPE (Corrected Platform Error)",
    "e8f56ffe-919c-4cc5-ba88-65abe14913bb": "MCE (Machine Check Exception)",
    "cf93c01f-1a16-4dfc-b8bc-9c4daf67c104": "PCIe Error",
    "cc5263e8-9308-454a-89d0-340bd39bc98e": "INIT (IPF)",
    "5bad89ff-b7e6-42c9-814acf2485d6e98a": "NMI",
    "3d61a466-ab40-409a-a698-f362d464b38f": "BOOT Error Record",
    "667dd791-c6b3-4c27-8a6b-0f8e722deb41": "DMAR Error",
}
SECT = {
    "9876ccad-47b4-4bdb-b65e-16f193c4f3db": "Processor Generic",
    "dc3ea0b0-a144-4797-b95b-53fa242b6e1d": "Processor IA32/X64",
    "e19e3d16-bc11-11e4-9caa-c2051d5d46b0": "Processor ARM",
    "a5bc1114-6f64-4ede-b863-3e83ed7c83b1": "Platform Memory",
    "d995e954-bbc1-430f-ad91-b44dcb3c6f35": "PCI Express",
    "81212a96-09ed-4996-9471-8d729c8e69ed": "Firmware Error Record Reference",
    "c5753963-3b84-4095-bf78-edda3fd9c9dd": "PCI/PCI-X Bus",
    "eb5e4685-ca66-4769-b6a2-26068b001326": "PCI Component/Device",
    "5b51fef7-c79d-4434-8f1b-aa62de3e2c64": "DMAR Generic",
    "71761d37-32b2-45cd-a7d0-b0fedd93e8cf": "DMAR Intel VT-d",
    "036f84e1-7f37-428c-a79e-575fdfaa84ec": "DMAR IOMMU",
}
PROC_ERR_TYPE = {0: "Unknown", 1: "Microcode", 2: "Hardware", 3: "Software"}
MEM_ERR_TYPE = {0: "No error", 1: "Correctable", 2: "Correctable limit reached",
                3: "Uncorrectable recoverable", 4: "Uncorrectable fatal"}
SEC_FLAGS = {0x1: "PRIMARY", 0x2: "CONTAINMENT_WARNING", 0x4: "RESET",
             0x8: "THRESHOLD_EXCEEDED", 0x10: "NOT_ACCESSIBLE", 0x20: "LATENT"}

PROC_GENERIC_SIZE = 193   # 8+6+1+2+8+128+8+8+8+8+8 (packed)
PROC_IA_SIZE = 249        # proc_generic + lapic(8) + cpuid(48)


def guid_str(b):
    d1, d2, d3, tail = struct.unpack("<IHH8s", b)
    return f"{d1:08x}-{d2:04x}-{d3:04x}-{tail[:2].hex()}-{tail[2:].hex()}"


def hexdump(data, base=0, width=16):
    out = []
    for i in range(0, len(data), width):
        chunk = data[i:i + width]
        hx = " ".join(f"{b:02x}" for b in chunk)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        out.append(f"  {base + i:06x}  {hx:<{width * 3}}  |{asc}|")
    return "\n".join(out)


def ts_str(b):
    """Interpreta timestamp como EFI_TIME (year u16 + campos u8) y como u64."""
    if len(b) < 8:
        return "(sin timestamp)"
    year = struct.unpack("<H", b[0:2])[0]
    month, day, hour, minute, second = struct.unpack("BBBBB", b[2:7])
    nsec = struct.unpack("<I", b[8:12])[0] if len(b) >= 12 else 0
    raw = struct.unpack("<Q", b[:8])[0]
    sane = 2000 <= year <= 2030 and 1 <= month <= 12 and 1 <= day <= 31
    efi = f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{second:02d}.{nsec:09d}"
    return f"{efi}{' (EFI_TIME)' if sane else ''} | raw u64 = 0x{raw:016x}"


def decode_proc_generic(body):
    if len(body) < PROC_GENERIC_SIZE:
        return f"  (sección demasiado corta: {len(body)} < {PROC_GENERIC_SIZE})"
    vb = struct.unpack("<Q", body[0:8])[0]
    ptype, isa, errtype, op, flags, level = struct.unpack("<BBBBBB", body[8:14])
    cpu_version = struct.unpack("<Q", body[17:25])[0]
    brand = body[25:153].split(b"\0")[0].decode("ascii", "replace")
    proc_id, target_addr, requestor_id, responder_id, ip = struct.unpack(
        "<QQQQQ", body[153:193])
    return "\n".join([
        f"  validation_bits=0x{vb:016x}",
        f"  proc_type={ptype} isa={isa} error_type={PROC_ERR_TYPE.get(errtype, errtype)} "
        f"operation={op} flags=0x{flags:02x} precision_level={level}",
        f"  cpu_version=0x{cpu_version:016x} brand='{brand}'",
        f"  proc_id=0x{proc_id:016x} target_addr=0x{target_addr:016x}",
        f"  requestor_id=0x{requestor_id:016x} responder_id=0x{responder_id:016x} ip=0x{ip:016x}",
    ])


def decode_proc_ia(body):
    out = [decode_proc_generic(body)]
    if len(body) >= PROC_IA_SIZE:
        lapic = struct.unpack("<Q", body[193:201])[0]
        cpuid = body[201:249]
        out.append(f"  lapic_id={lapic}")
        out.append(f"  cpuid[48]={cpuid.hex()}")
        if len(cpuid) >= 4:
            eax = struct.unpack("<I", cpuid[0:4])[0]
            out.append(f"  CPUID.1 EAX=0x{eax:08x} (stepping={eax & 0xf} model={(eax >> 4) & 0xf} "
                       f"family={(eax >> 8) & 0xf} type={(eax >> 12) & 0x3} "
                       f"ext_model={(eax >> 16) & 0xf} ext_family={(eax >> 20) & 0xff})")
    return "\n".join(out)


def decode_mem_err(body):
    if len(body) < 80:
        return "  (sección demasiado corta)"
    (vb, err_status, pa, pa_mask) = struct.unpack("<QQQQ", body[0:32])
    node, card, module, bank, device, row, column, bit_pos = struct.unpack(
        "<HHHHHHHH", body[32:48])
    requestor_id, responder_id, target_id = struct.unpack("<QQQ", body[48:72])
    error_type = body[72]
    return "\n".join([
        f"  validation_bits=0x{vb:016x}",
        f"  error_status=0x{err_status:016x}",
        f"  physical_addr=0x{pa:016x} mask=0x{pa_mask:016x}",
        f"  node={node} card={card} module={module} bank={bank} device={device} "
        f"row={row} column={column} bit={bit_pos}",
        f"  requestor_id=0x{requestor_id:016x} responder_id=0x{responder_id:016x} "
        f"target_id=0x{target_id:016x}",
        f"  error_type={error_type} ({MEM_ERR_TYPE.get(error_type, 'desconocido')})",
    ])


def decode_section(stype, body):
    if stype == "9876ccad-47b4-4bdb-b65e-16f193c4f3db":
        return decode_proc_generic(body)
    if stype == "dc3ea0b0-a144-4797-b95b-53fa242b6e1d":
        return decode_proc_ia(body)
    if stype == "a5bc1114-6f64-4ede-b863-3e83ed7c83b1":
        return decode_mem_err(body)
    if stype == "81212a96-09ed-4996-9471-8d729c8e69ed" and len(body) >= 32:
        rtype, rev = body[0], body[1]
        rid = struct.unpack("<Q", body[8:16])[0]
        rguid = guid_str(body[16:32])
        return (f"  record_type={rtype} revision={rev} record_identifier=0x{rid:016x} "
                f"guid={{{rguid}}}")
    return None


def decode_record(data, rec_off):
    print(f"\n===== REGISTRO CPER @ 0x{rec_off:04x} =====")
    sig = data[rec_off:rec_off + 4]
    revision = struct.unpack("<H", data[rec_off + 4:rec_off + 6])[0]
    sig_end = struct.unpack("<I", data[rec_off + 6:rec_off + 10])[0]
    section_count = struct.unpack("<H", data[rec_off + 10:rec_off + 12])[0]
    error_severity = struct.unpack("<I", data[rec_off + 12:rec_off + 16])[0]
    validation_bits = struct.unpack("<I", data[rec_off + 16:rec_off + 20])[0]
    record_length = struct.unpack("<I", data[rec_off + 20:rec_off + 24])[0]
    ts = data[rec_off + 24:rec_off + 36]
    platform_id = guid_str(data[rec_off + 32:rec_off + 48])
    partition_id = guid_str(data[rec_off + 48:rec_off + 64])
    creator_id = guid_str(data[rec_off + 64:rec_off + 80])
    notification = guid_str(data[rec_off + 80:rec_off + 96])
    record_id = struct.unpack("<Q", data[rec_off + 96:rec_off + 104])[0]
    flags = struct.unpack("<I", data[rec_off + 104:rec_off + 108])[0]
    persistence = struct.unpack("<Q", data[rec_off + 108:rec_off + 116])[0]

    print(f"  signature={sig.decode('ascii', 'replace')} revision=0x{revision:04x} "
          f"signature_end=0x{sig_end:08x} (esperado 0xffffffff)")
    print(f"  severity={SEV_REC.get(error_severity, error_severity)} "
          f"validation_bits=0x{validation_bits:08x} section_count={section_count}")
    print(f"  record_length={record_length} bytes")
    print(f"  timestamp: {ts_str(ts)}")
    print(f"  platform_id={{{platform_id}}}")
    print(f"  partition_id={{{partition_id}}}")
    print(f"  creator_id={{{creator_id}}}")
    print(f"  notification_type={{{notification}}}"
          f"  -> {NOTIFY.get(notification, 'DESCONOCIDO')}")
    print(f"  record_id=0x{record_id:016x} flags=0x{flags:02x} "
          f"(RECOVERED={bool(flags & 1)} PREVERR={bool(flags & 2)} SIMULATED={bool(flags & 4)})")
    print(f"  persistence_information=0x{persistence:016x}")

    for i in range(section_count):
        soff = rec_off + 128 + i * 72
        if soff + 72 > len(data):
            print(f"  [sección {i}: fuera del volcado]")
            break
        s_off = struct.unpack("<I", data[soff:soff + 4])[0]
        s_len = struct.unpack("<I", data[soff + 4:soff + 8])[0]
        s_rev = struct.unpack("<H", data[soff + 8:soff + 10])[0]
        s_vbits = data[soff + 10]
        s_flags = struct.unpack("<I", data[soff + 12:soff + 16])[0]
        s_type = guid_str(data[soff + 16:soff + 32])
        s_fru_id = guid_str(data[soff + 32:soff + 48])
        s_sev = struct.unpack("<I", data[soff + 48:soff + 52])[0]
        s_fru_text = data[soff + 52:soff + 72].split(b"\0")[0].decode("ascii", "replace")
        fl = "|".join(name for bit, name in SEC_FLAGS.items() if s_flags & bit) or "-"
        print(f"\n  --- Sección {i}: {SECT.get(s_type, 'TIPO DESCONOCIDO')} ---")
        print(f"  offset={s_off} length={s_len} rev=0x{s_rev:04x} vbits=0x{s_vbits:02x} "
              f"flags={fl} severity={SEV_REC.get(s_sev, s_sev)}")
        print(f"  section_type={{{s_type}}}")
        print(f"  fru_id={{{s_fru_id}}} fru_text='{s_fru_text}'")
        body = data[rec_off + s_off: rec_off + s_off + s_len]
        dec = decode_section(s_type, body)
        if dec:
            print(dec)
        if len(body) <= 512:
            print("  body hex:")
            print(hexdump(body, rec_off + s_off))
        else:
            print(f"  body hex (primeros 512 de {len(body)}):")
            print(hexdump(body[:512], rec_off + s_off))
    return record_length


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    data = open(sys.argv[1], "rb").read()
    print(f"Región BERT: {len(data)} bytes ({sys.argv[1]})")

    block_status = struct.unpack("<I", data[0:4])[0]
    raw_off = struct.unpack("<I", data[4:8])[0]
    raw_len = struct.unpack("<I", data[8:12])[0]
    data_len = struct.unpack("<I", data[12:16])[0]
    estatus_sev = struct.unpack("<I", data[16:20])[0]
    cnt = (block_status >> 4) & 0xFF
    print("\nStatus block @0x0000:")
    print(f"  block_status=0x{block_status:08x} "
          f"(UNCorrectable={bool(block_status & 1)} COrrectable={bool(block_status & 2)} "
          f"MULT_UNC={bool(block_status & 4)} MULT_COR={bool(block_status & 8)} "
          f"entry_count={cnt})")
    print(f"  raw_data_offset={raw_off} raw_data_length={raw_len} "
          f"data_length={data_len} error_severity={SEV.get(estatus_sev, estatus_sev)}")

    pos = 0
    n = 0
    while pos + 128 <= len(data):
        idx = data.find(b"CPER", pos)
        if idx < 0:
            break
        if idx + 10 > len(data):
            break
        rev = struct.unpack("<H", data[idx + 4:idx + 6])[0]
        se = struct.unpack("<I", data[idx + 6:idx + 10])[0]
        if rev != 0x0100 or se != 0xFFFFFFFF:
            pos = idx + 1
            continue
        rec_len = decode_record(data, idx)
        n += 1
        if rec_len == 0 or rec_len > len(data) - idx:
            print("\n[record_length inconsistente; se detiene el escaneo]")
            break
        pos = idx + rec_len
        if pos >= len(data) or data[pos:pos + 20] == b"\0" * 20:
            break
    if n == 0:
        # Layout plano de firmware Intel cliente (sin cabecera CPER): tras el
        # status block van secciones con el GUID al principio:
        # GUID(16) + severity(u32)@16 + rev(u16)@20 + length(u32)@24;
        # cabecera de 72 B si rev >= 0x0300, 64 B si no.
        print("\nSin registro CPER estándar; probando layout plano "
              "(secciones GUID-al-frente, firmware Intel cliente):")
        off, end, i = 20, 20 + data_len, 0
        while off + 72 <= min(end, len(data)) and i < 16:
            g = guid_str(data[off:off + 16])
            if g == "00000000-0000-0000-0000-000000000000":
                break
            sev = struct.unpack("<I", data[off + 16:off + 20])[0]
            rev = struct.unpack("<H", data[off + 20:off + 22])[0]
            slen = struct.unpack("<I", data[off + 24:off + 28])[0]
            hdr = 72 if rev >= 0x0300 else 64
            print(f"\n--- Sección {i} @0x{off:04x}: "
                  f"{SECT.get(g, 'TIPO DESCONOCIDO')} ---")
            print(f"  section_type={{{g}}}")
            print(f"  severity={SEV.get(sev, sev)} rev=0x{rev:04x} length={slen}")
            body = data[off + hdr: off + hdr + slen]
            prev = body[:256]
            print(f"  body preview ({min(slen, 256)} de {slen} bytes):")
            print(hexdump(prev, off + hdr))
            off += hdr + slen
            i += 1
        if i:
            print(f"\nTotal secciones planas decodificadas: {i} "
                  f"(consumido 0x{off:x} de 0x{end:x})")
        else:
            print("\nLayout plano tampoco; volcado completo:")
            print(hexdump(data))
    else:
        print(f"\nTotal registros CPER decodificados: {n}")


if __name__ == "__main__":
    main()

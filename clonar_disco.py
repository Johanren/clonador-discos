#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
clonar_disco.py - Clona un disco completo de Windows (GPT/UEFI o MBR/BIOS) a otro
disco de MAYOR capacidad, dejando el disco nuevo listo para arrancar.

Como funciona
-------------
1. Lee la tabla de particiones del disco origen (GPT o MBR).
2. Borra el disco destino (diskpart "clean").
3. Crea instantaneas VSS de los volumenes NTFS del origen, asi se puede clonar el
   disco de Windows mientras esta en uso y la copia queda coherente.
4. Copia sector a sector cada particion al disco destino.
   - La particion de Windows (C:) queda en la misma posicion.
   - Las particiones que van DESPUES de C: (normalmente la de Recuperacion) se
     mueven al final del disco nuevo, para que C: pueda crecer.
5. Escribe la tabla de particiones adaptada al tamano nuevo (en GPT reconstruye
   la cabecera y la copia de respaldo al final del disco).
6. Tras arrancar desde el disco nuevo, el comando "expandir" agranda C: para usar
   todo el espacio libre.

Uso (en una consola de Administrador)
-------------------------------------
    python clonar_disco.py listar
    python clonar_disco.py clonar --origen 0 --destino 1 --simular
    python clonar_disco.py clonar --origen 0 --destino 1 [--verificar]
    python clonar_disco.py expandir --letra C     (ya arrancado desde el disco nuevo)

ATENCION: el disco destino se BORRA por completo.
"""

import argparse
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import uuid
import zlib

MiB = 1024 * 1024
BLOQUE = 8 * MiB

# --------------------------------------------------------------------------- #
#  Acceso a disco en bruto (Win32)
# --------------------------------------------------------------------------- #
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x1
FILE_SHARE_WRITE = 0x2
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

IOCTL_DISK_GET_DRIVE_GEOMETRY_EX = 0x000700A0
IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C
IOCTL_DISK_UPDATE_PROPERTIES = 0x00070140

kernel32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                                 wt.DWORD, wt.DWORD, wt.HANDLE]
kernel32.CreateFileW.restype = wt.HANDLE
kernel32.ReadFile.argtypes = [wt.HANDLE, wt.LPVOID, wt.DWORD,
                              ctypes.POINTER(wt.DWORD), wt.LPVOID]
kernel32.ReadFile.restype = wt.BOOL
kernel32.WriteFile.argtypes = [wt.HANDLE, ctypes.c_char_p, wt.DWORD,
                               ctypes.POINTER(wt.DWORD), wt.LPVOID]
kernel32.WriteFile.restype = wt.BOOL
kernel32.SetFilePointerEx.argtypes = [wt.HANDLE, ctypes.c_longlong,
                                      ctypes.POINTER(ctypes.c_longlong), wt.DWORD]
kernel32.SetFilePointerEx.restype = wt.BOOL
kernel32.DeviceIoControl.argtypes = [wt.HANDLE, wt.DWORD, wt.LPVOID, wt.DWORD,
                                     wt.LPVOID, wt.DWORD,
                                     ctypes.POINTER(wt.DWORD), wt.LPVOID]
kernel32.DeviceIoControl.restype = wt.BOOL
kernel32.FlushFileBuffers.argtypes = [wt.HANDLE]
kernel32.CloseHandle.argtypes = [wt.HANDLE]


class ErrorClonado(Exception):
    pass


def _win_error(msg):
    err = ctypes.get_last_error()
    return ErrorClonado(f"{msg}: {ctypes.FormatError(err).strip()} (codigo {err})")


class Dispositivo:
    """Disco fisico, volumen (instantanea VSS) o archivo de imagen."""

    def __init__(self, ruta, escritura=False):
        self.ruta = ruta
        acceso = GENERIC_READ | (GENERIC_WRITE if escritura else 0)
        self.h = kernel32.CreateFileW(ruta, acceso, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                      None, OPEN_EXISTING, 0, None)
        if self.h in (None, INVALID_HANDLE_VALUE):
            raise _win_error(f"No se pudo abrir {ruta}")
        self.sector = 512
        self.tamano = None
        geo = ctypes.create_string_buffer(256)
        dev = wt.DWORD()
        if kernel32.DeviceIoControl(self.h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, None, 0,
                                    geo, 256, ctypes.byref(dev), None):
            self.sector = struct.unpack_from("<I", geo.raw, 20)[0]
            self.tamano = struct.unpack_from("<q", geo.raw, 24)[0]
        if self.tamano is None:
            buf = ctypes.create_string_buffer(8)
            if kernel32.DeviceIoControl(self.h, IOCTL_DISK_GET_LENGTH_INFO, None, 0,
                                        buf, 8, ctypes.byref(dev), None):
                self.tamano = struct.unpack("<q", buf.raw)[0]
        if self.tamano is None and os.path.isfile(ruta):
            self.tamano = os.path.getsize(ruta)
        if self.tamano is None:
            raise ErrorClonado(f"No se pudo obtener el tamano de {ruta}")

    @property
    def sectores(self):
        return self.tamano // self.sector

    def _seek(self, pos):
        if not kernel32.SetFilePointerEx(self.h, pos, None, 0):
            raise _win_error(f"Error posicionando en {self.ruta} @ {pos}")

    def leer(self, pos, n):
        self._seek(pos)
        buf = ctypes.create_string_buffer(n)
        total = 0
        while total < n:
            leidos = wt.DWORD()
            ptr = ctypes.c_void_p(ctypes.addressof(buf) + total)
            if not kernel32.ReadFile(self.h, ptr, n - total, ctypes.byref(leidos), None):
                raise _win_error(f"Error leyendo {self.ruta} @ {pos + total}")
            if leidos.value == 0:
                raise ErrorClonado(f"Fin inesperado de {self.ruta} @ {pos + total}")
            total += leidos.value
        return buf.raw

    def escribir(self, pos, datos):
        datos = bytes(datos)
        self._seek(pos)
        total = 0
        while total < len(datos):
            esc = wt.DWORD()
            if not kernel32.WriteFile(self.h, datos[total:], len(datos) - total,
                                      ctypes.byref(esc), None):
                raise _win_error(f"Error escribiendo {self.ruta} @ {pos + total}")
            total += esc.value

    def vaciar_cache(self):
        kernel32.FlushFileBuffers(self.h)

    def actualizar_propiedades(self):
        dev = wt.DWORD()
        kernel32.DeviceIoControl(self.h, IOCTL_DISK_UPDATE_PROPERTIES, None, 0,
                                 None, 0, ctypes.byref(dev), None)

    def cerrar(self):
        if self.h:
            kernel32.CloseHandle(self.h)
            self.h = None


# --------------------------------------------------------------------------- #
#  Tablas de particiones
# --------------------------------------------------------------------------- #
GPT_HDR = struct.Struct("<8sIIIIQQQQ16sQIII")  # 92 bytes
MBR_ENT = struct.Struct("<B3sB3sII")
MBR_EXTENDIDAS = (0x05, 0x0F, 0x85)

TIPOS_GPT = {
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b": "EFI (arranque)",
    "e3c9e316-0b5c-4db8-817d-f92df00215ae": "Reservada MS (MSR)",
    "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7": "Datos basicos",
    "de94bba4-06d1-4d40-a16a-bfd50179d6ac": "Recuperacion",
}
TIPOS_MBR = {0x07: "NTFS/exFAT", 0x0B: "FAT32", 0x0C: "FAT32 LBA", 0x27: "Recuperacion",
             0x05: "Extendida", 0x0F: "Extendida", 0x17: "NTFS oculta"}


def crc32(b):
    return zlib.crc32(b) & 0xFFFFFFFF


def techo(a, b):
    return -(-a // b)


class Particion:
    def __init__(self, indice, inicio, fin, tipo, nombre="", extendida=False):
        self.indice = indice          # posicion en la tabla (0-based)
        self.inicio = inicio          # LBA
        self.fin = fin                # LBA inclusive
        self.tipo = tipo
        self.nombre = nombre
        self.extendida = extendida
        self.nuevo_inicio = inicio
        self.letra = ""
        self.fs = ""
        self.volumen = ""

    @property
    def sectores(self):
        return self.fin - self.inicio + 1

    @property
    def nuevo_fin(self):
        return self.nuevo_inicio + self.sectores - 1

    def descripcion(self):
        letra = f"{self.letra}: " if self.letra else ""
        return f"#{self.indice + 1} {letra}{self.tipo}{' ' + self.nombre if self.nombre else ''}"


class Disposicion:
    def __init__(self):
        self.estilo = None        # "GPT" o "MBR"
        self.mbr = b""            # sector 0
        self.gpt = None           # dict con la cabecera GPT
        self.entradas = None      # bytearray con la tabla de entradas GPT
        self.particiones = []


def leer_disposicion(dev):
    s = dev.sector
    d = Disposicion()
    d.mbr = dev.leer(0, s)
    if d.mbr[510:512] != b"\x55\xaa":
        raise ErrorClonado("El disco origen no tiene una tabla de particiones valida.")
    tipos_mbr = [d.mbr[446 + 16 * i + 4] for i in range(4)]

    if 0xEE in tipos_mbr:
        d.estilo = "GPT"
        raw = dev.leer(s, s)
        f = GPT_HDR.unpack_from(raw, 0)
        if f[0] != b"EFI PART":
            raise ErrorClonado("MBR protector encontrado pero la cabecera GPT no es valida.")
        h = dict(revision=f[1], tam=f[2], crc=f[3], mi_lba=f[5], alt_lba=f[6],
                 primer_usable=f[7], ultimo_usable=f[8], guid=f[9], entradas_lba=f[10],
                 n_entradas=f[11], tam_entrada=f[12], crc_entradas=f[13])
        tmp = bytearray(raw[:h["tam"]])
        tmp[16:20] = b"\0\0\0\0"
        if crc32(tmp) != h["crc"]:
            raise ErrorClonado("CRC de la cabecera GPT incorrecto (tabla danada).")
        n_bytes = h["n_entradas"] * h["tam_entrada"]
        ent = bytearray(dev.leer(h["entradas_lba"] * s, techo(n_bytes, s) * s)[:n_bytes])
        if crc32(ent) != h["crc_entradas"]:
            raise ErrorClonado("CRC de las entradas GPT incorrecto (tabla danada).")
        d.gpt, d.entradas = h, ent
        for i in range(h["n_entradas"]):
            e = ent[i * h["tam_entrada"]:(i + 1) * h["tam_entrada"]]
            if e[:16] == b"\0" * 16:
                continue
            tguid = str(uuid.UUID(bytes_le=bytes(e[:16])))
            inicio, fin = struct.unpack_from("<QQ", e, 32)
            nombre = bytes(e[56:128]).decode("utf-16-le", "ignore").split("\0")[0]
            d.particiones.append(Particion(i, inicio, fin, TIPOS_GPT.get(tguid, tguid), nombre))
    else:
        d.estilo = "MBR"
        for i in range(4):
            st, _, tipo, _, lba, n = MBR_ENT.unpack_from(d.mbr, 446 + 16 * i)
            if tipo == 0 or n == 0:
                continue
            d.particiones.append(Particion(i, lba, lba + n - 1,
                                           TIPOS_MBR.get(tipo, f"tipo 0x{tipo:02X}"),
                                           extendida=tipo in MBR_EXTENDIDAS))
    d.particiones.sort(key=lambda p: p.inicio)
    if not d.particiones:
        raise ErrorClonado("El disco origen no tiene particiones.")
    return d


# --------------------------------------------------------------------------- #
#  Planificacion de la copia
# --------------------------------------------------------------------------- #
def alinear_abajo(x, a):
    return x - (x % a)


def planificar(disp, sectores_dst, sector, crecer):
    """Calcula donde va cada particion en el destino.

    Devuelve (segmentos, aviso) donde segmentos = [(origen_bytes, longitud, destino_bytes, texto)].
    Las particiones posteriores a `crecer` se mueven al final del disco nuevo.
    """
    aviso = ""
    alin = max(1, MiB // sector)
    posteriores = [p for p in disp.particiones if p.inicio > crecer.fin]

    if disp.estilo == "GPT":
        g = disp.gpt
        sect_ent = techo(g["n_entradas"] * g["tam_entrada"], sector)
        ultimo_usable = sectores_dst - 1 - sect_ent - 1
        limite = ultimo_usable
    else:
        limite = min(sectores_dst, 2 ** 32) - 1
        if sectores_dst > 2 ** 32:
            aviso = ("El disco es MBR: solo se podran usar 2 TiB del disco nuevo. "
                     "Despues puedes convertirlo a GPT con 'mbr2gpt /convert /allowFullOS' "
                     "y cambiar la BIOS a modo UEFI.")
        if any(p.extendida for p in posteriores):
            posteriores = []
            aviso += (" Hay una particion extendida despues de la principal: no se moveran "
                      "particiones, el espacio extra quedara al final del disco.")

    ultima = max(p.fin for p in disp.particiones)
    if not posteriores and ultima > limite:
        raise ErrorClonado("El disco destino es demasiado pequeno.")

    cursor = limite
    for p in reversed(posteriores):
        inicio = alinear_abajo(cursor - p.sectores + 1, alin)
        p.nuevo_inicio = inicio
        cursor = inicio - 1
    if posteriores and posteriores[0].nuevo_inicio <= crecer.fin:
        raise ErrorClonado("El disco destino es demasiado pequeno para el contenido del origen.")

    segmentos = []
    if disp.estilo == "MBR":
        primera = disp.particiones[0].inicio
        if primera > 1:  # codigo de arranque tras el MBR (sector 0 se escribe al final)
            segmentos.append((sector, (primera - 1) * sector, sector, "Area de arranque MBR"))
    for p in disp.particiones:
        segmentos.append((p.inicio * sector, p.sectores * sector, p.nuevo_inicio * sector,
                          p.descripcion()))
    return segmentos, aviso.strip()


def construir_tablas(disp, sectores_dst, sector):
    """Devuelve [(offset_bytes, datos)] con las tablas de particiones del destino."""
    escrituras = []
    mbr = bytearray(disp.mbr)

    if disp.estilo == "GPT":
        g = disp.gpt
        ent = bytearray(disp.entradas)
        for p in disp.particiones:
            off = p.indice * g["tam_entrada"]
            struct.pack_into("<QQ", ent, off + 32, p.nuevo_inicio, p.nuevo_fin)
        sect_ent = techo(len(ent), sector)
        ent_pad = bytes(ent) + b"\0" * (sect_ent * sector - len(ent))
        ultimo_lba = sectores_dst - 1
        ent_respaldo_lba = ultimo_lba - sect_ent
        ultimo_usable = ent_respaldo_lba - 1
        crc_ent = crc32(ent)

        def cabecera(mi_lba, alt_lba, ent_lba):
            datos = bytearray(GPT_HDR.pack(b"EFI PART", g["revision"], 92, 0, 0, mi_lba, alt_lba,
                                           g["primer_usable"], ultimo_usable, g["guid"],
                                           ent_lba, g["n_entradas"], g["tam_entrada"], crc_ent))
            struct.pack_into("<I", datos, 16, crc32(datos))
            return bytes(datos) + b"\0" * (sector - len(datos))

        # Primero el respaldo (final del disco), luego la tabla primaria y el MBR protector
        escrituras.append((ent_respaldo_lba * sector, ent_pad))
        escrituras.append((ultimo_lba * sector, cabecera(ultimo_lba, 1, ent_respaldo_lba)))
        escrituras.append((g["entradas_lba"] * sector, ent_pad))
        escrituras.append((sector, cabecera(1, ultimo_lba, g["entradas_lba"])))
        for i in range(4):
            if mbr[446 + 16 * i + 4] == 0xEE:
                struct.pack_into("<I", mbr, 446 + 16 * i + 12, min(sectores_dst - 1, 0xFFFFFFFF))
    else:
        for p in disp.particiones:
            if p.nuevo_inicio != p.inicio:
                off = 446 + 16 * p.indice
                mbr[off + 1:off + 4] = b"\xfe\xff\xff"   # CHS -> "usar LBA"
                mbr[off + 5:off + 8] = b"\xfe\xff\xff"
                struct.pack_into("<I", mbr, off + 8, p.nuevo_inicio)

    escrituras.append((0, bytes(mbr)))   # el sector 0 siempre lo ultimo
    return escrituras


# --------------------------------------------------------------------------- #
#  Lectura del origen (disco + instantaneas VSS)
# --------------------------------------------------------------------------- #
class LectorOrigen:
    """Lee del disco origen, pero las zonas de volumenes con instantanea VSS se
    leen desde la instantanea (copia coherente aunque Windows este en marcha)."""

    def __init__(self, disco):
        self.disco = disco
        self.instantaneas = []   # (offset_bytes, longitud, Dispositivo)

    def agregar(self, offset, longitud, dev):
        self.instantaneas.append((offset, longitud, dev))
        self.instantaneas.sort(key=lambda x: x[0])

    def leer(self, pos, n):
        partes = []
        fin = pos + n
        while pos < fin:
            usada = None
            siguiente = fin
            for off, lon, dev in self.instantaneas:
                if off <= pos < off + lon:
                    usada = (off, lon, dev)
                    break
                if pos < off < siguiente:
                    siguiente = off
            if usada:
                off, lon, dev = usada
                m = min(fin, off + lon) - pos
                rel = pos - off
                disponible = max(0, min(m, dev.tamano - rel))
                if disponible:
                    partes.append(dev.leer(rel, disponible))
                if m > disponible:
                    partes.append(b"\0" * (m - disponible))
            else:
                m = siguiente - pos
                partes.append(self.disco.leer(pos, m))
            pos += m
        return b"".join(partes)


# --------------------------------------------------------------------------- #
#  Copia
# --------------------------------------------------------------------------- #
def fmt_bytes(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or u == "TB":
            return f"{n:.1f} {u}" if u != "B" else f"{n} B"
        n /= 1024


def fmt_tiempo(seg):
    seg = int(seg)
    h, r = divmod(seg, 3600)
    return f"{h}h {r // 60:02d}m" if h else f"{r // 60}m {r % 60:02d}s"


def progreso_consola(fase, hechos, total, vel, eta):
    print(f"\r     {fase}: {hechos * 100 / total:6.2f}%  {fmt_bytes(hechos)} / {fmt_bytes(total)}"
          f"  {fmt_bytes(vel)}/s  quedan {fmt_tiempo(eta)}   ", end="", flush=True)


def copiar(lector, destino, segmentos, verificar=False, progreso=progreso_consola,
           log=print, cancelar=None):
    """Copia los segmentos. `progreso(fase, hechos, total, vel, eta)` informa del avance y
    `cancelar` (threading.Event) permite detener la copia."""
    total = sum(s[1] for s in segmentos) or 1
    resumenes = []

    def recorrer(fase, accion):
        hechos = 0
        t0 = time.time()
        for origen, longitud, dst, texto in segmentos:
            log(f"{fase}: {texto} ({fmt_bytes(longitud)})")
            pos = 0
            while pos < longitud:
                if cancelar is not None and cancelar.is_set():
                    raise ErrorClonado("Cancelado por el usuario. El disco destino queda "
                                       "incompleto: vuelve a clonar antes de usarlo.")
                n = min(BLOQUE, longitud - pos)
                accion(origen + pos, dst + pos, n, texto, pos)
                pos += n
                hechos += n
                vel = hechos / max(time.time() - t0, 0.001)
                progreso(fase, hechos, total, vel, (total - hechos) / vel if vel else 0)

    def copiar_bloque(src, dst, n, _texto, _pos):
        datos = lector.leer(src, n)
        destino.escribir(dst, datos)
        if verificar:
            resumenes.append(hashlib.blake2b(datos, digest_size=16).digest())

    recorrer("Copiando", copiar_bloque)
    destino.vaciar_cache()
    if progreso is progreso_consola:
        print()

    if verificar:
        indice = [0]

        def verificar_bloque(_src, dst, n, texto, pos):
            d = hashlib.blake2b(destino.leer(dst, n), digest_size=16).digest()
            if d != resumenes[indice[0]]:
                raise ErrorClonado(f"Verificacion fallida en '{texto}' (offset {pos}).")
            indice[0] += 1

        recorrer("Verificando", verificar_bloque)
        if progreso is progreso_consola:
            print()
        log("Verificacion correcta: la copia es identica.")


def clonar_dispositivos(origen, destino, disp, crecer, lector=None, verificar=False,
                        progreso=progreso_consola, log=print, cancelar=None):
    """Nucleo del clonado (sin diskpart ni VSS). Util tambien para imagenes."""
    segmentos, _ = planificar(disp, destino.sectores, origen.sector, crecer)
    copiar(lector or LectorOrigen(origen), destino, segmentos, verificar, progreso, log, cancelar)
    for off, datos in construir_tablas(disp, destino.sectores, origen.sector):
        destino.escribir(off, datos)
    destino.vaciar_cache()


# --------------------------------------------------------------------------- #
#  Utilidades de Windows (PowerShell, diskpart, VSS)
# --------------------------------------------------------------------------- #
def ps(cmd):
    pre = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ErrorActionPreference='Stop'; "
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                        pre + cmd], capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if r.returncode != 0:
        raise ErrorClonado(f"Error de PowerShell:\n{r.stderr.strip()}")
    return r.stdout


def ps_json(cmd):
    out = ps(f"ConvertTo-Json -Depth 4 -Compress -InputObject @({cmd})").strip()
    return json.loads(out) if out else []


ESTILOS = {0: "RAW", 1: "MBR", 2: "GPT", "0": "RAW", "1": "MBR", "2": "GPT"}


def obtener_discos():
    datos = ps_json("Get-Disk | Select-Object Number, FriendlyName, Size, PartitionStyle, "
                    "IsBoot, IsSystem, IsOffline, BusType, SerialNumber")
    for d in datos:
        d["PartitionStyle"] = ESTILOS.get(d["PartitionStyle"], str(d["PartitionStyle"]))
    return {d["Number"]: d for d in datos}


def _script_particiones(filtro=""):
    # Una sola consulta de volumenes (Get-Volume por particion es muy lento)
    return ("$fs = @{}; Get-Volume | ForEach-Object { if ($_.Path) { $fs[$_.Path] = [string]$_.FileSystem } }; "
            f"Get-Partition {filtro} -ErrorAction SilentlyContinue | ForEach-Object {{ "
            "$rutas = @($_.AccessPaths | Where-Object { $_ }); "
            "$f = ''; foreach ($r in $rutas) { if ($fs.ContainsKey($r)) { $f = $fs[$r] } }; "
            "[pscustomobject]@{ Disco=[int]$_.DiskNumber; Offset=[int64]$_.Offset; Size=[int64]$_.Size; "
            "Letra=([string]$_.DriveLetter).Trim([char]0); Tipo=[string]$_.Type; "
            "Rutas=$rutas; FS=$f } }")


def obtener_particiones(numero):
    return ps_json(_script_particiones(f"-DiskNumber {int(numero)}"))


def obtener_discos_y_particiones():
    """Discos y particiones de todos los discos en una sola llamada a PowerShell."""
    datos = ps_json("[pscustomobject]@{ Discos=@(Get-Disk | Select-Object Number, FriendlyName, "
                    "Size, PartitionStyle, IsBoot, IsSystem, IsOffline, BusType, SerialNumber); "
                    f"Particiones=@({_script_particiones()}) }}")[0]
    discos = {}
    for d in datos["Discos"] or []:
        d["PartitionStyle"] = ESTILOS.get(d["PartitionStyle"], str(d["PartitionStyle"]))
        discos[d["Number"]] = d
    partes = {n: [] for n in discos}
    for p in datos["Particiones"] or []:
        partes.setdefault(p["Disco"], []).append(p)
    return discos, partes


def diskpart(lineas):
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write("\n".join(lineas) + "\n")
        ruta = f.name
    try:
        r = subprocess.run(["diskpart", "/s", ruta], capture_output=True, text=True,
                           errors="replace")
        return r.returncode, r.stdout
    finally:
        os.unlink(ruta)


def crear_instantanea(volumen):
    cmd = (f"$r = (Get-WmiObject -List Win32_ShadowCopy).Create('{volumen}', 'ClientAccessible'); "
           "if ($r.ReturnValue -ne 0) { throw \"VSS devolvio $($r.ReturnValue)\" }; "
           "$s = Get-WmiObject Win32_ShadowCopy | Where-Object { $_.ID -eq $r.ShadowID }; "
           "[pscustomobject]@{ ID=$s.ID; Dispositivo=$s.DeviceObject }")
    return ps_json(cmd)[0]


def borrar_instantanea(ident):
    try:
        ps(f"Get-WmiObject Win32_ShadowCopy | Where-Object {{ $_.ID -eq '{ident}' }} | "
           "ForEach-Object { $_.Delete() }")
    except ErrorClonado as e:
        print(f"  Aviso: no se pudo borrar la instantanea {ident}: {e}")


def es_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def ruta_disco(n):
    return rf"\\.\PhysicalDrive{int(n)}"


# --------------------------------------------------------------------------- #
#  Preparar / ejecutar un clonado (lo usan la consola y la ventana)
# --------------------------------------------------------------------------- #
class PlanClonado:
    """Todo lo necesario para clonar: discos, disposicion y donde ira cada particion."""

    def __init__(self):
        self.origen_n = self.destino_n = None
        self.info_origen = self.info_destino = None
        self.origen = None          # Dispositivo abierto del disco origen
        self.disp = None            # Disposicion leida del origen
        self.crecer = None          # Particion que crecera
        self.segmentos = []
        self.aviso = ""
        self.sector = 512
        self.sectores_dst = 0
        self.tam_dst = 0
        self.vss = []               # particiones que se copian desde instantanea
        self.postclon = False       # programar ampliar C: + reparar WinRE al primer arranque

    @property
    def particiones_movidas(self):
        return [p for p in self.disp.particiones if p.nuevo_inicio != p.inicio]

    @property
    def bytes_a_copiar(self):
        return sum(s[1] for s in self.segmentos)

    def cerrar(self):
        if self.origen:
            self.origen.cerrar()
            self.origen = None


def preparar_clonado(origen_n, destino_n, crecer_n=None, usar_vss=True, discos=None):
    """Lee el origen, valida el destino y calcula el plan. No escribe nada."""
    if origen_n == destino_n:
        raise ErrorClonado("Origen y destino no pueden ser el mismo disco.")
    discos = discos or obtener_discos()
    for n in (origen_n, destino_n):
        if n not in discos:
            raise ErrorClonado(f"No existe el disco {n}.")
    dd = discos[destino_n]
    if dd.get("IsBoot") or dd.get("IsSystem"):
        raise ErrorClonado(f"El disco {destino_n} es el disco de Windows en uso. "
                           "No puede ser el destino.")

    plan = PlanClonado()
    plan.origen_n, plan.destino_n = origen_n, destino_n
    plan.info_origen, plan.info_destino = discos[origen_n], dd

    dst_info = Dispositivo(ruta_disco(destino_n))
    plan.sectores_dst, sector_dst, plan.tam_dst = dst_info.sectores, dst_info.sector, dst_info.tamano
    dst_info.cerrar()

    origen = plan.origen = Dispositivo(ruta_disco(origen_n))
    try:
        if origen.sector != sector_dst:
            raise ErrorClonado(f"Tamano de sector distinto (origen {origen.sector}, destino "
                               f"{sector_dst}). Este clonado sector a sector no es posible.")
        if plan.tam_dst < origen.tamano:
            raise ErrorClonado(f"El destino ({fmt_bytes(plan.tam_dst)}) es mas pequeno que el "
                               f"origen ({fmt_bytes(origen.tamano)}).")

        disp = plan.disp = leer_disposicion(origen)
        s = plan.sector = origen.sector

        # Asociar volumenes de Windows a las particiones
        for v in obtener_particiones(origen_n):
            for p in disp.particiones:
                if p.inicio * s == v["Offset"]:
                    p.letra, p.fs = v["Letra"], v["FS"]
                    p.volumen = next((r for r in v["Rutas"] or []
                                      if r and r.startswith("\\\\?\\Volume")), "")

        # Particion que crecera: la de Windows, o la mas grande
        candidatas = [p for p in disp.particiones if not p.extendida]
        if crecer_n:
            plan.crecer = next((p for p in candidatas if p.indice + 1 == crecer_n), None)
            if not plan.crecer:
                raise ErrorClonado(f"No existe la particion #{crecer_n}.")
        else:
            sysletra = os.environ.get("SystemDrive", "C:")[0].upper()
            plan.crecer = (next((p for p in candidatas if p.letra.upper() == sysletra), None)
                           or max(candidatas, key=lambda p: p.sectores))

        plan.segmentos, plan.aviso = planificar(disp, plan.sectores_dst, s, plan.crecer)

        # Solo los volumenes con letra (C:, D:...) cambian mientras Windows funciona;
        # EFI, MSR y Recuperacion se copian en bruto.
        if usar_vss:
            plan.vss = [p for p in disp.particiones
                        if p.volumen and p.letra and p.fs.upper() in ("NTFS", "REFS")]
            for p in plan.vss:
                cab = origen.leer(p.inicio * s, s)
                if cab[3:11] == b"-FVE-FS-":
                    raise ErrorClonado(
                        f"La particion {p.descripcion()} esta cifrada con BitLocker. "
                        "Desactivalo antes (manage-bde -off C:) o clona arrancando desde "
                        "otro sistema sin VSS.")

        # Ajustes automaticos al primer arranque: solo si clonamos el Windows en marcha
        sysletra = os.environ.get("SystemDrive", "C:")[0].upper()
        plan.postclon = bool(usar_vss and plan.info_origen.get("IsBoot")
                             and plan.crecer.letra.upper() == sysletra
                             and plan.crecer in plan.vss)
    except Exception:
        plan.cerrar()
        raise
    return plan


def ejecutar_clonado(plan, verificar=False, log=print, progreso=progreso_consola, cancelar=None):
    """BORRA el destino y clona. Cierra el plan al terminar."""
    s = plan.sector
    lector = LectorOrigen(plan.origen)
    creadas = []
    destino = None
    try:
        log(f"Limpiando el disco {plan.destino_n} (diskpart clean)...")
        code, out = diskpart([f"select disk {plan.destino_n}",
                              "attributes disk clear readonly noerr",
                              "online disk noerr", "clean"])
        if code != 0:
            raise ErrorClonado(f"diskpart fallo:\n{out}")
        time.sleep(2)

        if plan.postclon:
            # Se instala ANTES de la instantanea para que viaje dentro de la copia,
            # y se quita del origen justo despues.
            log("Programando los ajustes automaticos del primer arranque...")
            instalar_postclon(plan)
        try:
            for p in plan.vss:
                log(f"Creando instantanea VSS de {p.descripcion()}...")
                inst = crear_instantanea(p.volumen)
                creadas.append(inst["ID"])
                lector.agregar(p.inicio * s, p.sectores * s, Dispositivo(inst["Dispositivo"]))
        finally:
            if plan.postclon:
                quitar_postclon()

        destino = Dispositivo(ruta_disco(plan.destino_n), escritura=True)
        t0 = time.time()
        clonar_dispositivos(plan.origen, destino, plan.disp, plan.crecer, lector, verificar,
                            progreso, log, cancelar)
        destino.actualizar_propiedades()
        log(f"Clonado terminado en {fmt_tiempo(time.time() - t0)}.")
    finally:
        for _, _, dev in lector.instantaneas:
            dev.cerrar()
        for ident in creadas:
            log("Borrando instantanea VSS...")
            borrar_instantanea(ident)
        if destino:
            destino.cerrar()
        plan.cerrar()


def siguientes_pasos(plan):
    letra = plan.crecer.letra or "C"
    modo = "UEFI" if plan.disp.estilo == "GPT" else "Legacy/CSM"
    pasos = (
        "1. Apaga el PC.\n"
        "2. Instala el disco nuevo y DESCONECTA el viejo (al menos en el primer arranque):\n"
        "   ambos tienen los mismos identificadores y Windows se puede confundir.\n"
        f"3. Enciende y, si hace falta, elige el disco nuevo en el menu de arranque (modo {modo}).\n")
    if plan.postclon:
        return pasos + (
            f"4. Nada mas: ~1 minuto despues de arrancar, {letra}: se ampliara sola a todo el\n"
            "   disco y se reactivara la Recuperacion de Windows. Registro en:\n"
            f"   {RUTA_POSTCLON}\\postclon.log")
    return pasos + (
        f"4. Ya en Windows, abre este programa y pulsa 'Ajustar tras clonar'\n"
        f"   (o: python clonar_disco.py expandir --letra {letra}).")


# --------------------------------------------------------------------------- #
#  Ajustes tras el clonado (ampliar C: + reparar la Recuperacion de Windows)
# --------------------------------------------------------------------------- #
TAREA_POSTCLON = "ClonadorDiscos-PostClon"
RUTA_POSTCLON = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "ClonadorDiscos")

# Script que se ejecuta UNA vez, como SYSTEM, al arrancar desde el disco clonado.
# Debe ser ASCII (PowerShell 5 lee los .ps1 sin BOM como ANSI).
SCRIPT_POSTCLON = r"""# Generado por clonar_disco.py. Se ejecuta una sola vez al arrancar desde el disco clonado.
$dir = '__DIR__'
$log = Join-Path $dir 'postclon.log'
$letra = '__LETRA__'
$serialOrigen = '__SERIAL__'
$repararWinRE = $__WINRE__
function L($t) { ('{0}  {1}' -f (Get-Date -Format s), $t) | Out-File $log -Append -Encoding utf8 }
try {
    L 'Inicio de los ajustes tras el clonado.'
    $disco = $null
    for ($i = 0; $i -lt 10 -and -not $disco; $i++) {
        try { $disco = Get-Partition -DriveLetter $letra -ErrorAction Stop | Get-Disk -ErrorAction Stop }
        catch { Start-Sleep -Seconds 10 }
    }
    if (-not $disco) { throw "No se encontro la unidad ${letra}:" }
    $serial = "$($disco.SerialNumber)".Trim()
    if ($serialOrigen -and $serial -eq $serialOrigen) {
        L 'Arrancado desde el disco ORIGEN: no se cambia nada.'
        return
    }
    $p = Get-Partition -DriveLetter $letra
    $max = (Get-PartitionSupportedSize -DriveLetter $letra).SizeMax
    if ($max -gt $p.Size + 100MB) {
        Resize-Partition -DriveLetter $letra -Size $max -ErrorAction Stop
        L ('{0}: ampliada de {1:N1} GB a {2:N1} GB' -f $letra, ($p.Size / 1GB), ($max / 1GB))
    } else {
        L ('{0}: ya ocupa todo el espacio disponible ({1:N1} GB)' -f $letra, ($p.Size / 1GB))
    }
    if ($repararWinRE) {
        $null = & reagentc.exe /disable 2>&1
        $r = (& reagentc.exe /enable 2>&1) -join ' '
        L "Recuperacion de Windows (reagentc /enable): $r"
    }
    L 'Ajustes terminados correctamente.'
} catch {
    L "ERROR: $($_.Exception.Message)"
} finally {
    $null = & schtasks.exe /Delete /TN '__TAREA__' /F 2>&1
    Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
    L 'Tarea de un solo uso eliminada.'
}
"""


def generar_script_postclon(letra, serial, reparar_winre):
    return (SCRIPT_POSTCLON
            .replace("__DIR__", RUTA_POSTCLON.replace("'", "''"))
            .replace("__LETRA__", letra.strip(":").upper()[:1])
            .replace("__SERIAL__", (serial or "").strip().replace("'", "''"))
            .replace("__WINRE__", "true" if reparar_winre else "false")
            .replace("__TAREA__", TAREA_POSTCLON))


def instalar_postclon(plan):
    """Deja en el origen un script + tarea programada de un solo uso (viajara en la copia)."""
    os.makedirs(RUTA_POSTCLON, exist_ok=True)
    ruta = os.path.join(RUTA_POSTCLON, "postclon.ps1")
    texto = generar_script_postclon(plan.crecer.letra, plan.info_origen.get("SerialNumber"),
                                    bool(plan.particiones_movidas))
    with open(ruta, "w", encoding="ascii", newline="\r\n") as f:
        f.write(texto)
    accion = f'powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{ruta}"'
    r = subprocess.run(["schtasks", "/Create", "/TN", TAREA_POSTCLON, "/SC", "ONSTART",
                        "/DELAY", "0001:00", "/RU", "SYSTEM", "/RL", "HIGHEST", "/F",
                        "/TR", accion], capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        raise ErrorClonado(f"No se pudo programar la tarea de ajustes:\n{r.stderr or r.stdout}")


def quitar_postclon():
    """Quita la tarea y el script del disco ORIGEN (la copia ya los lleva dentro)."""
    subprocess.run(["schtasks", "/Delete", "/TN", TAREA_POSTCLON, "/F"],
                   capture_output=True, text=True, errors="replace")
    try:
        os.remove(os.path.join(RUTA_POSTCLON, "postclon.ps1"))
    except OSError:
        pass


def espacio_libre_tras(letra="C"):
    """Bytes sin asignar justo despues de la particion `letra` (0 si no hay)."""
    letra = letra.strip(":").upper()[:1]
    try:
        out = ps(f"$p = Get-Partition -DriveLetter {letra}; "
                 f"$s = Get-PartitionSupportedSize -DriveLetter {letra}; "
                 "[int64]($s.SizeMax - $p.Size)").strip()
        return max(0, int(out.splitlines()[-1]))
    except (ErrorClonado, ValueError, IndexError):
        return 0


def ajustar_tras_clonado(letra="C", reparar_winre=True):
    """Amplia `letra` al espacio libre contiguo y reactiva la Recuperacion de Windows."""
    letra = letra.strip(":").upper()[:1]
    out = ps(f"$p = Get-Partition -DriveLetter {letra}; "
             f"$max = (Get-PartitionSupportedSize -DriveLetter {letra}).SizeMax; "
             "if ($max -gt $p.Size + 100MB) { "
             f"Resize-Partition -DriveLetter {letra} -Size $max; "
             f"'{letra}: ampliada de {{0:N1}} GB a {{1:N1}} GB' -f ($p.Size/1GB), ($max/1GB) }} "
             f"else {{ '{letra}: ya ocupa todo el espacio disponible' }}").strip()
    if reparar_winre:
        subprocess.run(["reagentc", "/disable"], capture_output=True, text=True, errors="replace")
        r = subprocess.run(["reagentc", "/enable"], capture_output=True, text=True,
                           errors="replace")
        out += "\nRecuperacion de Windows: " + " ".join((r.stdout or r.stderr).split())
    return out


def expandir_volumen(letra):
    """Compatibilidad: solo amplia el volumen."""
    return ajustar_tras_clonado(letra, reparar_winre=False)


# --------------------------------------------------------------------------- #
#  Comandos de consola
# --------------------------------------------------------------------------- #
def cmd_listar(_args):
    discos = obtener_discos()
    for n, d in sorted(discos.items()):
        marcas = []
        if d.get("IsBoot") or d.get("IsSystem"):
            marcas.append("DISCO DE WINDOWS")
        if d.get("IsOffline"):
            marcas.append("sin conexion")
        print(f"\nDisco {n}: {d['FriendlyName']}  {fmt_bytes(d['Size'])}  "
              f"{d['PartitionStyle']}  {' / '.join(marcas)}")
        for p in obtener_particiones(n):
            letra = f"{p['Letra']}:" if p["Letra"] else "  "
            print(f"    {letra} {fmt_bytes(p['Size']):>10}  {p['FS'] or '-':6} "
                  f"offset {p['Offset']}")


def cmd_clonar(args):
    plan = preparar_clonado(args.origen, args.destino, args.crecer, not args.sin_vss)
    s = plan.sector
    print(f"\nORIGEN : disco {plan.origen_n} - {plan.info_origen['FriendlyName']} "
          f"({fmt_bytes(plan.origen.tamano)}, {plan.disp.estilo})")
    print(f"DESTINO: disco {plan.destino_n} - {plan.info_destino['FriendlyName']} "
          f"({fmt_bytes(plan.tam_dst)})")
    print(f"\nParticiones (crecera: {plan.crecer.descripcion()}):")
    for p in plan.disp.particiones:
        mov = "" if p.nuevo_inicio == p.inicio else "  [se mueve al final]"
        print(f"   {p.descripcion():40} {fmt_bytes(p.sectores * s):>10}  "
              f"LBA {p.inicio} -> {p.nuevo_inicio}{mov}")
    print(f"\nDatos a copiar: {fmt_bytes(plan.bytes_a_copiar)}")
    if plan.aviso:
        print(f"\nAVISO: {plan.aviso}")
    if not args.sin_vss:
        print(f"\nInstantaneas VSS para: "
              f"{', '.join(p.descripcion() for p in plan.vss) or 'ninguna'}")

    if args.simular:
        print("\n[SIMULACION] No se ha escrito nada.")
        plan.cerrar()
        return

    print(f"\n!!! TODO el contenido del disco {plan.destino_n} "
          f"({plan.info_destino['FriendlyName']}) se BORRARA de forma permanente !!!")
    clave = f"BORRAR {plan.destino_n}"
    if input(f"Escribe exactamente '{clave}' para continuar: ").strip() != clave:
        print("Cancelado.")
        plan.cerrar()
        return

    plan.postclon = plan.postclon and not args.sin_ajustes
    ejecutar_clonado(plan, args.verificar)
    print("\n================== SIGUIENTES PASOS ==================")
    print(siguientes_pasos(plan))


def cmd_expandir(args):
    print(f"Ampliando {args.letra}: al espacio libre contiguo"
          f"{'' if args.sin_recuperacion else ' y reactivando la Recuperacion de Windows'}...")
    print(ajustar_tras_clonado(args.letra, not args.sin_recuperacion))
    print("Listo.")


def main():
    if os.name != "nt":
        sys.exit("Este programa solo funciona en Windows.")
    ap = argparse.ArgumentParser(description="Clona un disco de Windows a otro mas grande y arrancable.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("listar", help="Muestra los discos y particiones")

    c = sub.add_parser("clonar", help="Clona un disco a otro")
    c.add_argument("--origen", type=int, required=True, help="Numero del disco origen")
    c.add_argument("--destino", type=int, required=True, help="Numero del disco destino (SE BORRA)")
    c.add_argument("--crecer", type=int, help="Numero de particion que crecera (por defecto, la de Windows)")
    c.add_argument("--sin-vss", action="store_true",
                   help="No usar instantaneas VSS (solo si el origen NO es el Windows en marcha)")
    c.add_argument("--verificar", action="store_true", help="Releer el destino y comprobar la copia")
    c.add_argument("--simular", action="store_true", help="Mostrar el plan sin escribir nada")
    c.add_argument("--sin-ajustes", action="store_true",
                   help="No programar la ampliacion de C: ni la reparacion de WinRE al primer arranque")

    e = sub.add_parser("expandir", help="Amplia C: y repara la Recuperacion (tras arrancar del disco nuevo)")
    e.add_argument("--letra", default="C")
    e.add_argument("--sin-recuperacion", action="store_true", help="No ejecutar reagentc")

    args = ap.parse_args()
    if not es_admin():
        sys.exit("Ejecuta este programa desde una consola de ADMINISTRADOR.")
    try:
        {"listar": cmd_listar, "clonar": cmd_clonar, "expandir": cmd_expandir}[args.cmd](args)
    except ErrorClonado as ex:
        sys.exit(f"\nERROR: {ex}")
    except KeyboardInterrupt:
        sys.exit("\nInterrumpido. El disco destino queda incompleto: vuelve a clonar.")


if __name__ == "__main__":
    main()

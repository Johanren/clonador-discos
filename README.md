# Clonador de discos para Windows

Clona el disco de Windows a otro disco **más grande**, con Windows en marcha, y deja el disco nuevo **listo para arrancar**. Al primer arranque desde el disco nuevo, C: se amplía sola hasta ocupar todo el disco.

Está escrito en Python puro: solo usa la biblioteca estándar y las herramientas que ya trae Windows. Incluye una ventana gráfica y una versión de consola.

> ⚠️ **El disco destino se borra por completo.** Haz una copia de seguridad de lo importante antes de clonar y revisa bien qué disco eliges como destino.

## Qué hace

1. Lee la tabla de particiones del disco origen. Admite **GPT/UEFI** y **MBR/BIOS**.
2. Borra el disco destino con `diskpart clean`.
3. Crea **instantáneas VSS** de los volúmenes NTFS con letra (C:, D:…). Así la copia es coherente aunque Windows esté funcionando.
4. Copia **sector a sector** cada partición (EFI, MSR, C:, Recuperación…).
   - C: se queda en su sitio.
   - Las particiones que van **detrás** de C: (normalmente la de Recuperación) se **mueven al final** del disco nuevo. Así C: puede crecer.
5. Reconstruye la tabla de particiones para el tamaño nuevo. En GPT recalcula las cabeceras, la copia de respaldo y los CRC.
6. Opcionalmente, relee el disco destino y comprueba que la copia es idéntica.
7. **Ajustes automáticos al primer arranque.** Deja una tarea programada de un solo uso **dentro de la copia** (en el disco original se quita en cuanto se toma la instantánea). Aproximadamente 1 minuto después de arrancar desde el disco nuevo, la tarea:
   - amplía C: a todo el espacio libre;
   - reactiva la Recuperación de Windows (`reagentc /disable` + `/enable`), porque su partición se ha movido;
   - se borra a sí misma y deja un registro en `C:\ProgramData\ClonadorDiscos\postclon.log`.

   Si por error se arranca el disco **original**, la tarea lo detecta por el número de serie del disco y no cambia nada.

## Requisitos

- Windows 10 u 11.
- Python 3.8 o superior, con tkinter (viene con el instalador oficial de python.org).
- Permisos de administrador. La ventana los pide sola.
- Un disco destino **igual o más grande** que el origen, con el mismo tamaño de sector (lo normal es 512 bytes).

## Uso con la ventana

Haz doble clic en **`clonador_gui.pyw`**, o ejecútalo desde la consola:

```powershell
pythonw clonador_gui.pyw
```

1. Elige el **disco origen**. El de Windows aparece marcado con ★ y se selecciona solo.
2. Elige el **disco destino**. El disco de Windows no aparece en esta lista, para que no puedas borrarlo por error.
3. Revisa la **vista previa**: verás cómo quedarán las particiones y el espacio extra para C:.
4. Pulsa **Clonar disco** y escribe `BORRAR <n>` para confirmar.
5. Apaga el PC, **desconecta el disco viejo** (al menos en el primer arranque) y arranca desde el nuevo. C: se ampliará sola.

El botón **Ajustar tras clonar** hace a mano la ampliación de C: y la reparación de la Recuperación. Sirve, por ejemplo, si desactivaste los ajustes automáticos o si clonaste arrancando desde otro sistema. Además, al abrir el programa, si detecta espacio sin usar justo detrás de C:, ofrece aprovecharlo.

## Uso desde la consola

Abre una consola **como administrador** y usa estos comandos:

```powershell
# Ver discos y particiones
python clonar_disco.py listar

# Ver el plan sin escribir nada
python clonar_disco.py clonar --origen 0 --destino 1 --simular

# Clonar y verificar la copia
python clonar_disco.py clonar --origen 0 --destino 1 --verificar

# Tras arrancar del disco nuevo, si hace falta: ampliar C: y reparar la Recuperación
python clonar_disco.py expandir --letra C
```

Otras opciones de `clonar`:

| Opción | Para qué sirve |
|---|---|
| `--crecer N` | Elige qué partición crecerá. Por defecto es la de Windows. |
| `--sin-vss` | Copia sin instantáneas. Úsala solo si el origen **no** es el Windows en marcha. |
| `--sin-ajustes` | No programa los ajustes automáticos del primer arranque. |

## Limitaciones y avisos

- **BitLocker o cifrado de dispositivo.** Si C: está cifrada, el programa se detiene. Desactiva el cifrado antes (`manage-bde -off C:`) o clona arrancando desde otro sistema con `--sin-vss`.
- **Discos MBR de más de 2 TiB.** Solo se pueden usar 2 TiB. Después puedes convertir el disco con `mbr2gpt /convert /allowFullOS` y cambiar la BIOS a UEFI.
- **Copia completa.** Se copian las particiones enteras, también el espacio vacío. En un SSD de 240 GB tarda unos minutos; en discos mecánicos, más.
- **Primer arranque.** El disco clonado tiene los mismos identificadores que el original. Desconecta el disco viejo antes del primer arranque para que Windows no se confunda.
- **Arranque por USB.** Windows normalmente no arranca desde una carcasa USB. Instala el disco nuevo dentro del PC (SATA o NVMe).
- **Tamaño mostrado.** Un disco de "500 GB" aparece en Windows como unos 447–465 GB. Es normal: el fabricante cuenta 1 GB = 10⁹ bytes y Windows usa 2³⁰.

## Estructura

| Archivo | Contenido |
|---|---|
| `clonar_disco.py` | Motor de clonado y comandos de consola |
| `clonador_gui.pyw` | Interfaz gráfica (tkinter) |

## Licencia

[MIT](LICENSE). Úsalo bajo tu propia responsabilidad: clonar discos implica borrar el disco destino.

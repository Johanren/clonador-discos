#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Clonador de discos - interfaz grafica.

Doble clic en este archivo (o: pythonw clonador_gui.pyw). Pide permisos de
administrador automaticamente. Usa el motor de clonar_disco.py.
"""

import ctypes
import os
import queue
import sys
import threading
import time
import tkinter as tk
import traceback
from tkinter import messagebox, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clonar_disco as cd  # noqa: E402

# ----------------------------------------------------------------------------- estilo
FONDO = "#f1f5f9"
TARJETA = "#ffffff"
CABECERA = "#0f172a"
TEXTO = "#0f172a"
TEXTO_SUAVE = "#64748b"
ACENTO = "#2563eb"
PELIGRO = "#dc2626"
OK = "#16a34a"
FUENTE = "Segoe UI"

COLORES = {
    "efi": "#f59e0b",
    "msr": "#94a3b8",
    "datos": "#3b82f6",
    "recuperacion": "#10b981",
    "otra": "#8b5cf6",
    "libre": "#e2e8f0",
}


NOMBRES_CORTOS = {"efi": "EFI", "msr": "Reservada", "recuperacion": "Recuperación",
                  "datos": "Datos", "otra": "Partición"}


def clase_particion(texto):
    t = (texto or "").lower()
    if "efi" in t or t == "system":
        return "efi"
    if "reserv" in t or "msr" in t:
        return "msr"
    if "recuper" in t or "recovery" in t or "0x27" in t:
        return "recuperacion"
    if "libre" in t:
        return "libre"
    if "datos" in t or "basic" in t or "ntfs" in t or "fat" in t or "ifs" in t:
        return "datos"
    return "otra"


def elevar_si_hace_falta():
    if cd.es_admin():
        return
    ejecutable = sys.executable
    if ejecutable.lower().endswith("python.exe"):
        w = ejecutable[:-10] + "pythonw.exe"
        if os.path.exists(w):
            ejecutable = w
    r = ctypes.windll.shell32.ShellExecuteW(None, "runas", ejecutable,
                                            f'"{os.path.abspath(__file__)}"', None, 1)
    if r <= 32:
        tk.Tk().withdraw()
        messagebox.showerror("Clonador de discos",
                             "Se necesitan permisos de administrador para acceder a los discos.")
    sys.exit(0)


# ----------------------------------------------------------------------------- barra de disco
class BarraDisco(tk.Canvas):
    """Dibuja un disco como una barra con sus particiones."""

    ALTO = 46

    def __init__(self, padre):
        super().__init__(padre, height=self.ALTO, bg=TARJETA, highlightthickness=0)
        self.bloques = []
        self.mensaje = "Selecciona un disco"
        self.bind("<Configure>", lambda e: self.redibujar())

    def mostrar(self, bloques, mensaje=""):
        """bloques: [(inicio, tamano, etiqueta, detalle, clase)] en unidades cualquiera."""
        self.bloques = bloques
        self.mensaje = mensaje
        self.redibujar()

    def redibujar(self):
        self.delete("all")
        ancho = max(self.winfo_width(), 100)
        if not self.bloques:
            self.create_rectangle(1, 1, ancho - 1, self.ALTO - 1, outline="#cbd5e1", dash=(4, 3))
            self.create_text(ancho / 2, self.ALTO / 2, text=self.mensaje, fill=TEXTO_SUAVE,
                             font=(FUENTE, 9))
            return
        minimo = 88
        total = sum(b[1] for b in self.bloques) or 1
        disponible = max(ancho - minimo * len(self.bloques), 0)
        x = 0
        for i, (_, tam, etiqueta, detalle, clase) in enumerate(self.bloques):
            w = minimo + disponible * tam / total
            if i == len(self.bloques) - 1:
                w = ancho - x
            color = COLORES.get(clase, COLORES["otra"])
            claro = clase == "libre"
            self.create_rectangle(x, 0, x + w, self.ALTO, fill=color, outline="white", width=2,
                                  stipple="gray50" if claro else "")
            fg = TEXTO if claro else "white"
            lim = int(w / 7)
            self.create_text(x + w / 2, self.ALTO / 2 - 9, text=etiqueta[:lim], fill=fg,
                             font=(FUENTE, 9, "bold"))
            self.create_text(x + w / 2, self.ALTO / 2 + 9, text=detalle[:lim], fill=fg,
                             font=(FUENTE, 8))
            x += w


# ----------------------------------------------------------------------------- dialogo de confirmacion
class Confirmacion(tk.Toplevel):
    def __init__(self, padre, plan):
        super().__init__(padre)
        self.resultado = False
        self.title("Confirmar borrado")
        self.configure(bg=TARJETA, padx=24, pady=20)
        self.resizable(False, False)
        self.transient(padre)

        d = plan.info_destino
        self.clave = f"BORRAR {plan.destino_n}"
        tk.Label(self, text="⚠  Se borrará TODO el disco destino", bg=TARJETA, fg=PELIGRO,
                 font=(FUENTE, 13, "bold")).pack(anchor="w")
        tk.Label(self, bg=TARJETA, fg=TEXTO, justify="left", font=(FUENTE, 10),
                 text=(f"\nDisco {plan.destino_n}: {d['FriendlyName']} "
                       f"({cd.fmt_bytes(plan.tam_dst)})\n\n"
                       "Todo su contenido se perderá de forma permanente y será\n"
                       f"reemplazado por una copia del disco {plan.origen_n} "
                       f"({plan.info_origen['FriendlyName']}).\n")).pack(anchor="w")
        tk.Label(self, text=f"Para continuar escribe:  {self.clave}", bg=TARJETA, fg=TEXTO,
                 font=(FUENTE, 10, "bold")).pack(anchor="w")
        self.var = tk.StringVar()
        e = ttk.Entry(self, textvariable=self.var, font=(FUENTE, 11), width=28)
        e.pack(anchor="w", pady=(6, 16), fill="x")
        e.focus_set()

        botones = tk.Frame(self, bg=TARJETA)
        botones.pack(fill="x")
        ttk.Button(botones, text="Cancelar", command=self.destroy).pack(side="right")
        self.btn = tk.Button(botones, text="Borrar y clonar", bg=PELIGRO, fg="white",
                             activebackground="#b91c1c", activeforeground="white", relief="flat",
                             font=(FUENTE, 10, "bold"), padx=14, pady=4, state="disabled",
                             command=self.aceptar)
        self.btn.pack(side="right", padx=8)
        self.var.trace_add("write", self.comprobar)
        self.bind("<Return>", lambda e: self.aceptar())
        self.bind("<Escape>", lambda e: self.destroy())
        self.grab_set()
        self.update_idletasks()
        x = padre.winfo_rootx() + (padre.winfo_width() - self.winfo_width()) // 2
        y = padre.winfo_rooty() + (padre.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{x}+{y}")
        self.wait_window()

    def comprobar(self, *_):
        self.btn.configure(state="normal" if self.var.get().strip() == self.clave else "disabled")

    def aceptar(self):
        if self.var.get().strip() == self.clave:
            self.resultado = True
            self.destroy()


# ----------------------------------------------------------------------------- ventana principal
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Clonador de discos")
        alto = min(800, self.winfo_screenheight() - 70)
        ancho = min(1060, self.winfo_screenwidth() - 40)
        self.geometry(f"{ancho}x{alto}+{(self.winfo_screenwidth() - ancho) // 2}+10")
        self.minsize(860, 600)
        self.configure(bg=FONDO)

        self.cola = queue.Queue()
        self.discos = {}
        self.particiones = {}
        self.plan = None
        self.trabajando = False
        self.cancelar = threading.Event()
        self.ultimo_progreso = 0
        self.peticion_plan = 0
        self.libre_comprobado = False

        self._estilos()
        self._construir()
        self.protocol("WM_DELETE_WINDOW", self.al_cerrar)
        self.after(100, self._procesar_cola)
        self.cargar_discos()

    # ------------------------------------------------------------------ UI
    def _estilos(self):
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure(".", font=(FUENTE, 10), background=FONDO, foreground=TEXTO)
        st.configure("Tarjeta.TFrame", background=TARJETA)
        st.configure("Tarjeta.TLabel", background=TARJETA)
        st.configure("Titulo.TLabel", background=TARJETA, font=(FUENTE, 11, "bold"))
        st.configure("Suave.TLabel", background=TARJETA, foreground=TEXTO_SUAVE, font=(FUENTE, 9))
        st.configure("Tarjeta.TCheckbutton", background=TARJETA)
        st.map("Tarjeta.TCheckbutton", background=[("active", TARJETA)])
        st.configure("Treeview", rowheight=24, font=(FUENTE, 10), fieldbackground=TARJETA,
                     background=TARJETA, bordercolor="#e2e8f0")
        st.configure("Treeview.Heading", font=(FUENTE, 9, "bold"), background="#e2e8f0",
                     foreground=TEXTO_SUAVE, relief="flat")
        st.map("Treeview", background=[("selected", ACENTO)], foreground=[("selected", "white")])
        st.configure("Verde.Horizontal.TProgressbar", troughcolor="#e2e8f0", background=ACENTO,
                     bordercolor="#e2e8f0", lightcolor=ACENTO, darkcolor=ACENTO, thickness=18)

    def _tarjeta(self, padre, titulo, subtitulo=""):
        marco = ttk.Frame(padre, style="Tarjeta.TFrame", padding=(14, 10))
        ttk.Label(marco, text=titulo, style="Titulo.TLabel").pack(anchor="w")
        if subtitulo:
            ttk.Label(marco, text=subtitulo, style="Suave.TLabel").pack(anchor="w", pady=(0, 6))
        return marco

    def _construir(self):
        # Cabecera
        cab = tk.Frame(self, bg=CABECERA, padx=20, pady=10)
        cab.pack(fill="x")
        tk.Label(cab, text="💽  Clonador de discos", bg=CABECERA, fg="white",
                 font=(FUENTE, 16, "bold")).pack(side="left")
        tk.Label(cab, text="Copia tu Windows a un disco más grande y arrancable", bg=CABECERA,
                 fg="#94a3b8", font=(FUENTE, 10)).pack(side="left", padx=14, pady=(4, 0))
        self.btn_expandir = tk.Button(cab, text="Ajustar tras clonar", command=self.expandir,
                                      bg="#334155", fg="white", relief="flat", padx=12, pady=3,
                                      activebackground="#475569", activeforeground="white",
                                      font=(FUENTE, 9))
        self.btn_expandir.pack(side="right")
        self.btn_refrescar = tk.Button(cab, text="⟳  Actualizar discos", command=self.cargar_discos,
                                       bg="#334155", fg="white", relief="flat", padx=12, pady=3,
                                       activebackground="#475569", activeforeground="white",
                                       font=(FUENTE, 9))
        self.btn_refrescar.pack(side="right", padx=8)

        cuerpo = tk.Frame(self, bg=FONDO, padx=14, pady=8)
        cuerpo.pack(fill="both", expand=True)
        cuerpo.columnconfigure(0, weight=1, uniform="c")
        cuerpo.columnconfigure(1, weight=1, uniform="c")
        cuerpo.rowconfigure(3, weight=1, minsize=90)

        # Paso 1 y 2: listas de discos
        self.tabla_origen = self._tabla_discos(cuerpo, 0, "1. Disco ORIGEN",
                                               "El disco que quieres copiar (normalmente el de Windows)")
        self.tabla_destino = self._tabla_discos(cuerpo, 1, "2. Disco DESTINO",
                                                "El disco nuevo, más grande. ¡Se borrará!")
        self.tabla_origen.bind("<<TreeviewSelect>>", lambda e: self.seleccion_cambiada())
        self.tabla_destino.bind("<<TreeviewSelect>>", lambda e: self.seleccion_cambiada())

        # Paso 3: vista previa
        prev = self._tarjeta(cuerpo, "3. Vista previa: así quedará el disco nuevo")
        prev.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(8, 0))
        ttk.Label(prev, text="Origen", style="Suave.TLabel").pack(anchor="w")
        self.barra_origen = BarraDisco(prev)
        self.barra_origen.pack(fill="x", pady=(2, 4))
        ttk.Label(prev, text="Destino (después de clonar)", style="Suave.TLabel").pack(anchor="w")
        self.barra_destino = BarraDisco(prev)
        self.barra_destino.pack(fill="x", pady=(2, 6))
        leyenda = ttk.Frame(prev, style="Tarjeta.TFrame")
        leyenda.pack(anchor="w", pady=(2, 4))
        for clase, txt in (("efi", "Arranque EFI"), ("msr", "Reservada"), ("datos", "Windows / datos"),
                           ("recuperacion", "Recuperación"), ("libre", "Espacio extra para C:")):
            tk.Label(leyenda, bg=COLORES[clase], width=2).pack(side="left", padx=(0, 4))
            ttk.Label(leyenda, text=txt, style="Suave.TLabel").pack(side="left", padx=(0, 14))
        self.lbl_plan = ttk.Label(prev, text="", style="Tarjeta.TLabel", wraplength=960,
                                  justify="left")
        self.lbl_plan.pack(anchor="w", pady=(2, 0))

        # Paso 4: opciones y accion
        acc = self._tarjeta(cuerpo, "4. Clonar")
        acc.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=(8, 0))
        fila = ttk.Frame(acc, style="Tarjeta.TFrame")
        fila.pack(fill="x")
        self.var_verificar = tk.BooleanVar(value=True)
        self.var_vss = tk.BooleanVar(value=True)
        self.var_auto = tk.BooleanVar(value=True)
        opciones = ttk.Frame(fila, style="Tarjeta.TFrame")
        opciones.pack(side="left", fill="x")
        ttk.Checkbutton(opciones, text="Verificar la copia al terminar (más lento, más seguro)",
                        variable=self.var_verificar, style="Tarjeta.TCheckbutton"
                        ).grid(row=0, column=0, sticky="w")
        ttk.Checkbutton(opciones, text="Usar instantánea VSS (Windows en marcha)",
                        variable=self.var_vss, style="Tarjeta.TCheckbutton",
                        command=self.seleccion_cambiada).grid(row=0, column=1, sticky="w", padx=18)
        ttk.Checkbutton(opciones, text="Al primer arranque: ampliar C: a todo el disco y reparar "
                                       "la Recuperación de Windows (automático)",
                        variable=self.var_auto, style="Tarjeta.TCheckbutton",
                        command=self.actualizar_texto_plan
                        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 0))
        self.btn_cancelar = tk.Button(fila, text="Cancelar", command=self.pedir_cancelar,
                                      state="disabled", relief="flat", bg="#e2e8f0", fg=TEXTO,
                                      padx=14, pady=6, font=(FUENTE, 10))
        self.btn_cancelar.pack(side="right")
        self.btn_clonar = tk.Button(fila, text="▶  Clonar disco", command=self.clonar,
                                    state="disabled", relief="flat", bg=ACENTO, fg="white",
                                    activebackground="#1d4ed8", activeforeground="white",
                                    disabledforeground="#cbd5e1", padx=18, pady=6,
                                    font=(FUENTE, 10, "bold"))
        self.btn_clonar.pack(side="right", padx=8)

        self.progreso = ttk.Progressbar(acc, style="Verde.Horizontal.TProgressbar",
                                        maximum=1000)
        self.progreso.pack(fill="x", pady=(8, 2))
        self.lbl_estado = ttk.Label(acc, text="Selecciona el disco origen y el destino.",
                                    style="Tarjeta.TLabel")
        self.lbl_estado.pack(anchor="w")

        # Registro
        reg = self._tarjeta(cuerpo, "Registro")
        reg.grid(row=3, column=0, columnspan=2, sticky="nsew", pady=(8, 0))
        marco_txt = ttk.Frame(reg, style="Tarjeta.TFrame")
        marco_txt.pack(fill="both", expand=True)
        self.txt = tk.Text(marco_txt, height=4, bg="#0f172a", fg="#e2e8f0", relief="flat",
                           font=("Consolas", 9), padx=8, pady=6, state="disabled", wrap="word")
        sb = ttk.Scrollbar(marco_txt, command=self.txt.yview)
        self.txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.txt.pack(side="left", fill="both", expand=True)
        self.txt.tag_configure("error", foreground="#f87171")
        self.txt.tag_configure("ok", foreground="#4ade80")

    def _tabla_discos(self, padre, col, titulo, sub):
        t = self._tarjeta(padre, titulo, sub)
        t.grid(row=0, column=col, sticky="nsew", padx=(0, 6) if col == 0 else (6, 0))
        tabla = ttk.Treeview(t, columns=("n", "modelo", "tam", "tipo", "nota"), show="headings",
                             height=3, selectmode="browse")
        for c, txt, w, anchor in (("n", "#", 34, "center"), ("modelo", "Modelo", 170, "w"),
                                  ("tam", "Tamaño", 80, "e"), ("tipo", "Tabla", 50, "center"),
                                  ("nota", "", 110, "w")):
            tabla.heading(c, text=txt)
            tabla.column(c, width=w, anchor=anchor, stretch=(c == "modelo"))
        tabla.pack(fill="both", expand=True)
        return tabla

    # ------------------------------------------------------------------ utilidades
    def log(self, texto, tag=None):
        self.txt.configure(state="normal")
        self.txt.insert("end", time.strftime("%H:%M:%S  ") + texto + "\n", tag)
        self.txt.see("end")
        self.txt.configure(state="disabled")

    def en_hilo(self, funcion, *args):
        def envoltorio():
            try:
                funcion(*args)
            except cd.ErrorClonado as e:
                self.cola.put(("error", str(e)))
            except Exception as e:  # noqa: BLE001
                self.cola.put(("error", f"{e}\n{traceback.format_exc()}"))
        threading.Thread(target=envoltorio, daemon=True).start()

    def seleccionado(self, tabla):
        sel = tabla.selection()
        return int(sel[0]) if sel else None

    def bloquear(self, si):
        self.trabajando = si
        estado = "disabled" if si else "normal"
        for w in (self.btn_refrescar, self.btn_expandir):
            w.configure(state=estado)
        self.btn_cancelar.configure(state="normal" if si else "disabled")
        self.btn_clonar.configure(state="disabled" if si or not self.plan else "normal")

    # ------------------------------------------------------------------ discos
    def cargar_discos(self):
        if self.trabajando:
            return
        self.log("Buscando discos...")
        self.lbl_estado.configure(text="Buscando discos...")

        def tarea():
            self.cola.put(("discos", *cd.obtener_discos_y_particiones()))
        self.en_hilo(tarea)

    def mostrar_discos(self, discos, partes):
        self.discos, self.particiones = discos, partes
        for tabla in (self.tabla_origen, self.tabla_destino):
            tabla.delete(*tabla.get_children())
        for n, d in sorted(discos.items()):
            sistema = d.get("IsBoot") or d.get("IsSystem")
            nota = "★ Windows" if sistema else ("sin conexión" if d.get("IsOffline") else "")
            fila = (n, d["FriendlyName"], cd.fmt_bytes(d["Size"]), d["PartitionStyle"], nota)
            self.tabla_origen.insert("", "end", iid=str(n), values=fila)
            if not sistema:
                self.tabla_destino.insert("", "end", iid=str(n), values=fila)
        sistema = next((n for n, d in discos.items() if d.get("IsBoot")), None)
        if sistema is not None:
            self.tabla_origen.selection_set(str(sistema))
        otros = self.tabla_destino.get_children()
        if len(otros) == 1:
            self.tabla_destino.selection_set(otros[0])
        self.log(f"{len(discos)} disco(s) encontrado(s).", "ok")
        if not self.libre_comprobado:
            self.libre_comprobado = True
            self.en_hilo(lambda: self.cola.put(("libre_c", cd.espacio_libre_tras("C"))))
        if len(discos) < 2:
            self.lbl_estado.configure(
                text="Solo hay un disco conectado. Conecta el disco nuevo y pulsa 'Actualizar discos'.")
        self.seleccion_cambiada()

    # ------------------------------------------------------------------ plan
    def seleccion_cambiada(self):
        if self.trabajando:
            return
        o = self.seleccionado(self.tabla_origen)
        d = self.seleccionado(self.tabla_destino)
        if self.plan:
            self.plan.cerrar()
            self.plan = None
        self.btn_clonar.configure(state="disabled")
        self.barra_destino.mostrar([], "Selecciona el disco destino")
        self.lbl_plan.configure(text="")

        if o is None:
            self.barra_origen.mostrar([], "Selecciona el disco origen")
            return
        bloques = []
        for p in sorted(self.particiones.get(o, []), key=lambda x: x["Offset"]):
            clase = clase_particion(p.get("Tipo") or p["FS"])
            etiqueta = f"{p['Letra']}:" if p["Letra"] else NOMBRES_CORTOS.get(clase, "Partición")
            bloques.append((p["Offset"], p["Size"], etiqueta, cd.fmt_bytes(p["Size"]), clase))
        self.barra_origen.mostrar(bloques, "Disco sin particiones")

        if d is None:
            return
        if o == d:
            self.barra_destino.mostrar([], "El destino debe ser un disco distinto del origen")
            return
        self.lbl_estado.configure(text="Calculando el plan...")
        self.peticion_plan += 1
        peticion = self.peticion_plan
        vss = self.var_vss.get()
        discos = self.discos

        def tarea():
            try:
                plan = cd.preparar_clonado(o, d, usar_vss=vss, discos=discos)
            except cd.ErrorClonado as e:
                self.cola.put(("plan_error", peticion, str(e)))
                return
            self.cola.put(("plan", peticion, plan))
        self.en_hilo(tarea)

    def mostrar_plan(self, plan):
        self.plan = plan
        s = plan.sector
        bloques = []
        cursor = 0
        for p in plan.disp.particiones:
            if p.nuevo_inicio - cursor > 2048 * 64:
                hueco = p.nuevo_inicio - cursor
                bloques.append((cursor, hueco, "Espacio libre", f"+{cd.fmt_bytes(hueco * s)}",
                                "libre"))
            clase = clase_particion(p.tipo)
            etiqueta = f"{p.letra}:" if p.letra else NOMBRES_CORTOS.get(clase, "Partición")
            bloques.append((p.nuevo_inicio, p.sectores, etiqueta, cd.fmt_bytes(p.sectores * s),
                            clase))
            cursor = p.nuevo_fin + 1
        if plan.sectores_dst - cursor > 2048 * 64:
            hueco = plan.sectores_dst - cursor
            bloques.append((cursor, hueco, "Espacio libre", f"+{cd.fmt_bytes(hueco * s)}", "libre"))
        self.barra_destino.mostrar(bloques)

        self.actualizar_texto_plan()
        self.btn_clonar.configure(state="normal")
        self.lbl_estado.configure(text="Listo para clonar.")
        self.log(f"Plan: disco {plan.origen_n} → disco {plan.destino_n}. "
                 f"{self.lbl_plan.cget('text')}")

    def actualizar_texto_plan(self):
        plan = self.plan
        if not plan:
            return
        movidas = [p.descripcion() for p in plan.particiones_movidas]
        extra = plan.tam_dst - plan.origen.tamano
        letra = f"{plan.crecer.letra}:" if plan.crecer.letra else "la partición principal"
        texto = (f"Se copiarán {cd.fmt_bytes(plan.bytes_a_copiar)}  ·  "
                 f"espacio extra para {letra} {cd.fmt_bytes(extra)}")
        if movidas:
            texto += f"  ·  se mueve al final: {', '.join(movidas)}"
        if plan.vss:
            texto += f"  ·  instantánea VSS de {', '.join(p.letra + ':' for p in plan.vss)}"
        if plan.postclon and self.var_auto.get():
            texto += (f"\n✔ Al arrancar desde el disco nuevo, {letra} se ampliará sola y se "
                      "reparará la Recuperación de Windows.")
        elif not plan.postclon:
            texto += (f"\nℹ Tras arrancar desde el disco nuevo, pulsa 'Ajustar tras clonar' "
                      f"para ampliar {letra}.")
        if plan.aviso:
            texto += f"\n⚠ {plan.aviso}"
        self.lbl_plan.configure(text=texto)

    # ------------------------------------------------------------------ clonar
    def clonar(self):
        if not self.plan or self.trabajando:
            return
        if not Confirmacion(self, self.plan).resultado:
            self.log("Clonado cancelado antes de empezar.")
            return
        plan = self.plan
        plan.postclon = plan.postclon and self.var_auto.get()
        self.cancelar.clear()
        self.bloquear(True)
        self.progreso.configure(value=0)
        self.log(f"=== Clonando disco {plan.origen_n} → disco {plan.destino_n} ===")
        verificar = self.var_verificar.get()

        def progreso(fase, hechos, total, vel, eta):
            ahora = time.time()
            if ahora - self.ultimo_progreso > 0.25 or hechos >= total:
                self.ultimo_progreso = ahora
                self.cola.put(("progreso", fase, hechos, total, vel, eta))

        def tarea():
            try:
                cd.ejecutar_clonado(plan, verificar, log=lambda t: self.cola.put(("log", t)),
                                    progreso=progreso, cancelar=self.cancelar)
                self.cola.put(("fin", True, cd.siguientes_pasos(plan)))
            except Exception as e:  # noqa: BLE001
                detalle = str(e) if isinstance(e, cd.ErrorClonado) else traceback.format_exc()
                self.cola.put(("fin", False, detalle))
        self.plan = None
        threading.Thread(target=tarea, daemon=True).start()

    def pedir_cancelar(self):
        if self.trabajando and messagebox.askyesno(
                "Cancelar", "¿Seguro que quieres detener el clonado?\n"
                            "El disco destino quedará incompleto y no arrancará."):
            self.cancelar.set()
            self.log("Cancelando...", "error")

    def expandir(self, preguntar=True):
        letra = "C"
        if preguntar and not messagebox.askyesno(
                "Ajustar tras clonar",
                "Usa esto DESPUÉS de arrancar desde el disco nuevo.\n\n"
                "• Se ampliará C: para ocupar el espacio libre que hay justo detrás.\n"
                "• Se reactivará la Recuperación de Windows (reagentc).\n\n"
                "No se borra ningún archivo. ¿Continuar?"):
            return
        self.bloquear(True)
        self.log("Ajustando C: y la Recuperación de Windows...")

        def tarea():
            try:
                salida = cd.ajustar_tras_clonado(letra)
                self.cola.put(("expandido", True, salida))
            except Exception as e:  # noqa: BLE001
                self.cola.put(("expandido", False, str(e)))
        threading.Thread(target=tarea, daemon=True).start()

    # ------------------------------------------------------------------ cola de eventos
    def _procesar_cola(self):
        try:
            while True:
                msg = self.cola.get_nowait()
                tipo = msg[0]
                if tipo == "log":
                    self.log(msg[1])
                elif tipo == "error":
                    self.log(msg[1], "error")
                    self.lbl_estado.configure(text="Error: " + msg[1].splitlines()[0])
                elif tipo == "discos":
                    self.mostrar_discos(msg[1], msg[2])
                elif tipo == "plan":
                    if msg[1] == self.peticion_plan and not self.trabajando:
                        self.mostrar_plan(msg[2])
                    else:
                        msg[2].cerrar()
                elif tipo == "plan_error":
                    if msg[1] == self.peticion_plan:
                        self.barra_destino.mostrar([], "No se puede clonar a este disco")
                        self.lbl_plan.configure(text="⚠ " + msg[2])
                        self.lbl_estado.configure(text="Revisa la selección.")
                        self.log(msg[2], "error")
                elif tipo == "progreso":
                    _, fase, hechos, total, vel, eta = msg
                    self.progreso.configure(value=hechos * 1000 / total)
                    self.lbl_estado.configure(
                        text=f"{fase}…  {hechos * 100 / total:5.1f}%   "
                             f"{cd.fmt_bytes(hechos)} de {cd.fmt_bytes(total)}   ·   "
                             f"{cd.fmt_bytes(vel)}/s   ·   quedan {cd.fmt_tiempo(eta)}")
                elif tipo == "fin":
                    self.bloquear(False)
                    if msg[1]:
                        self.progreso.configure(value=1000)
                        self.lbl_estado.configure(text="✔ Clonado terminado correctamente.")
                        self.log("Clonado terminado correctamente.", "ok")
                        self.log("Siguientes pasos:\n" + msg[2], "ok")
                        messagebox.showinfo("Clonado terminado",
                                            "¡El disco se ha clonado correctamente!\n\n"
                                            "Siguientes pasos:\n\n" + msg[2])
                    else:
                        self.lbl_estado.configure(text="✖ El clonado no se completó.")
                        self.log(msg[2], "error")
                        messagebox.showerror("Error al clonar", msg[2])
                    self.cargar_discos()
                elif tipo == "libre_c":
                    if msg[1] > 1024 ** 3 and not self.trabajando:
                        self.log(f"Hay {cd.fmt_bytes(msg[1])} sin usar justo después de C:.", "ok")
                        if messagebox.askyesno(
                                "Espacio sin usar",
                                f"Hay {cd.fmt_bytes(msg[1])} sin usar justo después de C: "
                                "(por ejemplo, tras clonar a un disco más grande).\n\n"
                                "¿Ampliar C: ahora y reparar la Recuperación de Windows?"):
                            self.expandir(preguntar=False)
                elif tipo == "expandido":
                    self.bloquear(False)
                    if msg[1]:
                        self.log(msg[2], "ok")
                        messagebox.showinfo("Listo", msg[2])
                        self.cargar_discos()
                    else:
                        self.log(msg[2], "error")
                        messagebox.showerror("No se pudo expandir", msg[2])
        except queue.Empty:
            pass
        self.after(100, self._procesar_cola)

    def al_cerrar(self):
        if self.trabajando:
            if not messagebox.askyesno("Salir", "Hay un clonado en marcha. Si sales, el disco "
                                                "destino quedará incompleto.\n¿Salir igualmente?"):
                return
            self.cancelar.set()
        if self.plan:
            self.plan.cerrar()
        self.destroy()


if __name__ == "__main__":
    if "--sin-elevar" not in sys.argv:
        elevar_si_hace_falta()
    App().mainloop()

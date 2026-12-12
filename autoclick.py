"""
AutoClick v2: hace click cuando la aguja naranja cruza el CENTRO de la franja verde.

Dependencias:  pip install mss numpy pyinstaller
Compilar:      pyinstaller --onefile --noconsole autoclick.py
"""
import ctypes
import threading
import time
import tkinter as tk

import numpy as np

# ---------------- Ajustes ----------------
def es_verde(r, g, b):      # franja verde brillante (el botón "Iniciar" es más claro y no coincide)
    return (g > 200) & (r < 90) & (b < 90)

def es_naranja(r, g, b):    # aguja naranja
    return (r > 200) & (g > 80) & (g < 180) & (b < 70)

MARGEN_PX = 45              # zona vigilada alrededor de la franja verde
MIN_PIXELES_VERDE = 15      # mínimo de píxeles verdes para detectar la franja
TOLERANCIA_PX = 1.5         # distancia al centro (px) que ya cuenta como "justo en medio"
DISTANCIA_MAX_PX = 45       # la aguja debe estar cerca de la franja (evita falsos positivos)
ADELANTO_S = 0.0            # sube (ej. 0.02) si el click llega tarde por la latencia del juego
ENFRIAMIENTO_S = 0.8        # pausa tras cada click
# -----------------------------------------


class Detector:
    """Lógica pura: recibe máscaras y decide si hay que hacer click."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.verde_pts = None   # puntos (x, y) absolutos de la franja verde
        self.t_prev = None
        self.off_prev = None
        self.time_prev = None

    def fijar_franja(self, verde, left, top):
        ys, xs = np.nonzero(verde)
        pts = np.column_stack((xs + left, ys + top)).astype(float)
        med = np.median(pts, axis=0)                       # quedarse con el grupo principal
        pts = pts[np.hypot(*(pts - med).T) < 45]
        self.verde_pts = pts
        self.t_prev = self.off_prev = self.time_prev = None

    def actualizar(self, naranja, left, top, ahora):
        """Devuelve True si la aguja está justo en el centro de la franja."""
        ys, xs = np.nonzero(naranja)
        if len(xs) < 6:
            self.t_prev = self.off_prev = None
            return False
        n_pts = np.column_stack((xs + left, ys + top)).astype(float)
        n_c = n_pts.mean(axis=0)

        # dirección de la aguja (eje radial) por PCA
        cov = np.cov((n_pts - n_c).T)
        vals, vecs = np.linalg.eigh(cov)
        if vals[1] < 3 * max(vals[0], 1e-6):               # no parece una línea
            self.t_prev = self.off_prev = None
            return False
        u = vecs[:, 1]
        t = np.array([-u[1], u[0]])                        # dirección tangencial
        if self.t_prev is not None and t @ self.t_prev < 0:
            t = -t                                         # mantener orientación coherente
        self.t_prev = t

        g_c = self.verde_pts.mean(axis=0)
        if abs((g_c - n_c) @ u) > DISTANCIA_MAX_PX:        # aguja lejos (o al otro lado del círculo)
            self.off_prev = None
            return False

        proy = self.verde_pts @ t
        centro_verde = (proy.min() + proy.max()) / 2       # medio de la franja en sentido tangencial
        off = float(n_c @ t - centro_verde)                # >0 / <0 según el lado

        off_pred = off
        if self.off_prev is not None and self.time_prev is not None and ADELANTO_S > 0:
            dt = max(ahora - self.time_prev, 1e-4)
            off_pred = off + (off - self.off_prev) / dt * ADELANTO_S

        cruce = self.off_prev is not None and (off_pred * self.off_prev <= 0)
        click = cruce or abs(off_pred) <= TOLERANCIA_PX
        self.off_prev, self.time_prev = off, ahora
        return click


# ------------- Windows: ratón y GUI -------------
user32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None
if user32:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def posicion_cursor():
    p = POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def click():
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    user32.mouse_event(0x0004, 0, 0, 0, 0)


def mascaras(img):
    b, g, r = img[..., 0], img[..., 1], img[..., 2]
    return es_verde(r, g, b), es_naranja(r, g, b)


class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("AutoClick")
        self.root.geometry("220x110+20+20")
        self.root.resizable(False, False)
        self.root.attributes("-topmost", True)
        self.root.protocol("WM_DELETE_WINDOW", self.salir)

        self.btn = tk.Button(self.root, text="Iniciar", font=("Segoe UI", 12, "bold"),
                             bg="#7ed36f", command=self.alternar)
        self.btn.pack(fill="x", padx=15, pady=(15, 6))
        tk.Button(self.root, text="Salir", font=("Segoe UI", 12), command=self.salir)\
            .pack(fill="x", padx=15, pady=(0, 10))

        self.stop = threading.Event()
        self.hilo = None

    def alternar(self):
        if self.hilo and self.hilo.is_alive():
            self.stop.set()
            self.btn.config(text="Iniciar", bg="#7ed36f")
        else:
            self.stop.clear()
            self.hilo = threading.Thread(target=self.vigilar, daemon=True)
            self.hilo.start()
            self.btn.config(text="Detener", bg="#e08a6f")

    def cursor_sobre_ventana(self):
        x, y = posicion_cursor()
        r = self.root
        return (r.winfo_rootx() <= x <= r.winfo_rootx() + r.winfo_width() and
                r.winfo_rooty() <= y <= r.winfo_rooty() + r.winfo_height())

    def vigilar(self):
        import mss
        det = Detector()
        with mss.mss() as sct:
            mon = sct.monitors[1]
            region, sin_verde, ultimo = None, 0, 0.0
            while not self.stop.is_set():
                img = np.asarray(sct.grab(region or mon))
                verde, naranja = mascaras(img)

                if region is None:                          # buscar la franja en toda la pantalla
                    if verde.sum() < MIN_PIXELES_VERDE:
                        time.sleep(0.03)
                        continue
                    det.fijar_franja(verde, mon["left"], mon["top"])
                    xs, ys = det.verde_pts[:, 0], det.verde_pts[:, 1]
                    l = max(mon["left"], int(xs.min()) - MARGEN_PX)
                    t = max(mon["top"], int(ys.min()) - MARGEN_PX)
                    r = min(mon["left"] + mon["width"], int(xs.max()) + MARGEN_PX)
                    b = min(mon["top"] + mon["height"], int(ys.max()) + MARGEN_PX)
                    region = {"left": l, "top": t, "width": r - l, "height": b - t}
                    sin_verde = 0
                    continue

                if verde.sum() < 3:                         # la franja desapareció
                    sin_verde += 1
                    if sin_verde > 30:
                        region = None
                    continue
                sin_verde = 0

                if det.actualizar(naranja, region["left"], region["top"], time.perf_counter()):
                    if time.time() - ultimo > ENFRIAMIENTO_S and not self.cursor_sobre_ventana():
                        click()
                        ultimo = time.time()
                        region = None

    def salir(self):
        self.stop.set()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()

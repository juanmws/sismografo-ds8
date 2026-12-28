"""
procesamiento.py
Filtrado de la senal, indicadores por ventana y deteccion de eventos sismicos.
No usa el modulo machine: la misma logica corre en el ESP32 y en una PC.
"""
import math

NIVELES = ("REPOSO", "LEVE", "MODERADO", "FUERTE")


class Filtro:
    """Pasa-altos de primer orden por eje (quita la gravedad y la deriva que
    queden despues de la calibracion) seguido de una media movil (quita ruido).
    Devuelve la magnitud de la aceleracion dinamica en g."""

    def __init__(self, fs, fc, n_media):
        rc = 1.0 / (2 * math.pi * fc)
        self.alfa = rc / (rc + 1.0 / fs)
        self.n = n_media
        self.reiniciar()

    def reiniciar(self):
        self.x_ant = [0.0, 0.0, 0.0]
        self.y_ant = [0.0, 0.0, 0.0]
        self.hist = [[0.0] * self.n for _ in range(3)]   # buffer circular por eje
        self.suma = [0.0, 0.0, 0.0]
        self.i = 0

    def procesar(self, ax, ay, az):
        entrada = (ax, ay, az)
        m2 = 0.0
        for k in range(3):
            y = self.alfa * (self.y_ant[k] + entrada[k] - self.x_ant[k])
            self.x_ant[k] = entrada[k]
            self.y_ant[k] = y
            h = self.hist[k]
            self.suma[k] += y - h[self.i]
            h[self.i] = y
            v = self.suma[k] / self.n
            m2 += v * v
        self.i = (self.i + 1) % self.n
        return math.sqrt(m2)


class Ventana:
    """Acumula n muestras de magnitud y entrega sus indicadores:
    RMS, pico, ocupacion (fraccion de muestras sobre el umbral de apagado) y la
    forma de onda reducida a 10 valores (el maximo de cada decima de ventana,
    20 Hz con ventanas de 0,5 s) para el sismograma del dashboard."""

    PUNTOS_ONDA = 10

    def __init__(self, n, umbral):
        self.n = n
        self.umbral = umbral
        self.bloque = max(1, n // Ventana.PUNTOS_ONDA)
        self.reiniciar()

    def reiniciar(self):
        self.k = 0
        self.s2 = 0.0
        self.pico = 0.0
        self.sobre = 0
        self.onda = []
        self.max_bloque = 0.0

    def agregar(self, m):
        self.s2 += m * m
        if m > self.pico:
            self.pico = m
        if m >= self.umbral:
            self.sobre += 1
        if m > self.max_bloque:
            self.max_bloque = m
        self.k += 1
        if self.k % self.bloque == 0:
            self.onda.append(self.max_bloque)
            self.max_bloque = 0.0
        if self.k < self.n:
            return None
        resumen = {"rms": math.sqrt(self.s2 / self.n), "pico": self.pico,
                   "ocupacion": self.sobre / self.n, "onda": self.onda}
        self.reiniciar()
        return resumen


class Detector:
    """Decide si una secuencia de ventanas es un evento sismico.

    Una ventana inicia un evento si su RMS supera el umbral leve y la vibracion
    ocupa al menos ocupacion_min de la ventana. El evento se mantiene mientras
    el RMS siga sobre el umbral de apagado (histeresis). Solo se confirma si
    dura duracion_min; se cierra tras fin_evento segundos por debajo."""

    QUIETO, CANDIDATO, EVENTO = 0, 1, 2

    def __init__(self, cfg, ventana_s):
        self.dv = ventana_s
        self.configurar(cfg)
        self.estado = Detector.QUIETO
        self.n_evento = 0
        self.t = 0.0                      # s analizados desde el arranque

    def configurar(self, cfg):
        self.u = (cfg["umbral_leve"], cfg["umbral_moderado"], cfg["umbral_fuerte"])
        self.u_apagado = cfg["umbral_leve"] * (1 - cfg["histeresis"])
        self.ocup_min = cfg["ocupacion_min"]
        self.dur_min = cfg["duracion_min"]
        self.dur_fin = cfg["fin_evento"]

    def nivel(self, rms):
        n = 0
        for i in range(3):
            if rms >= self.u[i]:
                n = i + 1
        return n

    def descripcion(self):
        if self.estado == Detector.CANDIDATO:
            return "EVALUANDO %.1f s" % self.dur
        if self.estado == Detector.EVENTO:
            return "EVENTO %d %.1f s" % (self.n_evento, self.dur)
        return "QUIETO"

    def _resumen(self, tipo):
        return {"tipo": tipo, "id": self.n_evento, "inicio": self.t_ini,
                "duracion": self.dur, "rms_max": self.rms_max,
                "pico_max": self.pico_max, "nivel": self.nivel_ev}

    def evaluar(self, v):
        """Recibe el resumen de una ventana y devuelve la lista de avisos."""
        self.t += self.dv
        rms, ocupada = v["rms"], v["ocupacion"] >= self.ocup_min
        inicia = rms >= self.u[0] and ocupada
        sigue = rms >= self.u_apagado and ocupada
        avisos = []

        if self.estado == Detector.QUIETO:
            if inicia:
                self.estado = Detector.CANDIDATO
                self.t_ini = self.t - self.dv
                self.dur = self.dv
                self.rms_max, self.pico_max = rms, v["pico"]
                self.nivel_ev = 0
            elif rms >= self.u[0]:
                avisos.append({"tipo": "impulso", "rms": rms, "pico": v["pico"],
                               "ocupacion": v["ocupacion"]})

        elif self.estado == Detector.CANDIDATO:
            if sigue:
                self.dur += self.dv
                self.rms_max = max(self.rms_max, rms)
                self.pico_max = max(self.pico_max, v["pico"])
                if self.dur >= self.dur_min - 1e-6:
                    self.estado = Detector.EVENTO
                    self.n_evento += 1
                    self.nivel_ev = self.nivel(self.rms_max)
                    self.quieto = 0.0
                    avisos.append(self._resumen("inicio"))
            else:
                self.estado = Detector.QUIETO
                avisos.append({"tipo": "descartado", "duracion": self.dur,
                               "minimo": self.dur_min, "rms_max": self.rms_max,
                               "pico_max": self.pico_max})

        else:   # EVENTO
            if sigue:
                self.dur += self.quieto + self.dv
                self.quieto = 0.0
                self.rms_max = max(self.rms_max, rms)
                self.pico_max = max(self.pico_max, v["pico"])
                n = self.nivel(self.rms_max)
                if n > self.nivel_ev:
                    self.nivel_ev = n
                    avisos.append(self._resumen("nivel"))
            else:
                self.quieto += self.dv
                if self.quieto >= self.dur_fin - 1e-6:
                    self.estado = Detector.QUIETO
                    avisos.append(self._resumen("fin"))
        return avisos


def texto_aviso(a):
    """Frase para la consola a partir de un aviso del detector."""
    t = a["tipo"]
    if t == "impulso":
        return "Impulso aislado ignorado: RMS %.4f g, ocupacion %d %%" % (
            a["rms"], round(a["ocupacion"] * 100))
    if t == "descartado":
        return "Vibracion descartada: duro %.1f s (minimo %.1f s), RMS max %.4f g" % (
            a["duracion"], a["minimo"], a["rms_max"])
    nombre = NIVELES[a["nivel"]]
    if t == "inicio":
        return "EVENTO %d confirmado: %s (RMS max %.4f g)" % (a["id"], nombre, a["rms_max"])
    if t == "nivel":
        return "EVENTO %d sube a %s (RMS max %.4f g)" % (a["id"], nombre, a["rms_max"])
    return "EVENTO %d terminado: %.1f s, RMS max %.4f g, pico %.4f g, %s" % (
        a["id"], a["duracion"], a["rms_max"], a["pico_max"], nombre)

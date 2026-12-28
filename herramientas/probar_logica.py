"""
probar_logica.py
Prueba en la PC la misma logica que corre en el ESP32 (procesamiento.py y
alarmas.py) con senales sinteticas a 100 Hz, iguales a las que el generador
vibracion.js aplica al MPU-6050 de Wokwi (valores que cambian cada 20 ms).

Uso:  python3 herramientas/probar_logica.py
"""
import math
import os
import random
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(AQUI), "esp32"))

import config                                     # noqa: E402
from procesamiento import Filtro, Ventana, Detector, NIVELES, texto_aviso   # noqa: E402
from alarmas import GestorAlarmas, ALARMA, CONFIRMADA, ENFRIAMIENTO, REPOSO  # noqa: E402

FS = config.FS
random.seed(7)


# ----------------------------------------------------------------- perfiles
def bifasico(a):
    """Golpe o paso: pulso corto que vuelve a cero (valores cada 20 ms)."""
    pasos = [a, -a, a / 2, -a / 4]
    return lambda t: ((pasos[int(t / 0.02)] if t < 0.08 else 0.0), 0.0, 0.0)


def portazo(a, f=8.0, tau=0.15, dur=0.6):
    return lambda t: ((a * math.exp(-t / tau) * math.sin(2 * math.pi * f * t)) if t < dur else 0.0,
                      0.0, 0.0)


def sostenida(a, f=3.0, dur=6.0, a_fin=None):
    def p(t):
        if t >= dur:
            return 0.0, 0.0, 0.0
        amp = a if a_fin is None else a + (a_fin - a) * t / dur
        return (amp * math.sin(2 * math.pi * f * t),
                0.5 * amp * math.sin(2 * math.pi * f * t + 1.0), 0.0)
    return p


def secuencia(segmentos):
    """segmentos: lista de (inicio_s, perfil)."""
    def total(t):
        x = y = z = 0.0
        for t0, p in segmentos:
            if t >= t0:
                dx, dy, dz = p(t - t0)
                x, y, z = x + dx, y + dy, z + dz
        return x, y, z
    return total


# ----------------------------------------------------------------- simulador
class Sistema:
    def __init__(self, cambios=None):
        self.cfg = dict(config.POR_DEFECTO)
        self.cfg.update(cambios or {})
        assert not config.validar(self.cfg)
        self.filtro = Filtro(FS, config.FC_PASA_ALTOS, config.N_MEDIA)
        self.ventana = Ventana(int(config.VENTANA * FS),
                               self.cfg["umbral_leve"] * (1 - self.cfg["histeresis"]))
        self.det = Detector(self.cfg, config.VENTANA)
        self.gestor = GestorAlarmas(self.cfg)
        self.gestor.iniciar()
        self.t = 0.0
        self.registro = []      # (t, rms, pico, ocupacion, detector, gestor)
        self.avisos = []        # (t, aviso)
        self.mensajes = []

    def correr(self, perfil, segundos, ruido=0.003, confirmar_en=None):
        valor = (0.0, 0.0, 0.0)
        for k in range(int(segundos * FS)):
            t_rel = k / FS
            if k % 2 == 0:                       # el generador cambia el valor cada 20 ms
                dx, dy, dz = perfil(t_rel)
                valor = (dx + random.gauss(0, ruido), dy + random.gauss(0, ruido),
                         dz + random.gauss(0, ruido))
            v = self.ventana.agregar(self.filtro.procesar(*valor))
            self.t += 1.0 / FS
            if confirmar_en is not None and abs(t_rel - confirmar_en) < 0.5 / FS:
                self.mensajes += self.gestor.confirmar("el boton", self.t)
            self.mensajes += self.gestor.revisar(self.t)
            if v is None:
                continue
            for a in self.det.evaluar(v):
                self.avisos.append((round(self.t, 2), a))
                if a["tipo"] in ("inicio", "nivel", "fin"):
                    self.mensajes += self.gestor.aviso(a, self.t)
            self.registro.append((round(self.t, 2), v["rms"], v["pico"], v["ocupacion"],
                                  self.det.descripcion(), self.gestor.nombre()))

    def tipos(self):
        return [a["tipo"] for _, a in self.avisos]


def mostrar(titulo, s):
    print("\n==== " + titulo)
    for t, rms, pico, oc, d, g in s.registro:
        if rms >= 0.01 or d != "QUIETO":
            print("%6.1f s  RMS %.4f  pico %.4f  ocup %3d%%  %-16s| %s" % (
                t, rms, pico, round(oc * 100), d, g))
    for t, a in s.avisos:
        print("%6.1f s  >> %s" % (t, texto_aviso(a)))
    for m in s.mensajes:
        print("          >> " + m)


# ----------------------------------------------------------------- pruebas
def prueba_reposo():
    s = Sistema()
    s.correr(lambda t: (0.0, 0.0, 0.0), 20)
    mostrar("1. Reposo 20 s", s)
    rms_max = max(r[1] for r in s.registro[2:])
    print("RMS maximo en reposo: %.4f g" % rms_max)
    assert rms_max < config.POR_DEFECTO["umbral_leve"] / 2
    assert s.avisos == [] and s.gestor.estado == REPOSO


def prueba_golpes():
    s = Sistema()
    perfil = secuencia([(2.0, bifasico(0.6))] + [(6.0, portazo(0.3))] +
                       [(10.0 + 0.55 * i, bifasico(0.15)) for i in range(10)])
    s.correr(perfil, 20)
    mostrar("2. Golpe, portazo y diez pasos", s)
    assert "inicio" not in s.tipos(), s.tipos()
    assert s.gestor.estado == REPOSO


def prueba_sostenida():
    # leve, confirmada con el boton durante el evento
    s = Sistema()
    s.correr(secuencia([(2.0, sostenida(0.035))]), 14, confirmar_en=6.0)
    mostrar("3a. Vibracion sostenida leve", s)
    ini = [a for _, a in s.avisos if a["tipo"] == "inicio"]
    fin = [a for _, a in s.avisos if a["tipo"] == "fin"]
    assert len(ini) == 1 and NIVELES[ini[0]["nivel"]] == "LEVE"
    assert len(fin) == 1 and 5.5 <= fin[0]["duracion"] <= 6.5, fin
    assert s.gestor.estado == ENFRIAMIENTO

    s = Sistema()
    s.correr(secuencia([(2.0, sostenida(0.09))]), 12)
    mostrar("3b. Vibracion sostenida moderada (sin confirmar)", s)
    fin = [a for _, a in s.avisos if a["tipo"] == "fin"]
    assert NIVELES[fin[0]["nivel"]] == "MODERADO"
    assert s.gestor.estado == ALARMA, "la alarma queda activa hasta confirmarla"

    s = Sistema()
    s.correr(secuencia([(2.0, sostenida(0.03, dur=10.0, a_fin=0.2))]), 16, confirmar_en=13.0)
    mostrar("3c. Vibracion creciente hasta fuerte", s)
    niveles = [NIVELES[a["nivel"]] for _, a in s.avisos if a["tipo"] in ("inicio", "nivel")]
    print("niveles:", niveles)
    assert niveles == ["LEVE", "MODERADO", "FUERTE"], niveles


def prueba_reglas():
    # modo noche: leve en silencio, fuerte con sonido continuo
    s = Sistema({"modo_noche": True})
    s.correr(secuencia([(1.0, sostenida(0.035))]), 5)
    assert s.gestor.estado == ALARMA and s.gestor.salidas()[3] == "silencio"
    s.correr(secuencia([(0.0, sostenida(0.2))]), 5)
    assert s.gestor.salidas() == ("apagado", "apagado", "rapido", "continuo"), s.gestor.salidas()
    # escalamiento sin confirmar
    s = Sistema({"escalamiento": 10})
    s.correr(secuencia([(1.0, sostenida(0.035, dur=4))]), 20)
    assert s.gestor.escalada and s.gestor.salidas()[3] == "continuo"
    # enfriamiento: un evento igual no vuelve a alarmar; uno mayor si
    s = Sistema()
    s.correr(secuencia([(1.0, sostenida(0.035, dur=4))]), 8, confirmar_en=4.0)
    assert s.gestor.estado == ENFRIAMIENTO
    s.correr(secuencia([(0.5, sostenida(0.035, dur=4))]), 7)
    assert s.gestor.estado == ENFRIAMIENTO
    assert "Evento registrado sin alarma (enfriamiento)" in s.mensajes
    s.correr(secuencia([(0.5, sostenida(0.09, dur=4))]), 6)
    assert s.gestor.estado == ALARMA and NIVELES[s.gestor.nivel] == "MODERADO"
    # configuracion invalida
    assert config.validar(dict(config.POR_DEFECTO, umbral_leve=0.2))
    print("\n==== Reglas: modo noche, escalamiento y enfriamiento correctos")


if __name__ == "__main__":
    prueba_reposo()
    prueba_golpes()
    prueba_sostenida()
    prueba_reglas()
    print("\nTODAS LAS PRUEBAS PASARON")

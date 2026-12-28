"""
alarma_pc.py
La laptop es el buzzer del sismografo: escucha el topico de alarma en el broker
MQTT y reproduce por los parlantes el patron que indica el ESP32 en el campo sonido.

  aviso         pitido corto cada 2 s          (alarma leve)
  intermitente  pitido de 0,25 s cada 0,5 s    (alarma moderada)
  continuo      tono sin pausa                 (alarma fuerte o escalada)
  silencio      nada                           (reposo, confirmada, modo noche...)

Uso:
  python3 alarma_pc.py            escucha al ESP32 (Ctrl+C para salir)
  python3 alarma_pc.py --probar   suena cada patron 3 s, sin broker
  python3 alarma_pc.py --mudo     muestra los cambios de sonido sin reproducirlos (pruebas)
Requisito: pip install -r requirements.txt   (paho-mqtt)
"""
import argparse
import array
import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
import wave

import paho.mqtt.client as mqtt

BROKER = "broker.hivemq.com"
RAIZ = "utp/ds8/sismo-k7q2/esp32-01/"
MUESTREO = 44100
FRECUENCIA = 2100            # Hz: 44100 / 2100 = 21 muestras por ciclo, el tono se repite sin clics
VOLUMEN = 0.6
PATRONES = {                 # (s sonando, s en silencio) de un ciclo; el archivo se repite
    "aviso": (0.15, 1.85),
    "intermitente": (0.25, 0.25),
    "continuo": (10.0, 0.0),
}


def hora():
    return time.strftime("%H:%M:%S")


def crear_wav(ruta, sonando, silencio):
    n_on, n_off = int(sonando * MUESTREO), int(silencio * MUESTREO)
    rampa = int(0.004 * MUESTREO) if silencio else 0      # sin rampa en el continuo para no cortar el tono
    datos = array.array("h", bytes(2 * (n_on + n_off)))
    for i in range(n_on):
        env = 1.0
        if rampa:
            env = min(1.0, i / rampa, (n_on - i) / rampa)
        datos[i] = int(32767 * VOLUMEN * env * math.sin(2 * math.pi * FRECUENCIA * i / MUESTREO))
    with wave.open(ruta, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(MUESTREO)
        w.writeframes(datos.tobytes())


class Parlante:
    """Reproduce en bucle el archivo del patron actual y lo cambia al instante."""

    def __init__(self, mudo=False):
        self.mudo = mudo
        # Carpeta fija junto al programa: macOS borra los temporales con mas de 3 dias, y el
        # colector corre por dias (asi se quedo mudo el 2 de diciembre).
        self.dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".sonidos")
        os.makedirs(self.dir, exist_ok=True)
        for nombre in PATRONES:
            self._archivo(nombre)
        self.patron = "silencio"
        self.avisado = set()
        self.proc = None
        self.cambio = threading.Event()
        self.windows = sys.platform.startswith("win")
        if self.mudo:
            pass
        elif self.windows:
            import winsound
            self.winsound = winsound
        else:
            self.reproductor = self._buscar_reproductor()
            threading.Thread(target=self._bucle, daemon=True).start()

    def _archivo(self, patron):
        """Ruta del sonido del patron; si alguien lo borro, se vuelve a crear."""
        ruta = os.path.join(self.dir, patron + ".wav")
        if not os.path.exists(ruta):
            crear_wav(ruta, *PATRONES[patron])
        return ruta

    @staticmethod
    def _buscar_reproductor():
        for programa in (["afplay"], ["paplay"], ["aplay", "-q"]):
            if shutil.which(programa[0]):
                return programa
        sys.exit("No se encontro un reproductor de audio (afplay, paplay o aplay)")

    def poner(self, patron):
        if patron not in PATRONES:
            patron = "silencio"
        if patron == self.patron:
            return
        self.patron = patron
        if self.mudo:
            return
        if self.windows:
            ws = self.winsound
            if patron == "silencio":
                ws.PlaySound(None, 0)
            else:
                ws.PlaySound(self._archivo(patron), ws.SND_FILENAME | ws.SND_ASYNC | ws.SND_LOOP)
            return
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        self.cambio.set()

    def _bucle(self):
        while True:
            patron = self.patron
            if patron == "silencio":
                self.cambio.wait(0.5)
                self.cambio.clear()
                continue
            self.proc = subprocess.Popen(self.reproductor + [self._archivo(patron)],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            error = self.proc.communicate()[1].decode(errors="replace").strip()
            if self.proc.returncode not in (0, -15) and patron == self.patron:   # -15: lo cortamos nosotros
                if patron not in self.avisado:
                    self.avisado.add(patron)
                    print("%s  No se pudo reproducir el sonido %s: %s" % (hora(), patron, error or self.proc.returncode),
                          flush=True)
                time.sleep(1)

    def cerrar(self):
        self.poner("silencio")


def probar(parlante):
    for patron in ("aviso", "intermitente", "continuo", "silencio"):
        print("%s  sonido: %s" % (hora(), patron))
        parlante.poner(patron)
        time.sleep(3 if patron != "silencio" else 0.5)


def escuchar(parlante):
    def al_conectar(cliente, datos, banderas, codigo, propiedades=None):
        if codigo == 0:
            print("%s  Conectado a %s; esperando al ESP32..." % (hora(), BROKER))
            cliente.subscribe([(RAIZ + "alarma", 1), (RAIZ + "conexion", 1), (RAIZ + "eventos", 0)])
        else:
            print("%s  El broker rechazo la conexion: %s" % (hora(), codigo))

    def al_desconectar(cliente, datos, banderas, codigo, propiedades=None):
        print("%s  Sin conexion con el broker; reintentando..." % hora())

    def al_mensaje(cliente, datos, msg):
        sub = msg.topic[len(RAIZ):]
        texto = msg.payload.decode("utf-8", "replace")
        if sub == "conexion":
            if texto == "offline":
                parlante.poner("silencio")
                print("%s  ESP32 FUERA DE LINEA: la alarma sigue en sus LEDs y su pantalla" % hora())
            else:
                print("%s  ESP32 en linea" % hora())
            return
        try:
            d = json.loads(texto)
        except ValueError:
            return
        if sub == "alarma":
            sonido = d.get("sonido", "silencio")
            parlante.poner(sonido)
            nivel = (d.get("nivel") or "").upper()
            extra = " ESCALADA" if d.get("escalada") else ""
            print("%s  ALARMA %-12s %-9s%s  sonido: %s" % (hora(), (d.get("estado") or "").upper(),
                                                          nivel, extra, sonido))
        elif sub == "eventos" and d.get("tipo") == "fin":
            print("%s  Evento %s terminado: %s, %.1f s, RMS max %.4f g" % (
                hora(), d.get("id"), (d.get("nivel") or "").upper(), d.get("duracion") or 0,
                d.get("rms_max") or 0))

    def crear(transporte):
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                        client_id="laptop-sismografo-%d" % os.getpid(), transport=transporte)
        c.on_connect = al_conectar
        c.on_disconnect = al_desconectar
        c.on_message = al_mensaje
        c.reconnect_delay_set(1, 10)
        return c

    cliente = crear("tcp")
    try:
        cliente.connect(BROKER, 1883, keepalive=30)
    except OSError:
        print("%s  El puerto 1883 no responde en esta red; se usa WebSocket (puerto 8000)" % hora())
        cliente = crear("websockets")
        cliente.ws_set_options(path="/mqtt")
        cliente.connect(BROKER, 8000, keepalive=30)
    cliente.loop_forever(retry_first_connection=True)


def main():
    ap = argparse.ArgumentParser(description="La laptop como buzzer del sismografo")
    ap.add_argument("--probar", action="store_true", help="suena cada patron 3 s, sin broker")
    ap.add_argument("--mudo", action="store_true", help="no reproduce el sonido (pruebas)")
    args = ap.parse_args()
    parlante = Parlante(mudo=args.mudo)
    try:
        if args.probar:
            probar(parlante)
        else:
            escuchar(parlante)
    except KeyboardInterrupt:
        print()
    finally:
        parlante.cerrar()


if __name__ == "__main__":
    main()

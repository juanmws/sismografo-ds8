"""
monitor.py
Muestra todo lo que publica el sismografo en el broker (Ctrl+C para salir).
Uso:  python3 monitor.py            todos los topicos
      python3 monitor.py --sin-lecturas   sin lecturas ni panel/rms (2 por segundo)
"""
import os
import sys
import time

import paho.mqtt.client as mqtt

BROKER = "broker.hivemq.com"
RAIZ = "utp/ds8/sismo-k7q2/esp32-01/"
SIN_LECTURAS = "--sin-lecturas" in sys.argv


def al_conectar(c, datos, banderas, codigo, propiedades=None):
    print("Conectado a %s, escuchando %s#" % (BROKER, RAIZ))
    c.subscribe(RAIZ + "#", 1)


def al_mensaje(c, datos, msg):
    sub = msg.topic[len(RAIZ):]
    if SIN_LECTURAS and sub in ("lecturas", "panel/rms"):
        return
    if sub.startswith("cmd/") and sub != "cmd/respuesta":
        sub = "cmd/<clave>"
    retenido = " (retenido)" if msg.retain else ""
    print("%s  %-14s %s%s" % (time.strftime("%H:%M:%S"), sub,
                              msg.payload.decode("utf-8", "replace")[:300], retenido), flush=True)


c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="laptop-monitor-%d" % os.getpid())
c.on_connect = al_conectar
c.on_message = al_mensaje
c.connect(BROKER, 1883, keepalive=30)
try:
    c.loop_forever()
except KeyboardInterrupt:
    pass

"""
enviar_comando.py
Envia un comando de texto al sismografo y muestra su respuesta.

Uso:  python3 enviar_comando.py CONFIRMAR
      python3 enviar_comando.py "LEVE 0.03"
Comandos: CONFIRMAR, SILENCIAR, CALIBRAR, ARMAR, DESARMAR, ESTADO, NOCHE SI, NOCHE NO,
          LEVE <g>, MODERADO <g>, FUERTE <g>, DURACION <s>
La clave del topico de comandos se lee de pc/.env (CLAVE_CMD=...).
"""
import os
import sys
import threading

import paho.mqtt.client as mqtt

BROKER = "broker.hivemq.com"
RAIZ = "utp/ds8/sismo-k7q2/esp32-01/"


def leer_clave():
    ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    with open(ruta) as f:
        for linea in f:
            if linea.startswith("CLAVE_CMD="):
                return linea.split("=", 1)[1].strip()
    sys.exit("Falta CLAVE_CMD en pc/.env")


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    comando = " ".join(sys.argv[1:])
    clave = leer_clave()
    respuesta = threading.Event()

    def al_conectar(c, datos, banderas, codigo, propiedades=None):
        c.subscribe(RAIZ + "cmd/respuesta", 1)
        c.publish(RAIZ + "cmd/" + clave, comando, qos=1)

    def al_mensaje(c, datos, msg):
        print("Respuesta del ESP32:", msg.payload.decode("utf-8", "replace"))
        respuesta.set()

    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="laptop-comando-%d" % os.getpid())
    c.on_connect = al_conectar
    c.on_message = al_mensaje
    c.connect(BROKER, 1883, keepalive=30)
    c.loop_start()
    print("Enviado:", comando)
    if not respuesta.wait(10):
        print("Sin respuesta en 10 s: el ESP32 no esta conectado al broker")
    c.loop_stop()
    c.disconnect()


if __name__ == "__main__":
    main()

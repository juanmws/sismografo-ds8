"""
red.py
Comunicacion del sismografo: Wi-Fi, hora por NTP, MQTT con el broker publico
HiveMQ y almacenamiento temporal mientras no hay conexion.

Todo el trabajo de red corre en un hilo aparte. Si el Wi-Fi o el broker tardan o
se caen, el muestreo, el detector y las alarmas del programa principal siguen
funcionando: el programa principal solo deja mensajes con enviar() y recoge los
comandos recibidos con comandos().

Se publica con QoS 0 para que una conexion caida no deje el hilo esperando una
confirmacion. A cambio, los mensajes retenidos (alarma, estado, panel) se vuelven
a publicar en cada reconexion y las lecturas y los eventos que no se pudieron
enviar se guardan en pendientes.jsonl y se envian al volver la conexion.
"""
import _thread
import binascii
import gc
import json
import os
import time

import machine
import network
import ntptime
from umqtt.simple import MQTTClient

import secretos

BROKER = "broker.hivemq.com"
PUERTO = 1883
RAIZ = "utp/ds8/sismo-k7q2/esp32-01/"
PENDIENTES = "/pendientes.jsonl"     # siempre en la flash del ESP32
MAX_PENDIENTES = 150000          # bytes en la flash (unos 15 minutos sin conexion)
POTENCIA_DBM = 8.5               # potencia de transmision reducida: menos pico de corriente
REINTENTO_WIFI = 12000           # ms que se le da a cada red antes de probar la siguiente
VOLCADO = 10000                  # ms entre escrituras de pendientes en la flash
REINTENTO_MQTT = 8000            # ms entre intentos de conexion al broker
REINTENTO_HORA = 30000           # ms entre intentos de sincronizar la hora
PING = 20000                     # ms entre pings al broker (keepalive de 60 s)
MAX_COLA = 60                    # mensajes en memoria esperando al hilo de red
DESFASE = 946684800 if time.gmtime(0)[0] == 2000 else 0   # epoca 2000 -> 1970


def _ahora_ms():
    return time.ticks_ms()


class Red:
    def __init__(self, log):
        self.log = log
        # El arranque del radio pide un pico de corriente: con el USB de la laptop, los LEDs y
        # la OLED encendidos, el voltaje cae y el ESP32 se reinicia (brownout). Por eso main.py
        # crea la red antes que el resto del hardware y aqui se baja la potencia.
        self.wlan = network.WLAN(network.STA_IF)
        self.wlan.active(True)          # la potencia se baja en el hilo, cuando el radio ya arranco
        self.cliente = None
        self.mqtt_ok = False
        self.hora_ok = False
        self.ssid = None
        self.parar = False
        self.cola = []               # (subtopico, datos, retener, guardar, ms)
        self.ultimos = {}            # subtopico retenido -> (datos, ms), para reenviar al reconectar
        self.entrantes = []          # comandos recibidos (texto)
        ahora = _ahora_ms()
        self.t_wifi = time.ticks_add(ahora, -REINTENTO_WIFI)
        self.t_mqtt = time.ticks_add(ahora, -REINTENTO_MQTT)
        self.t_hora = time.ticks_add(ahora, -REINTENTO_HORA)
        self.t_ping = ahora
        self.ultimo_log = ""
        self.topico_cmd = (RAIZ + "cmd/" + secretos.CLAVE_CMD).encode()
        self.id = b"sismo-" + binascii.hexlify(machine.unique_id())
        self.arranque = binascii.hexlify(os.urandom(4)).decode()
        self.n_pend, self.bytes_pend = self._contar_pendientes()
        self.pos_pend = 0
        self.buffer_pend = []        # lineas pendientes que todavia no se escribieron en la flash
        self.t_volcado = ahora
        self.i_red = 0
        self.wifi_avisado = False
        self.descartados = 0
        self.vivo = True
        _thread.stack_size(8 * 1024)        # la pila sale de la memoria interna que usa el Wi-Fi
        _thread.start_new_thread(self._hilo, ())

    # ------------------------------------------------ uso desde el programa principal
    def hora(self):
        """Hora Unix en segundos enteros, o None si todavia no se sincronizo."""
        return time.time() + DESFASE if self.hora_ok else None

    def indicador(self):
        if self.mqtt_ok:
            return "MQTT"
        if self.wlan.isconnected():
            return "WIFI"
        return "----"

    def rssi(self):
        try:
            return self.wlan.status("rssi") if self.wlan.isconnected() else None
        except Exception:
            return None

    def enviar(self, sub, datos, retener=False, guardar=False):
        """Deja un mensaje para publicar en RAIZ + sub. datos: diccionario (JSON) o texto.
        retener: el broker lo guarda y se reenvia al reconectar (alarma, estado, panel).
        guardar: si no hay conexion, va a pendientes.jsonl (lecturas y eventos)."""
        if isinstance(datos, dict):
            datos = dict(datos)
            if datos.get("t") is None:
                datos["t"] = self.hora()
        if len(self.cola) >= MAX_COLA:
            self.cola.pop(0)
            self.descartados += 1
        self.cola.append((sub, datos, retener, guardar, _ahora_ms()))

    def comandos(self):
        """Devuelve y vacia la lista de comandos recibidos."""
        if not self.entrantes:
            return []
        c = self.entrantes
        self.entrantes = []
        return c

    def detener(self):
        self.parar = True

    # ------------------------------------------------ hilo de red
    def _log(self, texto, repetir=False):
        if repetir or texto != self.ultimo_log:
            self.ultimo_log = texto
            self.log(texto)

    def _bajar_potencia(self):
        time.sleep_ms(1000)             # configurar el radio recien encendido lo deja sin recibir
        try:
            self.wlan.config(txpower=POTENCIA_DBM)
        except Exception:
            pass

    def _reiniciar_radio(self):
        try:
            self.wlan.active(False)
            time.sleep_ms(300)
            self.wlan.active(True)
        except Exception:
            pass
        self._bajar_potencia()

    def _hilo(self):
        self._bajar_potencia()
        t_gc = _ahora_ms()
        while not self.parar:
            if time.ticks_diff(_ahora_ms(), t_gc) >= 5000:
                t_gc = _ahora_ms()
                gc.collect()            # que el heap de Python no crezca a costa del Wi-Fi
            try:
                self._paso()
            except Exception as e:      # nunca se cae el hilo: se reintenta
                self._caida("error de red: %r" % (e,))
            time.sleep_ms(20)
        try:
            self._volcar()                      # lo pendiente queda en la flash
        except Exception:
            pass
        try:
            if self.mqtt_ok:
                self.cliente.publish(RAIZ.encode() + b"conexion", b"offline", True)
                self.cliente.disconnect()
        except Exception:
            pass
        self.mqtt_ok = False
        self.vivo = False

    def _paso(self):
        ahora = _ahora_ms()
        if not self.wlan.isconnected():
            self.wifi_avisado = False
            if self.mqtt_ok:
                self._caida("se perdio el Wi-Fi")
            if time.ticks_diff(ahora, self.t_wifi) >= REINTENTO_WIFI:
                self.t_wifi = ahora
                self._conectar_wifi()
            self._sin_conexion()
            return
        if not self.wifi_avisado:
            self.wifi_avisado = True
            if self.ssid is None:               # el controlador se reconecto por su cuenta
                try:
                    self.ssid = self.wlan.config("ssid")
                except Exception:
                    self.ssid = "?"
            self._log("Wi-Fi conectado a %s (IP %s)" % (self.ssid, self.wlan.ifconfig()[0]), True)
        if not self.hora_ok and time.ticks_diff(ahora, self.t_hora) >= REINTENTO_HORA:
            self.t_hora = ahora
            self._sincronizar_hora()
        if not self.mqtt_ok:
            if time.ticks_diff(ahora, self.t_mqtt) >= REINTENTO_MQTT:
                self.t_mqtt = ahora
                self._conectar_mqtt()
            if not self.mqtt_ok:
                self._sin_conexion()
                return
        self._vaciar_cola()
        self.cliente.check_msg()
        if time.ticks_diff(ahora, self.t_ping) >= PING:
            self.t_ping = ahora
            self.cliente.ping()
        self._enviar_pendientes(8)

    def _conectar_wifi(self):
        # Sin wlan.scan(): desde el hilo de red el escaneo falla (0x0102) o deja el radio sin
        # recibir. connect() busca la red por su cuenta dentro del controlador Wi-Fi, sin
        # frenar el programa; si no la encuentra, en el siguiente intento se prueba la otra.
        estado = self.wlan.status()
        if self.ssid is not None and estado == getattr(network, "STAT_WRONG_PASSWORD", -1):
            self._log("Wi-Fi %s: contrasena incorrecta (revisar secretos.py)" % self.ssid)
        ssid, clave = secretos.REDES[self.i_red % len(secretos.REDES)]
        self.i_red += 1
        gc.collect()
        try:
            # Siempre se desconecta antes: si un intento anterior sigue reintentando en segundo
            # plano, connect() da "Wifi Internal State Error" y el radio deja de responder
            self.wlan.disconnect()
            time.sleep_ms(100)
            self.ssid = ssid
            self.wlan.connect(ssid, clave)
        except Exception as e:
            self._log("No se pudo iniciar la conexion Wi-Fi (%r): se reinicia el radio" % (e,))
            self._reiniciar_radio()
            return
        self._log("Buscando Wi-Fi: %s. En el iPhone: Ajustes > Compartir Internet abierto, "
                  "con Maximizar compatibilidad (2,4 GHz)" % ", ".join(r[0] for r in secretos.REDES))

    def _sincronizar_hora(self):
        try:
            ntptime.settime()
            self.hora_ok = True
            self._log("Hora sincronizada por NTP")
        except Exception as e:
            self._log("No se pudo sincronizar la hora: %r" % (e,))

    def _conectar_mqtt(self):
        try:
            c = MQTTClient(self.id, BROKER, port=PUERTO, keepalive=60)
            c.set_last_will(RAIZ.encode() + b"conexion", b"offline", True, 1)
            c.set_callback(self._al_mensaje)
            try:
                c.connect(timeout=10)                # nunca mas de 10 s esperando al broker
            except TypeError:                        # umqtt.simple antiguo, sin timeout
                c.connect()
            c.subscribe(self.topico_cmd, 1)
            c.publish(RAIZ.encode() + b"conexion", b"online", True)
            for sub, (datos, ms) in self.ultimos.items():   # se arma ahora: ya hay hora
                c.publish((RAIZ + sub).encode(), self._texto(datos, ms).encode(), True)
        except Exception as e:
            self._log("No se pudo conectar al broker: %r" % (e,))
            return
        self.cliente = c
        self.mqtt_ok = True
        self.t_ping = _ahora_ms()
        self._log("MQTT conectado a %s; comandos en cmd/<clave>" % BROKER)

    def _al_mensaje(self, topico, mensaje):
        try:
            self.entrantes.append(mensaje.decode().strip())
        except Exception:
            pass

    def _caida(self, motivo):
        if self.mqtt_ok:
            self._log("Conexion con el broker perdida: " + motivo, True)
        elif motivo.startswith("error"):
            self._log(motivo)
        self.mqtt_ok = False
        try:
            if self.cliente:
                self.cliente.sock.close()
        except Exception:
            pass
        self.cliente = None

    def _texto(self, datos, ms):
        if isinstance(datos, dict):
            if datos.get("t") is None and self.hora_ok:
                datos["t"] = time.time() + DESFASE - time.ticks_diff(_ahora_ms(), ms) // 1000
            return json.dumps(datos)
        return str(datos)

    def _vaciar_cola(self):
        cola = self.cola
        self.cola = []
        for i, (sub, datos, retener, guardar, ms) in enumerate(cola):
            texto = self._texto(datos, ms)
            if retener:
                self.ultimos[sub] = (datos, ms)
            try:
                self.cliente.publish((RAIZ + sub).encode(), texto.encode(), retener)
            except Exception:
                self.cola = cola[i:] + self.cola      # se reintenta tras reconectar
                raise

    def _sin_conexion(self):
        if self.buffer_pend and time.ticks_diff(_ahora_ms(), self.t_volcado) >= VOLCADO:
            self._volcar()
        if not self.cola:
            return
        cola = self.cola
        self.cola = []
        for sub, datos, retener, guardar, ms in cola:
            if retener:
                self.ultimos[sub] = (datos, ms)
            elif guardar:
                self._guardar(sub, datos, ms)

    # ------------------------------------------------ almacenamiento temporal
    def _contar_pendientes(self):
        try:
            n = 0
            with open(PENDIENTES) as f:
                for _ in f:
                    n += 1
            return n, os.stat(PENDIENTES)[6]
        except OSError:
            return 0, 0

    def _guardar(self, sub, datos, ms):
        if self.bytes_pend >= MAX_PENDIENTES:
            self.descartados += 1
            return
        linea = json.dumps({"s": sub, "p": datos, "ms": ms, "a": self.arranque}) + "\n"
        self.buffer_pend.append(linea)          # se escribe en bloque: cada escritura en la
        self.n_pend += 1                        # flash detiene el procesador un instante
        self.bytes_pend += len(linea)

    def _volcar(self):
        self.t_volcado = _ahora_ms()
        if not self.buffer_pend:
            return
        lineas = self.buffer_pend
        self.buffer_pend = []
        try:
            with open(PENDIENTES, "a") as f:
                for linea in lineas:            # linea por linea: sin bloques grandes en memoria
                    f.write(linea)
        except OSError:
            self.descartados += len(lineas)
            self.n_pend = max(0, self.n_pend - len(lineas))

    def _enviar_pendientes(self, cuantos):
        if not self.n_pend:
            return
        if self.buffer_pend:
            self._volcar()
        enviados = 0
        with open(PENDIENTES) as f:
            f.seek(self.pos_pend)
            while enviados < cuantos:
                linea = f.readline()
                if not linea:
                    break
                try:
                    r = json.loads(linea)
                    datos = r["p"]
                    if isinstance(datos, dict) and datos.get("t") is None and self.hora_ok \
                            and r.get("a") == self.arranque:
                        datos["t"] = time.time() + DESFASE - time.ticks_diff(_ahora_ms(), r["ms"]) // 1000
                    if isinstance(datos, dict):
                        datos["diferido"] = True
                    texto = json.dumps(datos) if isinstance(datos, dict) else str(datos)
                    self.cliente.publish((RAIZ + r["s"]).encode(), texto.encode(), False)
                except ValueError:
                    pass                              # linea danada: se salta
                self.pos_pend = f.tell()
                self.n_pend = max(0, self.n_pend - 1)
                enviados += 1
            terminado = not linea if enviados < cuantos else False
        if terminado or self.n_pend == 0:
            try:
                os.remove(PENDIENTES)
            except OSError:
                pass
            self._log("Datos guardados sin conexion: enviados", True)
            self.n_pend, self.bytes_pend, self.pos_pend = 0, 0, 0

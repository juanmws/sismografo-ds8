"""
colector.py
Corre en la laptop: escucha al sismografo en el broker MQTT, guarda todo en Supabase
y ademas hace de buzzer (reproduce el patron de sonido de la alarma).

  lecturas            -> tabla lecturas (en lotes cada 2 s)
  eventos             -> tabla eventos (inicio, cambio de nivel y fin del mismo evento)
  alarma              -> dispositivos.alarma, confirmacion del ultimo evento y sonido
  estado              -> tabla estado_dispositivo, dispositivos.estado y configuracion si cambio
  conexion            -> dispositivos.en_linea y ultima_conexion
  cmd/<clave>         -> tabla comandos con origen app (los de la web ya los registra la web)
  cmd/respuesta       -> resultado del comando de la app

Uso:  python3 colector.py           (Ctrl+C para salir)
      python3 colector.py --mudo    sin sonido
Necesita en pc/.env: CLAVE_CMD, SUPABASE_URL y SUPABASE_SERVICE_KEY.
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import paho.mqtt.client as mqtt
from paho.mqtt.properties import Properties  # noqa: F401  (MQTT v5)

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
from alarma_pc import Parlante  # noqa: E402

BROKER = "broker.hivemq.com"
RAIZ = "utp/ds8/sismo-k7q2/esp32-01/"
DISPOSITIVO = RAIZ.rstrip("/").split("/")[-1]
LOTE_S = 2.0


def hora():
    return time.strftime("%H:%M:%S")


def log(texto):
    print("%s  %s" % (hora(), texto), flush=True)


def leer_env():
    env = {}
    with open(os.path.join(AQUI, ".env")) as f:
        for linea in f:
            linea = linea.strip()
            if linea and not linea.startswith("#") and "=" in linea:
                k, v = linea.split("=", 1)
                env[k.strip()] = v.strip()
    faltan = [k for k in ("CLAVE_CMD", "SUPABASE_URL", "SUPABASE_SERVICE_KEY") if not env.get(k)]
    if faltan:
        sys.exit("Faltan en pc/.env: " + ", ".join(faltan))
    return env


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


def desde_unix(t):
    return datetime.fromtimestamp(t, timezone.utc) if t else None


class Supabase:
    """Cliente minimo de la API REST de Supabase (PostgREST) con la clave service_role."""

    def __init__(self, url, clave):
        self.url = url.rstrip("/") + "/rest/v1/"
        self.cab = {"apikey": clave, "Authorization": "Bearer " + clave,
                    "Content-Type": "application/json"}

    def _pedir(self, metodo, ruta, cuerpo=None, prefer=None):
        cab = dict(self.cab)
        if prefer:
            cab["Prefer"] = prefer
        datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
        req = urllib.request.Request(self.url + ruta, data=datos, headers=cab, method=metodo)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                texto = r.read().decode()
                return json.loads(texto) if texto else None
        except urllib.error.HTTPError as e:
            raise RuntimeError("%s %s: %s %s" % (metodo, ruta.split("?")[0], e.code, e.read().decode()[:300]))

    def insertar(self, tabla, filas, devolver=False):
        return self._pedir("POST", tabla, filas, "return=representation" if devolver else "return=minimal")

    def upsert(self, tabla, filas, conflicto, devolver=False):
        prefer = "resolution=merge-duplicates," + ("return=representation" if devolver else "return=minimal")
        return self._pedir("POST", "%s?on_conflict=%s" % (tabla, conflicto), filas, prefer)

    def actualizar(self, tabla, filtro, cambios):
        return self._pedir("PATCH", "%s?%s" % (tabla, filtro), cambios, "return=minimal")

    def rpc(self, funcion, args):
        return self._pedir("POST", "rpc/" + funcion, args)


class Colector:
    def __init__(self, env, parlante):
        self.db = Supabase(env["SUPABASE_URL"], env["SUPABASE_SERVICE_KEY"])
        self.clave = env["CLAVE_CMD"]
        self.parlante = parlante
        fila = self.db.upsert("dispositivos", [{"nombre": DISPOSITIVO}], "nombre", devolver=True)[0]
        self.disp = fila["id"]
        self.lote = []
        self.candado = threading.Lock()
        self.alarma_previa = {}
        self.config_previa = None
        self.cmd_pendiente = None            # (id, hora) del ultimo comando de la app sin respuesta
        self.guardadas = 0
        log("Dispositivo %s registrado en Supabase (id %d)" % (DISPOSITIVO, self.disp))
        threading.Thread(target=self._volcar_lotes, daemon=True).start()

    # ------------------------------------------------------------ util
    def _seguro(self, que, funcion, *args):
        try:
            return funcion(*args)
        except Exception as e:
            log("Error al guardar %s: %s" % (que, e))

    def _volcar_lotes(self):
        while True:
            time.sleep(LOTE_S)
            with self.candado:
                lote, self.lote = self.lote, []
            if not lote:
                continue
            try:
                self.db.insertar("lecturas", lote)
                self.guardadas += len(lote)
            except Exception as e:
                log("Error al guardar lecturas (se reintenta): %s" % e)
                with self.candado:
                    self.lote = (lote + self.lote)[-2000:]

    # ------------------------------------------------------------ mensajes
    def mensaje(self, sub, texto, desde_web, retenido=False):
        if sub == "conexion":
            en_linea = texto == "online"
            cambios = {"en_linea": en_linea}
            if en_linea:
                cambios["ultima_conexion"] = iso(datetime.now(timezone.utc))
            self._seguro("conexion", self.db.actualizar, "dispositivos", "id=eq.%d" % self.disp, cambios)
            log("ESP32 %s" % ("en linea" if en_linea else "FUERA DE LINEA"))
            if not en_linea:
                self.parlante.poner("silencio")
            return
        if sub.startswith("cmd/"):
            if sub == "cmd/respuesta":
                self._respuesta(texto)
            elif sub == "cmd/" + self.clave and not desde_web:
                self._comando_app(texto)
            return
        if sub.startswith("panel/"):
            return
        try:
            d = json.loads(texto)
        except ValueError:
            return
        if sub == "lecturas":
            self._lectura(d)
        elif sub == "eventos":
            self._evento(d)
        elif sub == "alarma":
            self._alarma(d)
        elif sub == "estado":
            self._estado(d, retenido)

    def _lectura(self, d):
        diferido = bool(d.get("diferido"))
        ts = desde_unix(d.get("t")) if diferido else datetime.now(timezone.utc)
        if ts is None:
            return
        with self.candado:
            self.lote.append({"dispositivo_id": self.disp, "ts": iso(ts), "seq": d.get("seq"),
                              "rms": d.get("rms"), "pico": d.get("pico"), "ocupacion": d.get("ocup"),
                              "onda": d.get("onda"), "diferido": diferido})

    def _evento(self, d):
        inicio = desde_unix(d.get("inicio"))
        if inicio is None:                       # el ESP32 aun no tenia hora: se estima
            inicio = datetime.now(timezone.utc) - timedelta(seconds=d.get("duracion") or 0)
        fila = {"dispositivo_id": self.disp, "n_evento": d.get("id"), "inicio": iso(inicio),
                "duracion_s": d.get("duracion"), "rms_max": d.get("rms_max"), "pico_max": d.get("pico_max"),
                "nivel": d.get("nivel"), "modo_noche": d.get("modo_noche")}
        if d.get("tipo") == "fin":
            fila["fin"] = iso(inicio + timedelta(seconds=d.get("duracion") or 0))
        self._seguro("evento", self.db.upsert, "eventos", [fila], "dispositivo_id,inicio")
        log("Evento %s %s: %s, %.1f s, RMS max %.4f g" % (d.get("id"), d.get("tipo"), (d.get("nivel") or "").upper(),
                                                       d.get("duracion") or 0, d.get("rms_max") or 0))

    def _alarma(self, d):
        self.parlante.poner(d.get("sonido", "silencio"))
        previa = self.alarma_previa
        self.alarma_previa = d
        self._seguro("alarma", self.db.actualizar, "dispositivos", "id=eq.%d" % self.disp, {"alarma": d})
        if d.get("estado") in ("confirmada", "enfriamiento") and previa.get("estado") == "activa" and d.get("origen"):
            ts = desde_unix(d.get("t")) or datetime.now(timezone.utc)
            self._seguro("confirmacion", self.db.rpc, "confirmar_ultimo_evento",
                         {"p_dispositivo": self.disp, "p_origen": d.get("origen"),
                          "p_escalado": bool(previa.get("escalada")), "p_ts": iso(ts)})
        log("Alarma %s %s, sonido %s" % ((d.get("estado") or "").upper(), (d.get("nivel") or "").upper(),
                                         d.get("sonido")))

    def _estado(self, d, retenido=False):
        if retenido:                     # estado viejo guardado en el broker: no es una medicion nueva
            self._seguro("estado", self.db.actualizar, "dispositivos", "id=eq.%d" % self.disp, {"estado": d})
            self.config_previa = d.get("config")
            return
        self._seguro("estado", self.db.insertar, "estado_dispositivo", [{
            "dispositivo_id": self.disp, "uptime_s": d.get("uptime"), "mem_libre": d.get("mem_libre"),
            "mem_interna": d.get("mem_interna"), "rssi_dbm": d.get("rssi"), "armado": d.get("armado"),
            "modo_noche": d.get("modo_noche"), "pendientes": d.get("pendientes")}])
        self._seguro("estado", self.db.actualizar, "dispositivos", "id=eq.%d" % self.disp, {
            "estado": d, "en_linea": True, "ultima_conexion": iso(datetime.now(timezone.utc))})
        config = d.get("config")
        if config and config != self.config_previa:
            if self.config_previa is not None:
                self._seguro("configuracion", self.db.insertar, "configuracion",
                             [{"dispositivo_id": self.disp, "valores": config}])
                log("Configuracion del ESP32 cambiada")
            self.config_previa = config

    def _comando_app(self, texto):
        partes = texto.split()
        fila = {"dispositivo_id": self.disp, "origen": "app", "accion": (partes[0] if partes else "").upper(),
                "parametros": {"texto": texto}}
        r = self._seguro("comando", self.db.insertar, "comandos", [fila], True)
        if r:
            self.cmd_pendiente = (r[0]["id"], time.time())
        log("Comando desde la app: %s" % texto)

    def _respuesta(self, texto):
        if self.cmd_pendiente and time.time() - self.cmd_pendiente[1] < 20:
            self._seguro("respuesta", self.db.actualizar, "comandos", "id=eq.%d" % self.cmd_pendiente[0],
                         {"resultado": texto})
            self.cmd_pendiente = None
        log("Respuesta del ESP32: %s" % texto)


def main():
    ap = argparse.ArgumentParser(description="Colector del sismografo: MQTT -> Supabase, y la laptop como buzzer")
    ap.add_argument("--mudo", action="store_true", help="no reproduce el sonido de la alarma")
    args = ap.parse_args()
    env = leer_env()
    parlante = Parlante(mudo=args.mudo)
    colector = Colector(env, parlante)

    def al_conectar(c, datos, banderas, codigo, propiedades=None):
        log("Conectado a %s; guardando en Supabase" % BROKER)
        c.subscribe(RAIZ + "#", 1)

    def al_mensaje(c, datos, msg):
        props = getattr(msg, "properties", None)
        usuario = dict(getattr(props, "UserProperty", None) or []) if props else {}
        try:
            colector.mensaje(msg.topic[len(RAIZ):], msg.payload.decode("utf-8", "replace"),
                             usuario.get("origen") == "web", bool(msg.retain))
        except Exception as e:
            log("Error procesando %s: %s" % (msg.topic, e))

    cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="colector-%d" % os.getpid(),
                          protocol=mqtt.MQTTv5)
    cliente.on_connect = al_conectar
    cliente.on_message = al_mensaje
    cliente.reconnect_delay_set(1, 10)
    cliente.connect(BROKER, 1883, keepalive=30)
    try:
        cliente.loop_forever(retry_first_connection=True)
    except KeyboardInterrupt:
        print()
    finally:
        parlante.cerrar()


if __name__ == "__main__":
    main()

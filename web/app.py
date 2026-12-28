"""
app.py
Dashboard web del sismografo (Flask en Vercel).

- Inicio de sesion con Supabase Auth (correo y contrasena). Sin sesion no se ve nada.
- Lee la base de Supabase con la sesion del usuario: las reglas RLS solo dejan leer a usuarios
  autenticados. La web nunca usa la clave service_role.
- Los controles publican el mismo comando de texto que IoT MQTT Panel en cmd/<clave> y esperan
  la respuesta del ESP32; el comando queda registrado en la tabla comandos con el usuario.

Variables de entorno: SUPABASE_URL, SUPABASE_ANON_KEY, SECRET_KEY, CLAVE_CMD.
En local se leen de web/.env.
"""
import csv
import io
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from functools import wraps

from flask import Flask, Response, jsonify, redirect, render_template, request, session, url_for
import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

AQUI = os.path.dirname(os.path.abspath(__file__))


def _cargar_env_local():
    ruta = os.path.join(AQUI, ".env")
    if not os.path.exists(ruta):
        return
    with open(ruta) as f:
        for linea in f:
            linea = linea.strip()
            if linea and not linea.startswith("#") and "=" in linea:
                k, v = linea.split("=", 1)
                if v.strip():
                    os.environ.setdefault(k.strip(), v.strip())


_cargar_env_local()
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
ANON = os.environ.get("SUPABASE_ANON_KEY", "")
CLAVE_CMD = os.environ.get("CLAVE_CMD", "")
BROKER = "broker.hivemq.com"
RAIZ = "utp/ds8/sismo-k7q2/esp32-01/"
DISPOSITIVO = "esp32-01"

# En Vercel los archivos estaticos se sirven desde public/ (CDN); en local los sirve Flask
app = Flask(__name__, static_folder="public/static", static_url_path="/static")
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=bool(os.environ.get("VERCEL")),
                  PERMANENT_SESSION_LIFETIME=12 * 3600)


# ------------------------------------------------------------------ Supabase
class ErrorSupabase(Exception):
    def __init__(self, codigo, texto):
        super().__init__(texto)
        self.codigo = codigo


def _http(metodo, url, cuerpo=None, cabeceras=None):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    cab = {"apikey": ANON, "Content-Type": "application/json"}
    cab.update(cabeceras or {})
    try:
        req = urllib.request.Request(url, data=datos, headers=cab, method=metodo)
        with urllib.request.urlopen(req, timeout=12) as r:
            texto = r.read().decode()
            return json.loads(texto) if texto else None
    except urllib.error.HTTPError as e:
        raise ErrorSupabase(e.code, e.read().decode()[:400])
    except (urllib.error.URLError, ValueError, OSError) as e:      # sin red o sin SUPABASE_URL
        raise ErrorSupabase(0, str(e))


@app.errorhandler(ErrorSupabase)
def error_supabase(e):
    if request.path.startswith("/api/"):
        return jsonify(error="La base de datos no respondio (%s)." % (e.codigo or "sin conexion")), 502
    return render_template("login.html", error="La base de datos no respondio. Intenta de nuevo.", correo=""), 502


def _guardar_sesion(r):
    session.permanent = True
    session["at"] = r["access_token"]
    session["rt"] = r["refresh_token"]
    session["exp"] = int(time.time()) + int(r.get("expires_in", 3600))
    usuario = r.get("user") or {}
    session["uid"] = usuario.get("id")
    session["correo"] = usuario.get("email")


def token():
    """Token de acceso vigente; lo renueva si vence en menos de un minuto."""
    if "at" not in session:
        return None
    if session.get("exp", 0) - time.time() < 60:
        try:
            r = _http("POST", SUPABASE_URL + "/auth/v1/token?grant_type=refresh_token",
                      {"refresh_token": session["rt"]})
            _guardar_sesion(r)
        except ErrorSupabase:
            session.clear()
            return None
    return session["at"]


def db(metodo, ruta, cuerpo=None, prefer=None):
    cab = {"Authorization": "Bearer " + (token() or "")}
    if prefer:
        cab["Prefer"] = prefer
    return _http(metodo, SUPABASE_URL + "/rest/v1/" + ruta, cuerpo, cab)


def id_dispositivo():
    filas = db("GET", "dispositivos?select=id&nombre=eq." + DISPOSITIVO)
    return filas[0]["id"] if filas else None


def requiere_sesion(api=False):
    def decorador(f):
        @wraps(f)
        def envoltura(*a, **k):
            if not token():
                if api:
                    return jsonify(error="La sesion vencio. Vuelve a iniciar sesion."), 401
                return redirect(url_for("login"))
            return f(*a, **k)
        return envoltura
    return decorador


# ------------------------------------------------------------------ paginas
@app.get("/login")
def login():
    if token():
        return redirect(url_for("panel"))
    return render_template("login.html", error=None, correo="")


@app.post("/login")
def iniciar_sesion():
    correo = request.form.get("correo", "").strip()
    clave = request.form.get("clave", "")
    try:
        r = _http("POST", SUPABASE_URL + "/auth/v1/token?grant_type=password",
                  {"email": correo, "password": clave})
    except ErrorSupabase as e:
        error = ("El correo o la contraseña no coinciden." if e.codigo in (400, 401)
                 else "Falta configurar Supabase en el servidor." if not SUPABASE_URL
                 else "Supabase no respondió. Intenta de nuevo en un momento.")
        return render_template("login.html", error=error, correo=correo), 401
    _guardar_sesion(r)
    return redirect(url_for("panel"))


@app.post("/logout")
def cerrar_sesion():
    try:
        if "at" in session:
            _http("POST", SUPABASE_URL + "/auth/v1/logout", None, {"Authorization": "Bearer " + session["at"]})
    except ErrorSupabase:
        pass
    session.clear()
    return redirect(url_for("login"))


@app.get("/")
@requiere_sesion()
def panel():
    return render_template("panel.html", correo=session.get("correo"))


# ------------------------------------------------------------------ API
@app.get("/api/sesion")
@requiere_sesion(api=True)
def api_sesion():
    """Datos para que el navegador reciba las lecturas en vivo (Supabase Realtime con RLS)."""
    return jsonify(url=SUPABASE_URL, anon=ANON, token=token(), vence=session.get("exp"))


@app.get("/api/estado")
@requiere_sesion(api=True)
def api_estado():
    disp = db("GET", "dispositivos?select=*&nombre=eq." + DISPOSITIVO)
    if not disp:
        return jsonify(dispositivo=None, ultimo_evento=None, comandos=[], estacion=ESTACION)
    d = disp[0]
    ultimo = db("GET", "eventos?select=*&dispositivo_id=eq.%d&order=inicio.desc&limit=1" % d["id"])
    comandos = db("GET", "comandos?select=ts,origen,accion,parametros,resultado,perfiles(nombre)"
                         "&dispositivo_id=eq.%d&order=ts.desc&limit=8" % d["id"])
    return jsonify(dispositivo=d, ultimo_evento=ultimo[0] if ultimo else None, comandos=comandos,
                   estacion=ESTACION)


@app.get("/api/lecturas")
@requiere_sesion(api=True)
def api_lecturas():
    """Lecturas de un intervalo (por defecto, el ultimo minuto) para el sismograma."""
    disp = id_dispositivo()
    if disp is None:
        return jsonify([])
    filtro = ["dispositivo_id=eq.%d" % disp]
    desde, hasta = request.args.get("desde"), request.args.get("hasta")
    if desde:
        filtro.append("ts=gte." + urllib.parse.quote(desde))
    if hasta:
        filtro.append("ts=lte." + urllib.parse.quote(hasta))
    limite = min(int(request.args.get("limite", 120)), 5000)
    filas = db("GET", "lecturas?select=ts,seq,rms,pico,ocupacion,onda,diferido&%s&order=ts.desc&limit=%d"
                      % ("&".join(filtro), limite))
    return jsonify(list(reversed(filas)))


def _filtro_eventos(disp):
    filtro = ["dispositivo_id=eq.%d" % disp]
    desde, hasta, nivel = request.args.get("desde"), request.args.get("hasta"), request.args.get("nivel")
    if desde:
        filtro.append("inicio=gte." + urllib.parse.quote(desde))
    if hasta:
        filtro.append("inicio=lte." + urllib.parse.quote(hasta + ("T23:59:59" if len(hasta) == 10 else "")))
    if nivel in ("leve", "moderado", "fuerte"):
        filtro.append("nivel=eq." + nivel)
    return "&".join(filtro)


# ------------------------------------------------------------------ ubicacion del sismografo
# El sensor mide la vibracion en el lugar donde esta; no calcula epicentros. El mapa del panel
# muestra este punto y los eventos medidos aqui.
ESTACION = {
    "nombre": "UTP, Edificio 3, Facultad de Ingeniería de Sistemas Computacionales",
    "lat": 9.022000,      # Edificio #3 del campus Victor Levi Sasso (OpenStreetMap)
    "lon": -79.532039,
}


@app.get("/api/eventos")
@requiere_sesion(api=True)
def api_eventos():
    disp = id_dispositivo()
    if disp is None:
        return jsonify([])
    return jsonify(db("GET", "eventos?select=*&%s&order=inicio.desc&limit=200" % _filtro_eventos(disp)))


@app.get("/api/eventos.csv")
@requiere_sesion(api=True)
def api_eventos_csv():
    disp = id_dispositivo()
    filas = db("GET", "eventos?select=*&%s&order=inicio.desc&limit=10000" % _filtro_eventos(disp)) if disp else []
    salida = io.StringIO()
    columnas = ["n_evento", "inicio", "fin", "duracion_s", "nivel", "rms_max", "pico_max", "modo_noche",
                "confirmado_ts", "origen", "escalado"]
    w = csv.writer(salida)
    w.writerow(columnas + ["lugar"])
    for f in filas:
        w.writerow([f.get(c) for c in columnas] + [ESTACION["nombre"]])
    nombre = "eventos_sismografo_%s.csv" % time.strftime("%Y-%m-%d")
    return Response("﻿" + salida.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=" + nombre})


# ------------------------------------------------------------------ comandos
COMANDOS = re.compile(r"^(CONFIRMAR|SILENCIAR|CALIBRAR|ARMAR|DESARMAR|ESTADO|NOCHE (SI|NO)|"
                      r"(LEVE|MODERADO|FUERTE|DURACION) \d+(\.\d+)?)$")


def publicar_comando(texto, espera=7.0):
    """Publica el comando como lo haria la app y espera la respuesta del ESP32 en cmd/respuesta.
    La propiedad origen=web (MQTT 5) le avisa al colector que la web ya lo registro."""
    resultado = {}
    listo = threading.Event()
    publicado = threading.Event()
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="web-" + secrets.token_hex(4),
                    protocol=mqtt.MQTTv5)

    def al_conectar(cliente, datos, banderas, codigo, propiedades=None):
        cliente.subscribe(RAIZ + "cmd/respuesta", qos=1)

    def al_suscribir(cliente, datos, mid, codigos, propiedades=None):
        props = Properties(PacketTypes.PUBLISH)
        props.UserProperty = [("origen", "web")]
        cliente.publish(RAIZ + "cmd/" + CLAVE_CMD, texto, qos=1, properties=props)
        publicado.set()

    def al_mensaje(cliente, datos, msg):
        resultado["texto"] = msg.payload.decode("utf-8", "replace")
        listo.set()

    c.on_connect, c.on_subscribe, c.on_message = al_conectar, al_suscribir, al_mensaje
    c.connect(BROKER, 1883, keepalive=20)
    c.loop_start()
    try:
        listo.wait(espera)
    finally:
        c.loop_stop()
        c.disconnect()
    if not publicado.is_set():
        return None, "No se pudo publicar en el broker."
    return resultado.get("texto"), None


@app.post("/api/comandos")
@requiere_sesion(api=True)
def api_comandos():
    texto = " ".join(str((request.get_json(silent=True) or {}).get("texto", "")).upper().replace(",", ".").split())
    if not COMANDOS.match(texto):
        return jsonify(error="Comando no reconocido: " + texto), 400
    if not CLAVE_CMD:
        return jsonify(error="Falta CLAVE_CMD en las variables de entorno."), 500
    respuesta, error = publicar_comando(texto)
    resultado = respuesta or error or "Sin respuesta en 7 s: el ESP32 no esta conectado."
    partes = texto.split()
    disp = id_dispositivo()
    try:
        db("POST", "comandos", [{"usuario_id": session["uid"], "dispositivo_id": disp, "origen": "web",
                                 "accion": partes[0], "parametros": {"texto": texto}, "resultado": resultado}],
           "return=minimal")
        if respuesta and respuesta.startswith("OK") and partes[0] in ("LEVE", "MODERADO", "FUERTE", "DURACION",
                                                                      "NOCHE", "ARMAR", "DESARMAR"):
            db("POST", "configuracion", [{"dispositivo_id": disp, "usuario_id": session["uid"],
                                          "valores": {"comando": texto, "respuesta": respuesta}}], "return=minimal")
    except ErrorSupabase as e:
        app.logger.warning("No se pudo registrar el comando: %s", e)
    return jsonify(comando=texto, respuesta=resultado, ok=bool(respuesta and respuesta.startswith("OK")))


if __name__ == "__main__":
    app.run(debug=True, port=5000)

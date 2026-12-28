"""
main.py
Sismografo con alerta: ESP32 y MPU-6050 en MicroPython.
Desarrollo de Software VIII (UTP), proyecto final: version para el montaje fisico.

Un temporizador lee el sensor a 100 Hz y arma ventanas de 0,5 s. Otro refresca
los LEDs. El sonido de la alarma no sale del ESP32: lo reproduce la PC. El programa principal atiende los eventos: ventanas
listas, el boton de confirmacion y los tiempos de las alarmas.
"""
from machine import I2C, Pin, Timer
import _thread
import gc
import time

import config
from sensor import MPU6050
from procesamiento import Filtro, Ventana, Detector, NIVELES, texto_aviso
from alarmas import GestorAlarmas, ALARMA, ENFRIAMIENTO, REPOSO, CONFIRMADA, DESARMADO, CALIBRANDO
from indicadores import Indicadores, Boton
from pantalla import Pantalla

T0 = time.ticks_ms()


def ahora_s():
    return time.ticks_diff(time.ticks_ms(), T0) / 1000


_consola = _thread.allocate_lock()     # el hilo de red tambien escribe en la consola


def log(texto):
    with _consola:
        print("%7.1f s  %s" % (ahora_s(), texto))


# ---------------------------------------------------------------
# 1. Configuracion y hardware
# ---------------------------------------------------------------
def abrir_bus():
    """Crea (o reinicia) el bus I2C. Si una lectura falla, el bus puede quedar
    trabado y no se recupera solo: por eso se vuelve a abrir antes de reintentar."""
    bus = I2C(0, scl=Pin(config.PIN_SCL), sda=Pin(config.PIN_SDA), freq=400000)
    time.sleep_ms(50)
    return bus


cfg = config.cargar()

# La red va primero y en su propio hilo: el radio Wi-Fi arranca antes de encender
# los LEDs y la OLED (evita el brownout) y se conecta mientras se calibra el sensor
try:
    from red import Red
    red = Red(log)
except Exception as e:          # sin red el sismografo igual mide y alarma
    red = None
    log("Red no disponible: %r" % (e,))

i2c = abrir_bus()
ind = Indicadores(config.PIN_LED_VERDE, config.PIN_LED_AMARILLO,
                  config.PIN_LED_ROJO)
boton = Boton(config.PIN_BOTON)
gestor = GestorAlarmas(cfg)
ind.aplicar(gestor.salidas(), 0)

pantalla = None
for intento in range(3):
    try:
        pantalla = Pantalla(i2c)
        pantalla.mensaje("CALIBRANDO", "no mover")
        break
    except OSError as e:
        pantalla = None
        log("OLED no disponible (intento %d de 3): %s" % (intento + 1, e))
        i2c = abrir_bus()

mpu = None
while mpu is None:
    try:
        mpu = MPU6050(i2c)
    except OSError as e:
        log("Error del sensor: %s. Reintento en 2 s" % e)
        time.sleep(2)
        i2c = abrir_bus()

# ---------------------------------------------------------------
# 2. Calibracion del reposo (el sensor debe estar quieto)
# ---------------------------------------------------------------
for intento in range(3):
    reposo, desv = mpu.calibrar(config.MUESTRAS_CAL, config.FS)
    if desv <= config.DESV_MAX_CAL:
        break
    log("Movimiento durante la calibracion (desv %.4f g): se repite" % desv)
log("Calibracion: reposo X %.3f  Y %.3f  Z %.3f g, desviacion %.4f g" % (
    reposo[0], reposo[1], reposo[2], desv))

filtro = Filtro(config.FS, config.FC_PASA_ALTOS, config.N_MEDIA)
ventana = Ventana(int(config.VENTANA * config.FS), cfg["umbral_leve"] * (1 - cfg["histeresis"]))
detector = Detector(cfg, config.VENTANA)
historial = []        # RMS de las ultimas 128 ventanas (64 s) para la OLED
eventos = []          # ultimos eventos terminados
listas = []           # ventanas completas esperando analisis (cola)
errores = [0, 0]      # lecturas fallidas: total y seguidas

for m in gestor.iniciar():
    log(m)


# ---------------------------------------------------------------
# 3. Temporizadores
# ---------------------------------------------------------------
parar = [False]       # Ctrl+C (o Stop en Thonny) que cayo dentro de un temporizador


def muestrear(t):
    try:
        try:
            ax, ay, az = mpu.leer_dinamica()
            errores[1] = 0
        except OSError:
            errores[0] += 1
            errores[1] += 1
            return
        v = ventana.agregar(filtro.procesar(ax, ay, az))
        if v is not None:
            listas.append(v)
    except KeyboardInterrupt:
        parar[0] = True   # la interrupcion se pierde aqui si no se avisa al bucle principal


def refrescar(t):
    try:
        ind.aplicar(gestor.salidas(), time.ticks_ms())
    except KeyboardInterrupt:
        parar[0] = True


t_muestreo = Timer(0)
t_indicadores = Timer(1)
t_muestreo.init(period=1000 // config.FS, mode=Timer.PERIODIC, callback=muestrear)
t_indicadores.init(period=50, mode=Timer.PERIODIC, callback=refrescar)


# ---------------------------------------------------------------
# 4. Atencion de cada ventana
# ---------------------------------------------------------------
def dibujar(v):
    if pantalla is None:
        return
    arriba = (("NOCHE " if gestor.noche else "NORMAL") + (" ARM" if gestor.armado else " DES") +
              "  " + (red.indicador() if red else "----"))
    if gestor.estado == ALARMA:
        estado = NIVELES[gestor.nivel] + (" ESC" if gestor.escalada else "")
    else:
        estado = gestor.estado
    if detector.estado != detector.QUIETO:
        linea2 = detector.descripcion()
    elif gestor.estado == ENFRIAMIENTO:
        linea2 = "Espera %d s" % max(0, gestor.t_enf - (ahora_s() - gestor.t_enfriamiento))
    elif eventos:
        linea2 = "Ultimo: " + NIVELES[eventos[-1]["nivel"]]
    else:
        linea2 = "Sin eventos"
    try:
        pantalla.dibujar(arriba, estado, "RMS %.4f g" % v["rms"], linea2,
                         historial, cfg["umbral_leve"])
    except OSError as e:
        log("Error en la OLED: %s" % e)


def atender_ventana(v):
    historial.append(v["rms"])
    if len(historial) > 128:
        historial.pop(0)
    mensajes = []
    for a in detector.evaluar(v):
        mensajes.append(texto_aviso(a))
        if a["tipo"] in ("inicio", "nivel", "fin"):
            mensajes += gestor.aviso(a, ahora_s())
            publicar_evento(a)
        if a["tipo"] == "fin":
            eventos.append(a)
            if len(eventos) > 20:
                eventos.pop(0)
    log("RMS %.4f  pico %.4f  ocup %3d%%  %-16s| %s" % (
        v["rms"], v["pico"], round(v["ocupacion"] * 100),
        detector.descripcion(), gestor.nombre()))
    for m in mensajes:
        log(">> " + m)
    publicar_lectura(v)
    dibujar(v)


# ---------------------------------------------------------------
# 5. Comunicacion: mensajes MQTT y comandos remotos
# ---------------------------------------------------------------
ESTADOS_JSON = {REPOSO: "reposo", ALARMA: "activa", CONFIRMADA: "confirmada",
                ENFRIAMIENTO: "enfriamiento", DESARMADO: "desarmado", CALIBRANDO: "calibrando"}
seq = [0]


def publicar_lectura(v):
    if red is None:
        return
    seq[0] += 1
    red.enviar("lecturas", {"seq": seq[0], "rms": round(v["rms"], 4), "pico": round(v["pico"], 4),
                            "ocup": round(v["ocupacion"], 2),
                            "onda": [round(x, 4) for x in v["onda"]]}, guardar=True)
    red.enviar("panel/rms", "%.4f" % v["rms"])


def publicar_evento(a):
    if red is None:
        return
    hora = red.hora()
    nivel = NIVELES[a["nivel"]]
    red.enviar("eventos", {"tipo": a["tipo"], "id": a["id"],
                           "inicio": None if hora is None else hora - int(detector.t - a["inicio"]),
                           "duracion": round(a["duracion"], 1), "rms_max": round(a["rms_max"], 4),
                           "pico_max": round(a["pico_max"], 4), "nivel": nivel.lower(),
                           "modo_noche": gestor.noche}, guardar=True)
    if a["tipo"] == "fin":
        red.enviar("panel/evento", "%s %.1f s %.4f g" % (nivel, a["duracion"], a["rms_max"]), retener=True)
    else:
        red.enviar("panel/evento", "%s en curso" % nivel, retener=True)


def publicar_alarma():
    """La laptop es el buzzer: reproduce el patron del campo sonido."""
    if red is None:
        return
    sonido = gestor.salidas()[3]
    activa = gestor.estado in (ALARMA, CONFIRMADA)
    confirmada = gestor.estado in (CONFIRMADA, ENFRIAMIENTO)
    red.enviar("alarma", {"estado": ESTADOS_JSON.get(gestor.estado, gestor.estado.lower()),
                          "nivel": NIVELES[gestor.nivel].lower() if gestor.nivel else None,
                          "escalada": gestor.escalada if activa else False,
                          "evento": detector.n_evento if activa else None,
                          "sonido": sonido,
                          "origen": (gestor.origen or None) if confirmada else None}, retener=True)
    red.enviar("panel/alarma", NIVELES[gestor.nivel] if gestor.estado == ALARMA else gestor.estado,
               retener=True)


def memoria_interna():
    try:
        import esp32
        return sum(r[2] for r in esp32.idf_heap_info(esp32.HEAP_DATA))
    except Exception:
        return None


def publicar_estado():
    gc.collect()
    libre = gc.mem_free()
    interna = memoria_interna()
    rssi = red.rssi()
    if int(ahora_s()) % 60 < 10:
        log("Memoria libre: Python %d KB, interna %s KB; red %s" % (
            libre // 1024, interna // 1024 if interna is not None else "?", red.indicador()))
    red.enviar("estado", {"uptime": int(ahora_s()), "mem_libre": libre, "mem_interna": interna,
                          "rssi": rssi,
                          "armado": gestor.armado, "modo_noche": gestor.noche,
                          "pendientes": red.n_pend, "errores_sensor": errores[0],
                          "red": red.ssid, "config": cfg}, retener=True)
    red.enviar("panel/estado", "%d s, %d KB, %s dBm" % (int(ahora_s()), libre // 1024,
                                                      rssi if rssi is not None else "--"), retener=True)


def aplicar_config():
    detector.configurar(cfg)
    ventana.umbral = cfg["umbral_leve"] * (1 - cfg["histeresis"])
    gestor.configurar(cfg)


def recalibrar():
    global filtro
    t_muestreo.deinit()
    anterior = list(mpu.offset)
    if pantalla is not None:
        try:
            pantalla.mensaje("CALIBRANDO", "no mover")
        except OSError:
            pass
    reposo, desv = mpu.calibrar(config.MUESTRAS_CAL, config.FS)
    if desv > config.DESV_MAX_CAL:
        mpu.offset = anterior
        respuesta = "ERROR hubo movimiento durante la calibracion (desv %.4f g)" % desv
    else:
        respuesta = "OK reposo X %.3f  Y %.3f  Z %.3f g" % (reposo[0], reposo[1], reposo[2])
    filtro = Filtro(config.FS, config.FC_PASA_ALTOS, config.N_MEDIA)
    ventana.reiniciar()
    while listas:
        listas.pop()
    t_muestreo.init(period=1000 // config.FS, mode=Timer.PERIODIC, callback=muestrear)
    return respuesta


PARAMETROS = {"LEVE": "umbral_leve", "MODERADO": "umbral_moderado", "FUERTE": "umbral_fuerte",
              "DURACION": "duracion_min"}


def ejecutar(texto):
    """Ejecuta un comando de texto de la app o la web y devuelve la respuesta (OK o ERROR)."""
    p = texto.upper().replace(",", ".").split()
    if not p:
        return "ERROR comando vacio"
    c = p[0]
    if c == "CONFIRMAR":
        m = gestor.confirmar("la app", ahora_s())
        for x in m[1:]:
            log(">> " + x)
        return ("OK " + m[0]) if m else "ERROR no hay alarma pendiente"
    if c == "SILENCIAR":
        return "OK sonido silenciado" if gestor.silenciar() else "ERROR no hay alarma sonando"
    if c in ("ARMAR", "DESARMAR"):
        si = c == "ARMAR"
        errores_cfg = config.actualizar(cfg, {"armado": si})
        if errores_cfg:
            return "ERROR " + "; ".join(errores_cfg)
        gestor.armar(si)
        return "OK " + ("armado" if si else "desarmado")
    if c == "NOCHE" and len(p) == 2 and p[1] in ("SI", "NO", "ON", "OFF", "1", "0"):
        si = p[1] in ("SI", "ON", "1")
        errores_cfg = config.actualizar(cfg, {"modo_noche": si})
        if errores_cfg:
            return "ERROR " + "; ".join(errores_cfg)
        aplicar_config()
        return "OK modo_noche=" + ("si" if si else "no")
    if c in PARAMETROS and len(p) == 2:
        try:
            valor = float(p[1])
        except ValueError:
            return "ERROR valor no numerico: " + p[1]
        errores_cfg = config.actualizar(cfg, {PARAMETROS[c]: valor})
        if errores_cfg:
            return "ERROR " + "; ".join(errores_cfg)
        aplicar_config()
        return "OK %s=%s" % (PARAMETROS[c], valor)
    if c == "ESTADO":
        publicar_estado()
        publicar_alarma()
        return "OK estado publicado"
    if c == "CALIBRAR":
        return recalibrar()
    return "ERROR comando desconocido: " + texto


# ---------------------------------------------------------------
# 6. Bucle principal: atiende los eventos sin detener el muestreo
# ---------------------------------------------------------------
ultima_revision = 0.0
ultimo_estado = -10.0
firma_alarma = None
try:
    while True:
        if parar[0]:
            raise KeyboardInterrupt
        try:
            if listas:
                atender_ventana(listas.pop(0))
            if boton.pulsado():
                mensajes = gestor.confirmar("el boton", ahora_s())
                for m in mensajes or ["Boton: no hay alarma pendiente"]:
                    log(">> " + m)
            t = ahora_s()
            if t - ultima_revision >= 0.25:
                ultima_revision = t
                for m in gestor.revisar(t):
                    log(">> " + m)
                if red is not None and t - ultimo_estado >= 10:
                    ultimo_estado = t
                    publicar_estado()
                if errores[1] >= 50:
                    errores[1] = 0
                    log("Sensor sin respuesta: se reinicia el bus y el sensor")
                    abrir_bus()
                    mpu.iniciar()
            if red is not None:
                for texto in red.comandos():
                    log(">> Comando recibido: " + texto)
                    respuesta = ejecutar(texto)
                    log(">> " + respuesta)
                    red.enviar("cmd/respuesta", respuesta)
                firma = (gestor.estado, gestor.nivel, gestor.escalada, gestor.silenciada,
                         gestor.noche, gestor.armado)
                if firma != firma_alarma:
                    firma_alarma = firma
                    publicar_alarma()
        except Exception as e:
            log("Error: %s" % e)        # el sismografo sigue funcionando
        time.sleep_ms(5)
finally:
    # al detener el programa se apagan los temporizadores y los LEDs
    t_muestreo.deinit()
    t_indicadores.deinit()
    ind.aplicar(("apagado", "apagado", "apagado", "silencio"), 0)
    if red:
        red.detener()
    log("Programa detenido")

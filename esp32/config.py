"""
config.py
Pines, constantes de diseno y parametros configurables del sismografo.
Los parametros configurables viven en config.json, para que el dashboard
pueda cambiarlos sin reprogramar el ESP32.
"""
import json

ARCHIVO = "config.json"

# ---------------------------------------------------------------
# Pines del ESP32 DevKit V1 (30 pines)
# ---------------------------------------------------------------
PIN_SDA = 21            # bus I2C compartido: MPU-6050 (0x68) y OLED (0x3C)
PIN_SCL = 22
PIN_LED_VERDE = 26      # en el montaje real el verde quedo en D26 y el amarillo en D27
PIN_LED_AMARILLO = 27
PIN_LED_ROJO = 25
PIN_BOTON = 14          # pull-up interna, interrupcion por flanco de bajada

# ---------------------------------------------------------------
# Constantes de diseno (no se cambian desde el dashboard)
# ---------------------------------------------------------------
FS = 100                # Hz, frecuencia de muestreo
VENTANA = 0.5           # s, ventana de analisis (50 muestras)
FC_PASA_ALTOS = 0.5     # Hz, corte del filtro que elimina la gravedad
N_MEDIA = 4             # muestras de la media movil contra el ruido
MUESTRAS_CAL = 200      # muestras para calibrar el reposo (2 s)
DESV_MAX_CAL = 0.01     # g; si se supera, hubo movimiento durante la calibracion

# ---------------------------------------------------------------
# Parametros configurables y sus limites
# ---------------------------------------------------------------
POR_DEFECTO = {
    "umbral_leve": 0.02,        # g RMS de la ventana
    "umbral_moderado": 0.05,    # g RMS
    "umbral_fuerte": 0.10,      # g RMS
    "histeresis": 0.20,         # el evento sigue hasta bajar del 80 % del umbral leve
    "ocupacion_min": 0.30,      # fraccion minima de la ventana sobre ese umbral
    "duracion_min": 2.0,        # s sostenidos para contar como evento
    "fin_evento": 1.0,          # s por debajo del umbral para cerrar el evento
    "enfriamiento": 30,         # s sin repetir una alarma de igual o menor nivel
    "escalamiento": 60,         # s sin confirmar antes de escalar la alarma
    "modo_noche": False,
    "armado": True,
}

LIMITES = {
    "umbral_leve": (0.005, 1.0),
    "umbral_moderado": (0.01, 1.5),
    "umbral_fuerte": (0.02, 2.0),
    "histeresis": (0.0, 0.5),
    "ocupacion_min": (0.0, 1.0),
    "duracion_min": (0.5, 10.0),
    "fin_evento": (0.5, 5.0),
    "enfriamiento": (0, 600),
    "escalamiento": (10, 600),
}


def validar(cfg):
    """Devuelve la lista de errores de una configuracion (vacia si es valida)."""
    errores = []
    for clave, (minimo, maximo) in LIMITES.items():
        valor = cfg.get(clave)
        if not isinstance(valor, (int, float)) or isinstance(valor, bool):
            errores.append(clave + ": debe ser un numero")
        elif not minimo <= valor <= maximo:
            errores.append("%s: fuera de rango (%s a %s)" % (clave, minimo, maximo))
    if not errores:
        if not cfg["umbral_leve"] < cfg["umbral_moderado"] < cfg["umbral_fuerte"]:
            errores.append("umbrales: deben cumplir leve < moderado < fuerte")
    for clave in ("modo_noche", "armado"):
        if not isinstance(cfg.get(clave), bool):
            errores.append(clave + ": debe ser verdadero o falso")
    return errores


def cargar():
    """Lee config.json y completa lo que falte con los valores por defecto."""
    cfg = dict(POR_DEFECTO)
    try:
        with open(ARCHIVO) as f:
            guardada = json.load(f)
        for clave in POR_DEFECTO:
            if clave in guardada:
                cfg[clave] = guardada[clave]
    except (OSError, ValueError) as e:
        print("config.json no disponible (%s): valores por defecto" % e)
        return dict(POR_DEFECTO)
    errores = validar(cfg)
    if errores:
        print("config.json invalido, se usan los valores por defecto:", errores)
        return dict(POR_DEFECTO)
    return cfg


def guardar(cfg):
    with open(ARCHIVO, "w") as f:
        json.dump(cfg, f)


def actualizar(cfg, cambios):
    """Aplica cambios (diccionario) si el resultado es valido. Devuelve la lista de errores."""
    nueva = dict(cfg)
    for clave, valor in cambios.items():
        if clave not in POR_DEFECTO:
            return ["parametro desconocido: " + str(clave)]
        nueva[clave] = valor
    errores = validar(nueva)
    if not errores:
        cfg.update(nueva)
        guardar(cfg)
    return errores

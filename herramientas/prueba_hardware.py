"""
prueba_hardware.py
Revisa el montaje fisico del sismografo antes de cargar el programa.
Abrir en Thonny y pulsar Run (F5): corre en la memoria del ESP32, no guarda nada en la placa.

Que mirar mientras corre:
  1. LED verde fijo: no tocar la mesa (se mide el MPU-6050 en reposo).
  2. Se encienden verde, amarillo y rojo, uno por uno.
  3. LED amarillo parpadeando 15 s: pulsar CONFIRMAR 3 veces, despacio.
Pines: LEDs D26 (verde), D27 (amarillo), D25 (rojo); boton D14 a GND; I2C SDA D21, SCL D22.
"""
from machine import I2C, Pin
import time
import struct

verde, amarillo, rojo = Pin(26, Pin.OUT), Pin(27, Pin.OUT), Pin(25, Pin.OUT)
for p in (verde, amarillo, rojo):
    p.value(0)
resumen = []


def resultado(parte, bien, detalle):
    resumen.append((parte, bien))
    print("%-10s %s  %s" % (parte, "OK   " if bien else "FALLA", detalle))


# 1. Bus I2C: pantalla en 0x3C y sensor en 0x68
i2c = I2C(0, scl=Pin(22), sda=Pin(21), freq=100000)
vistos = {0x68: 0, 0x3C: 0}
for _ in range(20):
    s = i2c.scan()
    for a in vistos:
        vistos[a] += a in s
    time.sleep_ms(20)
resultado("OLED", vistos[0x3C] == 20, "aparece en %d de 20 escaneos (0x3C)" % vistos[0x3C])

# 2. MPU-6050: identificador y 300 lecturas en reposo
verde.value(1)
buenas = errores = 0
suma, suma2 = [0.0] * 3, [0.0] * 3
quien = None
try:
    quien = i2c.readfrom_mem(0x68, 0x75, 1)[0]
    i2c.writeto_mem(0x68, 0x6B, b"\x00")          # despertar
    time.sleep_ms(100)
except OSError:
    pass
for _ in range(300):
    try:
        d = struct.unpack(">hhh", i2c.readfrom_mem(0x68, 0x3B, 6))
        for k in range(3):
            g = d[k] / 16384
            suma[k] += g
            suma2[k] += g * g
        buenas += 1
    except OSError:
        errores += 1
    time.sleep_ms(10)
verde.value(0)
if buenas:
    media = [v / buenas for v in suma]
    desv = [max(0, suma2[k] / buenas - media[k] ** 2) ** 0.5 for k in range(3)]
    total_g = (media[0] ** 2 + media[1] ** 2 + media[2] ** 2) ** 0.5   # 1 g en cualquier posicion
    resultado("MPU-6050", errores == 0 and 0.8 < total_g < 1.2,
              "%d lecturas, %d errores; gravedad %.3f g (debe ser cerca de 1; X %.2f Y %.2f Z %.2f); "
              "ruido %.4f g; id 0x%02x" % (buenas, errores, total_g, media[0], media[1], media[2],
                                          max(desv), quien if quien is not None else 0))
else:
    resultado("MPU-6050", False, "aparece en %d de 20 escaneos pero no responde a las lecturas: "
              "revisar soldadura de los pines y los cables VCC y GND" % vistos[0x68])

# 3. Pantalla
if vistos[0x3C]:
    try:
        import ssd1306
        o = ssd1306.SSD1306_I2C(128, 64, i2c)
        o.fill(0)
        o.text("PRUEBA HW", 28, 20)
        o.text("OLED OK", 36, 40)
        o.show()
        print("           la pantalla debe decir PRUEBA HW / OLED OK")
    except Exception as e:
        resultado("OLED", False, "no se pudo dibujar: %r" % e)

# 4. LEDs (hay que mirarlos)
for nombre, p in (("verde", verde), ("amarillo", amarillo), ("rojo", rojo)):
    print("           LED %s encendido" % nombre)
    p.value(1)
    time.sleep(2)
    p.value(0)

# 5. Boton CONFIRMAR
boton = Pin(14, Pin.IN, Pin.PULL_UP)
print("           PULSAR CONFIRMAR 3 VECES mientras parpadea el amarillo (15 s)")
pulsaciones, antes, i = 0, 1, 0
t0 = time.ticks_ms()
while time.ticks_diff(time.ticks_ms(), t0) < 15000:
    amarillo.value((i // 50) % 2)
    i += 1
    v = boton.value()
    if antes == 1 and v == 0:
        pulsaciones += 1
        time.sleep_ms(150)                          # ignora el rebote
    antes = v
    time.sleep_ms(5)
amarillo.value(0)
resultado("Boton", pulsaciones >= 1, "%d pulsaciones (en reposo lee %d, debe ser 1)" % (pulsaciones, boton.value()))

print("\nResumen: " + ", ".join("%s %s" % (p, "OK" if b else "FALLA") for p, b in resumen))
print("Los LEDs se revisan a ojo: tienen que haber encendido verde, amarillo y rojo.")

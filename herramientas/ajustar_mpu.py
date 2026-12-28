"""
ajustar_mpu.py
Ayuda a acomodar el MPU-6050 sin soldar: durante 90 s lee el sensor 10 veces por segundo
y avisa con los LEDs si hay contacto.
  LED verde  = el sensor responde
  LED rojo   = el sensor no responde (mover o apretar el modulo)
  LED amarillo parpadea una vez por segundo para indicar que el programa sigue corriendo.
Abrir en Thonny y pulsar Run (F5): corre en la memoria del ESP32, no guarda nada en la placa.
Cuando quede en verde, golpear suave la mesa: tiene que seguir en verde.
"""
from machine import I2C, Pin
import time
import struct

verde, amarillo, rojo = Pin(26, Pin.OUT), Pin(27, Pin.OUT), Pin(25, Pin.OUT)
i2c = I2C(0, scl=Pin(22), sda=Pin(21), freq=100000)
despierto = False
total_ok = total = 0
print("Acomoden el MPU-6050 hasta que el LED verde quede fijo (90 s)")
t_fin = time.ticks_add(time.ticks_ms(), 90000)
segundo = 0
while time.ticks_diff(t_fin, time.ticks_ms()) > 0:
    ok, z = 0, 0.0
    amarillo.value(1)
    for i in range(10):
        if i == 1:
            amarillo.value(0)
        try:
            if not despierto:
                i2c.writeto_mem(0x68, 0x6B, b"\x00")      # despertar el sensor
                despierto = True
            d = struct.unpack(">hhh", i2c.readfrom_mem(0x68, 0x3B, 6))
            z = d[2] / 16384
            ok += 1
            verde.value(1)
            rojo.value(0)
        except OSError:
            despierto = False
            verde.value(0)
            rojo.value(1)
        time.sleep_ms(100)
    segundo += 1
    total_ok += ok
    total += 10
    estado = "OK   " if ok == 10 else ("A MEDIAS" if ok else "FALLA")
    print("%3d s  %s  %2d/10 lecturas%s" % (segundo, estado, ok, ("  Z = %.2f g" % z) if ok else ""))
verde.value(0)
rojo.value(0)
amarillo.value(0)
print("Resumen: %d de %d lecturas buenas (%.0f %%)" % (total_ok, total, 100 * total_ok / total))
print("Para el sismografo hace falta 100 %, tambien al golpear la mesa.")

"""
sensor.py
Lectura del acelerometro MPU-6050 por I2C y calibracion del reposo.
"""
import math
import struct
import time

DIRECCION = 0x68
PWR_MGMT_1 = 0x6B
SMPLRT_DIV = 0x19
CONFIG = 0x1A
ACCEL_CONFIG = 0x1C
ACCEL_CONFIG2 = 0x1D          # solo MPU-6500 y compatibles
ACCEL_XOUT_H = 0x3B
WHO_AM_I = 0x75
LSB_POR_G = 16384.0          # rango de +-2 g


class MPU6050:
    def __init__(self, i2c, direccion=DIRECCION):
        self.i2c = i2c
        self.dir = direccion
        self._buf = bytearray(6)
        self.offset = [0.0, 0.0, 0.0]
        self.iniciar()

    def iniciar(self):
        quien = self.i2c.readfrom_mem(self.dir, WHO_AM_I, 1)[0]
        if quien not in (0x68, 0x70, 0x72):
            raise OSError("MPU-6050 no responde (WHO_AM_I = 0x%02x)" % quien)
        self.i2c.writeto_mem(self.dir, PWR_MGMT_1, b"\x01")    # despierta, reloj del giroscopio
        self.i2c.writeto_mem(self.dir, CONFIG, b"\x03")        # filtro interno de 44 Hz
        self.i2c.writeto_mem(self.dir, SMPLRT_DIV, b"\x09")    # 1 kHz / (1 + 9) = 100 Hz
        self.i2c.writeto_mem(self.dir, ACCEL_CONFIG, b"\x00")  # +-2 g
        if quien != 0x68:
            # MPU-6500 y compatibles (los GY-521 genericos lo traen): el filtro del
            # acelerometro va aparte, en ACCEL_CONFIG2; 0x03 = 44,8 Hz
            self.i2c.writeto_mem(self.dir, ACCEL_CONFIG2, b"\x03")
        self.modelo = quien

    def leer_g(self):
        """Aceleracion de los tres ejes en g (incluye la gravedad)."""
        self.i2c.readfrom_mem_into(self.dir, ACCEL_XOUT_H, self._buf)
        ax, ay, az = struct.unpack(">hhh", self._buf)
        return ax / LSB_POR_G, ay / LSB_POR_G, az / LSB_POR_G

    def leer_dinamica(self):
        """Aceleracion menos el reposo calibrado (gravedad y desvio del sensor)."""
        ax, ay, az = self.leer_g()
        o = self.offset
        return ax - o[0], ay - o[1], az - o[2]

    def calibrar(self, n, fs):
        """Promedia n lecturas en reposo. Devuelve el reposo y la mayor
        desviacion estandar de los ejes, que indica si hubo movimiento."""
        s = [0.0, 0.0, 0.0]
        s2 = [0.0, 0.0, 0.0]
        periodo = 1000 // fs
        for _ in range(n):
            a = self.leer_g()
            for k in range(3):
                s[k] += a[k]
                s2[k] += a[k] * a[k]
            time.sleep_ms(periodo)
        media = [s[k] / n for k in range(3)]
        desv = max(math.sqrt(max(0.0, s2[k] / n - media[k] ** 2)) for k in range(3))
        self.offset = media
        return media, desv

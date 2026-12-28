"""
pantalla.py
Pantalla OLED de 128x64 (SSD1306 o SSD1315) en el mismo bus I2C del sensor.
Muestra el modo, el estado, el RMS actual y un mini sismograma de los
ultimos 64 s (una columna por ventana de 0,5 s).
"""
import math
import ssd1306

ALTO_GRAFICA = 20
Y_GRAFICA = 63            # base de la grafica
ESCALA_MAX = 0.15         # g que llenan la grafica (escala de raiz cuadrada)


def _altura(rms):
    return min(ALTO_GRAFICA, int(ALTO_GRAFICA * math.sqrt(min(rms, ESCALA_MAX) / ESCALA_MAX) + 0.5))


class Pantalla:
    def __init__(self, i2c, direccion=0x3C):
        self.oled = ssd1306.SSD1306_I2C(128, 64, i2c, addr=direccion)

    def _centrado(self, texto, y, color=1):
        self.oled.text(texto, max(0, (128 - len(texto) * 8) // 2), y, color)

    def dibujar(self, arriba, estado, linea1, linea2, historial, umbral_leve):
        o = self.oled
        o.fill(0)
        o.text(arriba, 0, 0)
        o.fill_rect(0, 10, 128, 11, 1)                 # barra del estado
        self._centrado(estado, 12, 0)
        o.text(linea1, 0, 24)
        o.text(linea2, 0, 33)
        # mini sismograma: columnas del RMS por ventana, la mas reciente a la derecha
        x0 = 128 - len(historial)
        for i, rms in enumerate(historial):
            h = _altura(rms)
            if h:
                o.vline(x0 + i, Y_GRAFICA - h + 1, h, 1)
        y_umbral = Y_GRAFICA - _altura(umbral_leve) + 1
        for x in range(0, 128, 4):                     # umbral leve punteado
            o.pixel(x, y_umbral, 1)
        o.show()

    def mensaje(self, titulo, texto):
        o = self.oled
        o.fill(0)
        o.fill_rect(0, 10, 128, 11, 1)
        self._centrado(titulo, 12, 0)
        self._centrado(texto, 32)
        o.show()

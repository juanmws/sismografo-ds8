"""
indicadores.py
LEDs de severidad y boton de confirmacion.
El montaje no lleva buzzer: el sonido de la alarma lo reproduce la PC.
"""
from machine import Pin
import time

# (ms encendido, ms apagado) de cada patron
PATRONES = {
    "lento": (500, 500),
    "rapido": (125, 125),
}


def encendido(modo, ahora):
    if modo == "apagado":
        return 0
    if modo == "fijo":
        return 1
    on, off = PATRONES[modo]
    return 1 if ahora % (on + off) < on else 0


class Indicadores:
    def __init__(self, pin_verde, pin_amarillo, pin_rojo):
        self.leds = (Pin(pin_verde, Pin.OUT), Pin(pin_amarillo, Pin.OUT), Pin(pin_rojo, Pin.OUT))

    def aplicar(self, modos, ahora):
        """modos = (verde, amarillo, rojo, sonido), como los da GestorAlarmas.salidas().
        El sonido no se usa aqui: es el patron que reproduce la PC."""
        for led, modo in zip(self.leds, modos[:3]):
            led.value(encendido(modo, ahora))


class Boton:
    """Boton a GND con pull-up interna. La interrupcion anota el primer flanco de
    bajada mientras el boton esta armado: la pulsacion cuenta aunque sea un toque
    muy corto o el programa principal este ocupado dibujando la pantalla. Al
    atenderla, el boton se desarma y solo se vuelve a armar cuando el programa lo
    ve suelto durante SUELTO_MS sin flancos de por medio (la interrupcion puede
    llegar atrasada), asi los rebotes al soltar no cuentan como otra pulsacion."""

    SUELTO_MS = 100

    def __init__(self, pin, antirrebote_ms=300):
        self.pin = Pin(pin, Pin.IN, Pin.PULL_UP)
        self.antirrebote = antirrebote_ms
        self._pendiente = None               # momento de la pulsacion sin atender
        self._suelto_desde = None            # desde cuando se ve suelto sin flancos
        self._armado = self.pin.value() == 1
        self._ultima = time.ticks_add(time.ticks_ms(), -antirrebote_ms)
        self.pin.irq(trigger=Pin.IRQ_FALLING, handler=self._irq)

    def _irq(self, pin):
        self._suelto_desde = None
        if self._armado and self._pendiente is None:
            self._pendiente = time.ticks_ms()

    def pulsado(self):
        t = self._pendiente
        if t is not None:
            self._pendiente = None
            self._armado = False
            self._suelto_desde = None
            if time.ticks_diff(t, self._ultima) > self.antirrebote:
                self._ultima = t
                return True
            return False
        if not self._armado:
            ahora = time.ticks_ms()
            if self.pin.value() == 0:
                self._suelto_desde = None
            elif self._suelto_desde is None:
                self._suelto_desde = ahora
            elif time.ticks_diff(ahora, self._suelto_desde) >= Boton.SUELTO_MS:
                self._armado = True
        return False

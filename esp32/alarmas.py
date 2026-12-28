"""
alarmas.py
Maquina de estados de las alarmas: reposo, leve, moderado, fuerte, confirmada
y enfriamiento, con escalamiento y modo noche. No usa el modulo machine.
"""
from procesamiento import NIVELES

LEVE, MODERADO, FUERTE = 1, 2, 3

# Estados del gestor
CALIBRANDO = "CALIBRANDO"
DESARMADO = "DESARMADO"
REPOSO = "REPOSO"
ALARMA = "ALARMA"              # se muestra como LEVE, MODERADO o FUERTE
CONFIRMADA = "CONFIRMADA"
ENFRIAMIENTO = "ENFRIAMIENTO"


class GestorAlarmas:
    def __init__(self, cfg):
        self.configurar(cfg)
        self.estado = CALIBRANDO
        self.nivel = 0
        self.escalada = False
        self.silenciada = False
        self.evento_activo = False
        self.origen = ""
        self.t_alarma = 0.0
        self.t_enfriamiento = 0.0
        self.historial = []            # ultimas alarmas (diccionarios)

    def configurar(self, cfg):
        self.t_esc = cfg["escalamiento"]
        self.t_enf = cfg["enfriamiento"]
        self.noche = cfg["modo_noche"]
        self.armado = cfg["armado"]

    # ----------------------------------------------------------- consultas
    def nombre(self):
        if self.estado == ALARMA:
            return NIVELES[self.nivel] + (" ESCALADA" if self.escalada else "")
        return self.estado

    def salidas(self):
        """Modo de cada indicador: (verde, amarillo, rojo, sonido).
        LED: apagado, fijo, lento (1 Hz) o rapido (4 Hz).
        Sonido (lo reproduce la PC; el montaje no lleva buzzer): silencio,
        aviso (pitido cada 2 s), intermitente o continuo."""
        e, n = self.estado, self.nivel
        verde = amarillo = rojo = "apagado"
        sonido = "silencio"
        if e == CALIBRANDO:
            verde = amarillo = "fijo"
        elif e == DESARMADO:
            verde = "lento"
        elif e in (REPOSO, ENFRIAMIENTO):
            verde = "fijo"
        elif e in (ALARMA, CONFIRMADA):
            if n == LEVE:
                amarillo = "fijo"
            elif n == MODERADO:
                rojo = "fijo"
            else:
                rojo = "rapido" if e == ALARMA else "fijo"
            if e == ALARMA and not self.silenciada:
                if n == FUERTE or self.escalada:
                    sonido = "continuo"
                elif n == MODERADO:
                    sonido = "intermitente"
                else:
                    sonido = "aviso"
                if self.noche and n < FUERTE:
                    sonido = "silencio"      # en modo noche solo suena lo fuerte
        return verde, amarillo, rojo, sonido

    # ----------------------------------------------------------- eventos
    def iniciar(self):
        """Fin de la calibracion."""
        self.estado = REPOSO if self.armado else DESARMADO
        return ["Sistema " + ("armado" if self.armado else "desarmado") +
                (", modo noche" if self.noche else ", modo normal")]

    def aviso(self, a, t):
        """Recibe un aviso del detector ('inicio', 'nivel' o 'fin')."""
        tipo = a["tipo"]
        if tipo == "inicio":
            self.evento_activo = True
            return self._nivel_evento(a["nivel"], t)
        if tipo == "nivel":
            return self._nivel_evento(a["nivel"], t)
        if tipo == "fin":
            self.evento_activo = False
            if self.estado == CONFIRMADA:
                return self._enfriar(t)
        return []

    def _nivel_evento(self, n, t):
        e = self.estado
        if e == DESARMADO:
            return ["Evento registrado sin alarma (sistema desarmado)"]
        if e == REPOSO or (e == CONFIRMADA and n > self.nivel):
            return self._activar(n, t)
        if e == ENFRIAMIENTO:
            if n > self.nivel:
                return self._activar(n, t)
            return ["Evento registrado sin alarma (enfriamiento)"]
        if e == ALARMA and n > self.nivel:
            self.nivel = n
            self.silenciada = False
            return ["Alarma sube a " + NIVELES[n] + self._detalle()]
        return []

    def _activar(self, n, t):
        self.estado = ALARMA
        self.nivel = n
        self.escalada = False
        self.silenciada = False
        self.t_alarma = t
        return ["ALARMA " + NIVELES[n] + self._detalle()]

    def _detalle(self):
        v, a, r, b = self.salidas()
        luz = "LED amarillo" if a != "apagado" else "LED rojo " + r
        return " (%s, sonido %s en la PC)" % (luz, b)

    def confirmar(self, origen, t):
        if self.estado != ALARMA:
            return []
        self.estado = CONFIRMADA
        self.origen = origen
        self.historial.append({"nivel": NIVELES[self.nivel], "inicio": self.t_alarma,
                               "confirmada": t, "origen": origen,
                               "escalada": self.escalada})
        if len(self.historial) > 10:
            self.historial.pop(0)
        msgs = ["Alarma %s confirmada desde %s a los %.1f s" % (
            NIVELES[self.nivel], origen, t - self.t_alarma)]
        if not self.evento_activo:
            msgs += self._enfriar(t)
        return msgs

    def silenciar(self):
        if self.estado == ALARMA:
            self.silenciada = True
            return ["Sonido silenciado; la alarma sigue sin confirmar"]
        return []

    def _enfriar(self, t):
        self.estado = ENFRIAMIENTO
        self.t_enfriamiento = t
        return ["Enfriamiento de %d s" % self.t_enf]

    def revisar(self, t):
        """Se llama periodicamente: escalamiento y fin del enfriamiento."""
        if self.estado == ALARMA and not self.escalada and t - self.t_alarma >= self.t_esc:
            self.escalada = True
            return ["Alarma sin confirmar en %d s: ESCALADA" % self.t_esc]
        if self.estado == ENFRIAMIENTO and t - self.t_enfriamiento >= self.t_enf:
            self.estado = REPOSO
            self.nivel = 0
            return ["Fin del enfriamiento: reposo"]
        return []

    def armar(self, si):
        self.armado = si
        if not si:
            self.estado, self.nivel = DESARMADO, 0
            return ["Sistema desarmado"]
        if self.estado == DESARMADO:
            self.estado = REPOSO
        return ["Sistema armado"]

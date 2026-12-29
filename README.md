# Sismógrafo con alerta

Sistema que mide vibraciones con un ESP32, las clasifica por intensidad y activa una alarma. Los datos se consultan en una página web.

Proyecto final de Desarrollo de Software VIII, Universidad Tecnológica de Panamá, 2026.

Mide la vibración en el lugar donde está instalado. No calcula epicentros ni sustituye a un sistema oficial de alerta sísmica.

## Funcionamiento

1. El ESP32 lee el acelerómetro a 100 Hz y calcula la intensidad RMS cada 0,5 segundos.
2. Si la vibración se mantiene al menos 2 segundos, registra un evento.
3. La alarma se muestra en los LED y en la pantalla OLED, y suena en la computadora.
4. Los datos viajan por MQTT. Un colector los guarda en Supabase.
5. La página web muestra el sismograma en vivo, el historial y los controles.

Si se pierde la conexión, el ESP32 guarda datos pendientes y los envía al reconectarse.

| Nivel | Umbral inicial (g RMS) | Sonido |
|---|---|---|
| Leve | 0,02 | Aviso |
| Moderado | 0,05 | Intermitente |
| Fuerte | 0,10 | Continuo |

## Componentes

| Componente | Pines del ESP32 |
|---|---|
| Acelerómetro MPU-6050, I2C 0x68 | SDA 21, SCL 22 |
| Pantalla OLED SSD1306, I2C 0x3C | SDA 21, SCL 22 |
| LED verde, amarillo y rojo | 26, 27 y 25 |
| Botón de confirmación, conectado a GND | 14 |

## Estructura

```
esp32/          Programa en MicroPython
pc/             Colector, alarma sonora y utilidades
web/            Página web en Flask, lista para Vercel
supabase/       Esquema de la base de datos
herramientas/   Pruebas y registros
```

## Instalación

### Base de datos

Ejecutar `supabase/esquema.sql` en el SQL Editor de un proyecto de Supabase. Crear los usuarios de la página en Authentication y desactivar el registro público.

### ESP32

Con MicroPython instalado en la placa, crear `esp32/secretos.py`:

```python
REDES = [("NOMBRE_DE_LA_RED", "CONTRASENA")]
CLAVE_CMD = "TEXTO_ALEATORIO"
```

La red debe ser de 2,4 GHz. Copiar a la raíz de la placa todos los archivos `.py` de `esp32/` y `config.json`.

### Computadora

Crear `pc/.env`:

```
CLAVE_CMD=LA_MISMA_CLAVE_DEL_ESP32
SUPABASE_URL=https://PROYECTO.supabase.co
SUPABASE_SERVICE_KEY=CLAVE_SERVICE_ROLE
```

Iniciar el colector, que también reproduce la alarma:

```bash
cd pc
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python colector.py
```

La red debe permitir conexiones de salida al puerto 1883.

### Página web

Crear `web/.env`:

```
SUPABASE_URL=https://PROYECTO.supabase.co
SUPABASE_ANON_KEY=CLAVE_ANON
SECRET_KEY=TEXTO_ALEATORIO
CLAVE_CMD=LA_MISMA_CLAVE_DEL_ESP32
```

```bash
cd web
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
```

Abre en `http://localhost:5000`. En Vercel se definen las mismas variables de entorno.

## Comandos

Se envían desde la página web o con `pc/enviar_comando.py`:

```
CONFIRMAR  SILENCIAR  CALIBRAR  ARMAR  DESARMAR  ESTADO
NOCHE SI   NOCHE NO
LEVE 0.03  MODERADO 0.06  FUERTE 0.12  DURACION 2
```

## Pruebas

La lógica de detección se prueba en la computadora, sin la placa:

```bash
python3 herramientas/probar_logica.py
```

## Seguridad

- `secretos.py` y los archivos `.env` no se suben al repositorio.
- `SUPABASE_SERVICE_KEY` tiene acceso completo a la base y solo se usa en la computadora del colector.
- El proyecto usa el broker público `broker.hivemq.com`, sin contraseña ni cifrado. Cualquiera puede leer o publicar en sus tópicos, incluida la clave de comandos. Sirve para una demostración; para un uso real se necesita un broker privado con TLS y autenticación.
- Al reutilizar el proyecto, cambiar la raíz de los tópicos (`RAIZ`) en `esp32/red.py`, `pc/` y `web/app.py`.

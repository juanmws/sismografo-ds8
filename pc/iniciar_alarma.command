#!/bin/zsh
# Enciende la alarma de la laptop: el colector guarda los datos en Supabase y suena con las alarmas.
# Doble clic en Finder. Para apagarla: Ctrl + C en esta ventana, o cerrar la ventana.
cd "$(dirname "$0")"
if pgrep -f "colector.py" >/dev/null; then
    echo "La alarma de la laptop ya esta encendida (hay un colector corriendo)."
    echo "Si no se oye, sube el volumen de la Mac."
    exit 0
fi
if [ ! -x .venv/bin/python ]; then
    echo "Preparando las librerias (solo la primera vez)..."
    python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt || { echo "No se pudieron instalar las librerias."; exit 1; }
fi
echo "Alarma de la laptop encendida. Sube el volumen. Ctrl + C para apagarla."
exec .venv/bin/python -u colector.py

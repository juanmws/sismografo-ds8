// panel.js: sismograma en vivo, estado del sismografo, historial y controles.
(function () {
  "use strict";
  const VENTANA_S = 60;                 // segundos visibles en el sismograma
  const puntos = [];                    // {t: ms, v: g}
  let umbrales = { leve: 0.02, moderado: 0.05, fuerte: 0.10 };
  let nivelAlarma = "reposo";
  let ultimaLectura = 0;
  let realtimeOk = false;
  let sb = null;
  let eventosActuales = [];
  let mapa = null, marcadores = {};

  const $ = (id) => document.getElementById(id);
  const hora = (iso) => new Date(iso).toLocaleTimeString("es-PA", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const fecha = (iso) => new Date(iso).toLocaleString("es-PA", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const g = (x, d = 4) => (x === null || x === undefined ? "–" : Number(x).toFixed(d));

  async function api(ruta, opciones) {
    const r = await fetch(ruta, Object.assign({ headers: { "Content-Type": "application/json" } }, opciones));
    if (r.status === 401) { location.href = "/login"; throw new Error("sesion"); }
    return r.json();
  }

  // ------------------------------------------------------------ sismograma
  function agregarLectura(l) {
    const fin = new Date(l.ts).getTime();
    const onda = Array.isArray(l.onda) && l.onda.length ? l.onda : [l.rms];
    const paso = 500 / onda.length;
    onda.forEach((v, i) => puntos.push({ t: fin - 500 + (i + 1) * paso, v: Number(v) }));
    puntos.sort((a, b) => a.t - b.t);
    const limite = Date.now() - (VENTANA_S + 5) * 1000;
    while (puntos.length && puntos[0].t < limite) puntos.shift();
    if (!l.diferido) {
      ultimaLectura = Date.now();
      $("rms-actual").textContent = g(l.rms);
    }
  }

  const lienzo = $("traza");
  const ctx = lienzo.getContext("2d");
  const css = getComputedStyle(document.documentElement);
  const color = (n) => css.getPropertyValue(n).trim();

  function dibujar() {
    const dpr = window.devicePixelRatio || 1;
    const w = lienzo.clientWidth, h = lienzo.clientHeight;
    if (lienzo.width !== w * dpr || lienzo.height !== h * dpr) { lienzo.width = w * dpr; lienzo.height = h * dpr; }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    const ahora = Date.now(), x0 = ahora - VENTANA_S * 1000;
    const visibles = puntos.filter((p) => p.t >= x0);
    const maxV = Math.max(umbrales.fuerte * 1.35, ...visibles.map((p) => p.v * 1.1));
    const medio = h / 2, escala = (h / 2 - 14) / maxV;
    const X = (t) => ((t - x0) / (VENTANA_S * 1000)) * w;

    // cuadricula: una linea por segundo, mas marcada cada 10 s
    for (let s = Math.ceil(x0 / 1000); s * 1000 <= ahora; s++) {
      const x = Math.round(X(s * 1000)) + 0.5;
      ctx.strokeStyle = color("--cuadricula");
      ctx.globalAlpha = s % 10 === 0 ? 1 : 0.45;
      ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke();
    }
    ctx.globalAlpha = 1;
    ctx.strokeStyle = color("--cuadricula");
    ctx.beginPath(); ctx.moveTo(0, medio + 0.5); ctx.lineTo(w, medio + 0.5); ctx.stroke();

    // umbrales leve, moderado y fuerte (simetricos)
    const lineas = [["leve", "--ambar"], ["moderado", "--rojo"], ["fuerte", "--rojo"]];
    ctx.font = "600 12px Archivo, sans-serif";
    lineas.forEach(([nombre, c], i) => {
      const y = umbrales[nombre] * escala;
      if (y > h / 2) return;
      ctx.strokeStyle = color(c); ctx.fillStyle = color(c);
      ctx.setLineDash(i === 2 ? [] : [6, 5]); ctx.lineWidth = 1;
      [medio - y, medio + y].forEach((yy) => { ctx.beginPath(); ctx.moveTo(0, yy); ctx.lineTo(w, yy); ctx.stroke(); });
      ctx.setLineDash([]);
      ctx.fillText(nombre + " " + umbrales[nombre] + " g", w - 118, medio - y - 4);
    });

    // traza: la envolvente de la vibracion, como en el papel de un sismografo
    if (visibles.length > 1) {
      const tinta = nivelAlarma === "leve" ? color("--ambar") : (nivelAlarma === "moderado" || nivelAlarma === "fuerte") ? color("--rojo") : color("--tinta");
      ctx.fillStyle = tinta; ctx.globalAlpha = 0.18;
      ctx.beginPath();
      visibles.forEach((p, i) => (i ? ctx.lineTo(X(p.t), medio - p.v * escala) : ctx.moveTo(X(p.t), medio - p.v * escala)));
      for (let i = visibles.length - 1; i >= 0; i--) ctx.lineTo(X(visibles[i].t), medio + visibles[i].v * escala);
      ctx.closePath(); ctx.fill(); ctx.globalAlpha = 1;
      ctx.strokeStyle = tinta; ctx.lineWidth = 1.6; ctx.lineJoin = "round";
      [-1, 1].forEach((s) => {
        ctx.beginPath();
        visibles.forEach((p, i) => (i ? ctx.lineTo(X(p.t), medio + s * p.v * escala) : ctx.moveTo(X(p.t), medio + s * p.v * escala)));
        ctx.stroke();
      });
    }
    const atraso = (Date.now() - ultimaLectura) / 1000;
    $("vivo").textContent = !ultimaLectura ? "Esperando lecturas del ESP32…"
      : atraso < 5 ? "En vivo: " + (realtimeOk ? "llega cada medio segundo" : "consulta cada 2 s")
      : "Sin lecturas nuevas hace " + Math.round(atraso) + " s";
    requestAnimationFrame(dibujar);
  }

  // ------------------------------------------------------------ estado y alarma
  const NIVEL_TEXTO = { leve: "leve", moderado: "moderada", fuerte: "fuerte" };
  function pintarAlarma(a) {
    const franja = $("alarma");
    let nivel = "reposo", titulo = "Sin vibración", detalle = "El sismógrafo está armado y midiendo.";
    const acciones = $("alarma-acciones");
    acciones.hidden = true;
    if (a) {
      if (a.estado === "activa") {
        nivel = a.nivel || "leve";
        titulo = "Alarma " + (NIVEL_TEXTO[nivel] || nivel) + (a.escalada ? ": nadie la confirmó en 60 s" : "");
        detalle = a.sonido === "silencio" ? "El sonido está silenciado; la alarma sigue sin confirmar."
          : "La laptop suena (" + a.sonido + "). Confírmala aquí o con el botón del circuito.";
        acciones.hidden = false;
      } else if (a.estado === "confirmada") {
        nivel = "confirmada"; titulo = "Alarma " + (NIVEL_TEXTO[a.nivel] || "") + " confirmada";
        detalle = "Confirmada desde " + (a.origen || "el sismógrafo") + ". Sigue vibrando: se espera a que termine.";
      } else if (a.estado === "enfriamiento") {
        nivel = "enfriamiento"; titulo = "Enfriamiento";
        detalle = "Confirmada desde " + (a.origen || "el sismógrafo") + ". Durante 30 s solo suena un evento de mayor nivel.";
      } else if (a.estado === "desarmado") {
        nivel = "desarmado"; titulo = "Sistema desarmado"; detalle = "Registra los eventos, pero no hace sonar alarmas.";
      } else if (a.estado === "calibrando") {
        nivel = "calibrando"; titulo = "Calibrando"; detalle = "No muevas el sensor durante 2 segundos.";
      }
    }
    nivelAlarma = nivel;
    franja.dataset.nivel = nivel;
    $("alarma-titulo").textContent = titulo;
    $("alarma-detalle").textContent = detalle;
  }

  function duracion(s) {
    if (s === null || s === undefined) return "–";
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
    return h ? h + " h " + m + " min" : m ? m + " min " + (s % 60) + " s" : s + " s";
  }

  function pintarDispositivo(d) {
    if (!d) return;
    const e = d.estado || {};
    const reciente = d.ultima_conexion && (Date.now() - new Date(d.ultima_conexion).getTime()) < 30000;
    const conex = $("conexion");
    conex.dataset.estado = d.en_linea && reciente ? "en_linea" : "fuera";
    conex.textContent = d.en_linea && reciente ? "esp32-01 en línea" : "esp32-01 sin conexión";
    $("d-conexion").textContent = d.ultima_conexion ? fecha(d.ultima_conexion) : "–";
    $("d-uptime").textContent = duracion(e.uptime);
    $("d-memoria").textContent = e.mem_libre ? Math.round(e.mem_libre / 1024) + " KB" + (e.mem_interna ? ", interna " + Math.round(e.mem_interna / 1024) + " KB" : "") : "–";
    $("d-rssi").textContent = e.rssi ? e.rssi + " dBm" + (e.red ? " (" + e.red + ")" : "") : "–";
    $("d-modo").textContent = e.armado === undefined ? "–" : (e.modo_noche ? "Noche" : "Normal") + ", " + (e.armado ? "armado" : "desarmado");
    $("noche").checked = !!e.modo_noche;
    const c = e.config;
    if (c) {
      umbrales = { leve: c.umbral_leve, moderado: c.umbral_moderado, fuerte: c.umbral_fuerte };
      $("d-umbrales").textContent = c.umbral_leve + " / " + c.umbral_moderado + " / " + c.umbral_fuerte + " g, " + c.duracion_min + " s";
      const f = $("umbrales");
      [["LEVE", c.umbral_leve], ["MODERADO", c.umbral_moderado], ["FUERTE", c.umbral_fuerte], ["DURACION", c.duracion_min]]
        .forEach(([n, v]) => { if (document.activeElement !== f[n]) { f[n].value = v; f[n].dataset.actual = v; } });
    }
    pintarAlarma(d.alarma);
    pintarSismos();             // el marcador del mapa toma el color de la alarma
  }

  function pintarComandos(lista) {
    const ol = $("comandos");
    if (!lista || !lista.length) { ol.innerHTML = '<li class="vacio">Sin comandos todavía.</li>'; return; }
    ol.innerHTML = "";
    lista.forEach((c) => {
      const li = document.createElement("li");
      const quien = c.origen === "web" ? (c.perfiles && c.perfiles.nombre ? c.perfiles.nombre : "web") : "app del iPhone";
      li.innerHTML = "<b></b> <span class='quien'></span><br><span class='res'></span>";
      li.querySelector("b").textContent = (c.parametros && c.parametros.texto) || c.accion;
      li.querySelector(".quien").textContent = hora(c.ts) + ", " + quien;
      li.querySelector(".res").textContent = c.resultado || "esperando respuesta";
      ol.appendChild(li);
    });
  }

  async function cargarEstado() {
    const r = await api("/api/estado");
    iniciarMapa(r.estacion);
    pintarDispositivo(r.dispositivo);
    pintarSismos();
    $("rms-evento").textContent = r.ultimo_evento ? g(r.ultimo_evento.rms_max) + " g (" + (r.ultimo_evento.nivel || "") + ")" : "–";
    pintarComandos(r.comandos);
  }

  // ------------------------------------------------------------ historial
  function parametrosFiltro() {
    const f = new FormData($("filtros")); const p = new URLSearchParams();
    for (const [k, v] of f) if (v) p.set(k, v);
    return p.toString();
  }
  async function cargarEventos() {
    const q = parametrosFiltro();
    $("csv").href = "/api/eventos.csv" + (q ? "?" + q : "");
    const filas = await api("/api/eventos" + (q ? "?" + q : ""));
    eventosActuales = filas;
    pintarSismos();
    const tb = $("eventos");
    if (!filas.length) { tb.innerHTML = '<tr><td colspan="6" class="vacio">No hay eventos con estos filtros. Una vibración sostenida de 2 s o más aparece aquí.</td></tr>'; return; }
    tb.innerHTML = "";
    filas.forEach((e) => {
      const tr = document.createElement("tr");
      const conf = e.confirmado_ts ? "Desde " + (e.origen || "?") + (e.escalado ? ", escalada" : "") : (e.fin ? "Sin confirmar" : "En curso");
      [[fecha(e.inicio)], [e.nivel || "–", "nivel nivel-" + e.nivel], [e.duracion_s !== null ? Number(e.duracion_s).toFixed(1) + " s" : "–", "num"],
       [g(e.rms_max) + " g", "num"], [g(e.pico_max) + " g", "num"], [conf]].forEach(([t, clase]) => {
        const td = document.createElement("td");
        if (clase && clase.startsWith("nivel")) { const s = document.createElement("span"); s.className = clase; s.textContent = t; td.appendChild(s); }
        else { td.textContent = t; if (clase) td.className = clase; }
        tr.appendChild(td);
      });
      tb.appendChild(tr);
    });
  }
  $("filtros").addEventListener("submit", (ev) => { ev.preventDefault(); cargarEventos(); });

  // ------------------------------------------------------------ mapa: solo la vibracion local
  const esc = (t) => String(t === null || t === undefined ? "" : t).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const NOMBRE_NIVEL = { leve: "Leve", moderado: "Moderado", fuerte: "Fuerte" };

  function iniciarMapa(e) {
    if (mapa || !e) return;
    if (!window.L) { $("mapa").textContent = "No se pudo cargar el mapa."; return; }
    mapa = L.map("mapa", { scrollWheelZoom: false }).setView([e.lat, e.lon], 17);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    }).addTo(mapa);
    mapa.estacion = e;
    marcadores.estacion = L.marker([e.lat, e.lon], { icon: iconoEstacion(), title: "Sismógrafo" })
      .addTo(mapa).bindPopup(popupEstacion());
  }

  function iconoEstacion() {
    return L.divIcon({ className: "", iconSize: [34, 34], iconAnchor: [17, 17],
      html: '<div class="estacion estacion-' + nivelAlarma + '"><span></span></div>' });
  }

  function popupEstacion() {
    const e = mapa.estacion, ult = eventosActuales[0];
    return "<b>Sismógrafo esp32-01</b><br>" + esc(e.nombre) + "<br>" +
      (ult ? "Última vibración: " + esc(NOMBRE_NIVEL[ult.nivel] || ult.nivel) + ", " + esc(fecha(ult.inicio)) : "Sin vibraciones registradas.");
  }

  function pintarSismos() {
    if (mapa) {
      marcadores.estacion.setIcon(iconoEstacion());
      marcadores.estacion.setPopupContent(popupEstacion());
    }
    const ol = $("locales");
    const lista = eventosActuales.slice(0, 5);
    if (!lista.length) { ol.innerHTML = '<li class="vacio">Sin vibraciones registradas todavía.</li>'; return; }
    ol.innerHTML = "";
    lista.forEach((ev) => {
      const li = document.createElement("li");
      li.className = "local-" + ev.nivel;
      const b = document.createElement("b");
      b.textContent = (NOMBRE_NIVEL[ev.nivel] || ev.nivel) + ", " + (ev.duracion_s !== null ? Number(ev.duracion_s).toFixed(1) + " s" : "en curso") +
        ", RMS máx. " + g(ev.rms_max) + " g";
      const d = document.createElement("span"); d.className = "quien"; d.textContent = fecha(ev.inicio);
      li.append(b, d); ol.appendChild(li);
    });
  }

  // ------------------------------------------------------------ controles
  async function enviar(texto) {
    const res = $("respuesta");
    const botones = document.querySelectorAll("button[data-comando], #umbrales button, #noche");
    botones.forEach((b) => (b.disabled = true));
    res.className = "respuesta"; res.textContent = "Enviando " + texto + "…";
    try {
      const r = await api("/api/comandos", { method: "POST", body: JSON.stringify({ texto }) });
      res.textContent = r.error ? r.error : texto + ": " + r.respuesta;
      res.classList.add(r.ok ? "ok" : "mal");
      return !!r.ok;
    } catch (e) {
      res.textContent = "No se pudo enviar el comando. Revisa la conexión."; res.classList.add("mal");
      return false;
    } finally {
      botones.forEach((b) => (b.disabled = false));
      cargarEstado();
    }
  }
  document.querySelectorAll("button[data-comando]").forEach((b) => b.addEventListener("click", () => enviar(b.dataset.comando)));
  $("noche").addEventListener("change", (ev) => enviar(ev.target.checked ? "NOCHE SI" : "NOCHE NO"));
  $("umbrales").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = ev.target;
    for (const n of ["LEVE", "MODERADO", "FUERTE", "DURACION"]) {
      if (f[n].value && f[n].value !== f[n].dataset.actual) {
        if (!(await enviar(n + " " + f[n].value))) break;
      }
    }
  });

  // ------------------------------------------------------------ tiempo real
  async function conectarRealtime() {
    const s = await api("/api/sesion");
    if (!window.supabase) return;
    sb = window.supabase.createClient(s.url, s.anon, {
      global: { headers: { Authorization: "Bearer " + s.token } },
      auth: { persistSession: false, autoRefreshToken: false },
    });
    sb.realtime.setAuth(s.token);
    sb.channel("sismografo")
      .on("postgres_changes", { event: "INSERT", schema: "public", table: "lecturas" }, (p) => agregarLectura(p.new))
      .on("postgres_changes", { event: "UPDATE", schema: "public", table: "dispositivos" }, (p) => pintarDispositivo(p.new))
      .on("postgres_changes", { event: "*", schema: "public", table: "eventos" }, () => { cargarEventos(); cargarEstado(); })
      .on("postgres_changes", { event: "*", schema: "public", table: "comandos" }, () => cargarEstado())
      .subscribe((estado) => { realtimeOk = estado === "SUBSCRIBED"; });
    // el token de Supabase vence en 1 h: se renueva antes
    setInterval(async () => { const n = await api("/api/sesion"); sb.realtime.setAuth(n.token); }, 45 * 60 * 1000);
  }

  async function sondeo() {
    if (!realtimeOk) {
      const filas = await api("/api/lecturas?limite=6");
      const ultimo = puntos.length ? puntos[puntos.length - 1].t : 0;
      filas.forEach((l) => { if (new Date(l.ts).getTime() > ultimo) agregarLectura(l); });
    }
  }

  async function iniciar() {
    (await api("/api/lecturas?limite=120")).forEach(agregarLectura);
    await cargarEstado();
    await cargarEventos();
    requestAnimationFrame(dibujar);
    conectarRealtime().catch(() => { realtimeOk = false; });
    setInterval(sondeo, 2000);
    setInterval(cargarEstado, 15000);
  }
  iniciar();
})();

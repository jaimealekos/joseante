/*
 * Vista de joseante: solo pinta lo que le llega y llama a `Api`.
 * Sin dependencias. Python entrega con window.joseante.apply(events).
 * La forma de los `data` que el contrato deja abiertos la fija joseante/controller.py.
 */

"use strict";

const $ = (selector) => document.querySelector(selector);

const MB = 1e6;
const GB = 1e9;
const SUMMARY_MS = 500; // repintar como mucho dos veces por segundo
const SPARK_SAMPLE_MS = 2000;
const SPARK_SIZE = 16;
const SPARK_GLYPHS = "▁▂▃▄▅▆▇█";
const SPARK_FLOOR = 1 * MB; // suelo de la gráfica, para no agrandar el ruido
const COPIED_MS = 1500;
const COUNTDOWN_TICK_MS = 250; // la cifra cambia una vez por segundo; se mira cuatro veces para no saltarse ninguna
const LOG_MIN_LINES = 3; // líneas de contenido visibles en la bitácora
const LOG_PAGE_STEP = 5; // una página de la bitácora

/* Fases de jobevents.PHASE_* */
const PHASES = {
  pendiente: { glyph: "·", row: "is-waiting", css: "st-pending" },
  buscando: { spin: true, row: "is-active", css: "st-searching" },
  encontrada: { glyph: "◇", row: "is-waiting", css: "st-found" },
  conectando: { spin: true, row: "is-active", css: "st-connecting" },
  "en-cola": { label: "en cola", glyph: "○", row: "is-active", css: "st-queued" },
  bajando: { glyph: "↓", row: "is-active", css: "st-downloading" },
  convirtiendo: { spin: true, row: "is-active", css: "st-downloading" },
  etiquetando: { spin: true, row: "is-active", css: "st-tagging" },
  lista: { glyph: "✓", row: "is-done", css: "st-done" },
  fallida: { glyph: "✗", row: "", css: "st-failed" },
  dudosa: { glyph: "?", row: "", css: "st-doubtful" },
  saltada: { glyph: "-", row: "is-skipped", css: "st-skipped" },
  cancelada: { glyph: "-", row: "is-skipped", css: "st-skipped" },
};

/* En la tabla «YouTube Music» se abrevia para caber en su columna */
const SOURCE_SHORT = { soulseek: "Soulseek", ytmusic: "YT Music", youtube: "YouTube", soundcloud: "SoundCloud", bandcamp: "Bandcamp", manual: "Enlace" };

const URL_HINTS = {
  video: "Pega un enlace de YouTube o de cualquier web compatible con yt-dlp",
  audio: "Pega un enlace de audio, canción, álbum o playlist",
};

const LOG_CLASS = { info: "info", note: "note", ok: "ok", warn: "warn", error: "err", err: "err" };
const LOG_GLYPHS = { info: "·", note: "·", ok: "✓", warn: "!", err: "✗" };

const KEYS_IDLE = [["intro", "descargar"], ["alt+p", "pegar"], ["ctrl+1-2", "pestaña"], ["alt+h", "historial"]];
const KEYS_RUN = [["intro", "añadir a la cola"], ["alt+c", "cancelar"], ["ctrl+5", "transferencias"], ["ctrl+6", "bitácora"]];
const KEYS_QUEUE = [["supr", "quitar"], ["menú", "opciones"], ["↑↓", "moverse"]];
const KEYS_END_FOLDER = [["intro", "descargar otro"], ["alt+a", "abrir carpeta"], ["alt+h", "historial"], ["ctrl+1-2", "pestaña"]];
const KEYS_END_FILE = [["intro", "descargar otro"], ["alt+f", "abrir fichero"], ["alt+h", "historial"], ["ctrl+1-2", "pestaña"]];
const KEYS_DLG = [["intro", "aceptar"], ["esc", "cancelar"], ["tab", "control siguiente"]];

const KEY_TABLE = [
  ["ctrl+1 2", "Vídeo, Audio", "intro, alt+d", "descargar o añadir a la cola"],
  ["ctrl+3", "panel destino", "alt+c", "cancelar el trabajo y vaciar la cola"],
  ["ctrl+4", "panel cola", "alt+p", "pegar en la pestaña que le toque"],
  ["ctrl+5", "panel transferencias", "alt+e", "examinar carpeta"],
  ["ctrl+6", "panel bitácora", "alt+a", "abrir carpeta"],
  ["tab, mayús+tab", "control siguiente, anterior", "alt+r", "probar la cuenta de Soulseek"],
  ["← →", "pestaña anterior, siguiente", "alt+o", "plegar o desplegar las opciones"],
  ["↑ ↓ re/av pág", "desplazar el panel activo", "alt+b", "copiar la bitácora"],
  ["espacio", "marcar casilla, pulsar botón", "f1", "esta ayuda"],
  ["esc", "cerrar diálogo o cancelar", "alt+h", "historial de descargas"],
  ["intro (fila)", "abrir la pista terminada", "alt+f", "abrir el fichero del resultado"],
  ["", "", "alt+s", "sesiones: iniciar o cerrar"],
  ["supr (cola)", "quitar de la cola", "menú", "menú de la cola"],
];

const ALT_KEYS = { d: "#btn-go", c: "#btn-cancel", p: "#btn-paste", e: "#btn-browse", a: "#btn-open", f: "#btn-open-file", h: "#btn-history", s: "#btn-login", r: "#btn-test", b: "#btn-copy-log", o: "#toggle-options" };
const PANEL_KEYS = { 3: "#p-dest", 4: "#p-queue", 5: "#p-transfers", 6: "#p-log" };
const FOCUSABLE = "a[href], button:not(:disabled), input:not(:disabled), select:not(:disabled), [tabindex='0']";
const OWN_DIALOGS = ["dlg-keys", "dlg-history", "dlg-about"]; // los abre la vista, sin respuesta que mandar
const TABS = ["video", "audio"];

/* Control de la página -> clave de config.ini */
const TEXT_OPTIONS = { "#folder": "output_dir", "#welcome-folder": "output_dir", "#sl-user": "soulseek_user", "#sl-pass": "soulseek_password", "#subtitle-langs": "subtitle_langs", "#trim-from": "trim_from", "#trim-to": "trim_to" };
const SELECT_OPTIONS = { "#video-quality": "video_quality", "#mp3-bitrate": "mp3_bitrate", "#sl-quality": "soulseek_quality" };
const CHECK_OPTIONS = { "#subtitles": "subtitles", "#done-sound": "play_sound_when_done", "#done-notify": "notify_when_done", "#done-close": "close_when_done" };

const TEST_CLASS = { idle: "note", busy: "note", ok: "note--ok", error: "note--err" };

const view = {
  api: null,
  options: {},
  tab: "video",
  state: "idle",
  destOpen: false,
  link: null,
  inspectTimer: null,
  speedUntil: 0,
  speedTimer: null,
  cancelRequested: false, // pulsado «cancelar»; el trabajo aún se está parando
  elapsed: null,
  queueSize: 0,
  queueItems: [],
  queueActive: 0,
  queueMenuIndex: null,
  queueMenuByKey: false,
  history: [],
  job: null,
  rows: new Map(),
  total: 0,
  sources: new Map(),
  sourceRows: [],
  sessions: [],
  tools: { state: "installing", text: "instalando…" },
  activity: "",
  samples: [],
  sparkTimer: null,
  summaryTimer: null,
  summaryAt: 0,
  result: null,
  stages: {},
  stageNow: null,
  logItems: new Map(),
  logLimit: Infinity,
  logFollow: true,
  logLinesApplied: 0,
  splitDrag: null,
  rowMenuIndex: null,
  rowMenuGroup: null,
  rowMenuByKey: false,
  countdownTimer: null,
  localError: null,
  dialog: null,
  player: null,
};

/* Escena decorativa del ladrón */
const thief = {
  director: null,
  ctx: null,
  canvas: null,
  reduced: null,
  timer: null,
  lastKey: "",
  counters: { done: 0, failed: 0, sure: 0, warnings: 0 },
  /* La última pista que falló vuelve a buscar con otro candidato. */
  alternative: false,
  /* Momento en que una pista en cola de Soulseek pasó a otra fuente. */
  alternativeAt: -Infinity,
  /* Franja panorámica: ambiente, escena aparte de 160 x 48 y W lógico del lienzo. */
  ambient: null,
  scene: null,
  sceneCtx: null,
  width: 0,
};

/* Cuánto dura la señal `alternativeTaken` tras el cambio de fuente. */
const THIEF_ALTERNATIVE_MS = 3000;

/* La franja anima el ambiente aunque el ladrón descanse. */
const THIEF_FPS = 8;
/* Sprites del ladrón que cuentan como «corriendo» para el ratón del zócalo. */
const THIEF_MOVING = new Set(["andar", "puntillas", "correr", "correr_sin_gorro", "llevar_vinilo", "llevar_pila", "cojear"]);

/* ---------- Formato y DOM ---------- */

const decimal = (value, digits = 1) => value.toFixed(digits).replace(".", ",");
const pad2 = (value) => String(value).padStart(2, "0");
const clock = (seconds) => `${Math.floor(seconds / 60)}:${pad2(Math.floor(seconds % 60))}`;
const megabytes = (bytes) => `${decimal(bytes / MB)} MB`;
const bytesText = (bytes) => (bytes >= GB ? `${decimal(bytes / GB, 2)} GB` : `${Math.round(bytes / MB)} MB`);

function esc(text) {
  return String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

/* Solo escribe si cambia: el DOM de lo que no cambia sigue intacto */
function setText(element, text) {
  if (element.textContent !== text) element.textContent = text;
}

function setClass(element, name) {
  if (element.className !== name) element.className = name;
}

function setAttr(element, name, value) {
  if (element.getAttribute(name) !== value) element.setAttribute(name, value);
}

function setVar(element, name, value) {
  const text = String(value);
  if (element.style.getPropertyValue(name) !== text) element.style.setProperty(name, text);
}

function setHtml(element, html) {
  if (element.dataset.html !== html) {
    element.dataset.html = html;
    element.innerHTML = html;
  }
}

function plural(count, one, many) {
  return count === 1 ? one : many;
}

const MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];

/* ISO local (2026-12-04T11:47) -> «4 dic 11:47» */
function shortDate(iso) {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso ?? "");
  if (!match) return iso ?? "";
  return `${Number(match[3])} ${MONTHS[Number(match[2]) - 1]} ${match[4]}:${match[5]}`;
}

/* ISO local -> «4 dic» */
function shortDay(iso) {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso ?? "");
  if (!match) return iso ?? "";
  return `${Number(match[3])} ${MONTHS[Number(match[2]) - 1]}`;
}

function durationText(seconds) {
  if (!(seconds > 0)) return "";
  const total = Math.round(seconds);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  return hours > 0 ? `${hours}:${pad2(minutes)}:${pad2(rest)}` : `${minutes}:${pad2(rest)}`;
}

/* ---------- Llamadas a Python ---------- */

/* Python anota muchos de sus fallos en la bitácora: si llega el mismo texto, usa esta línea */
function showLocalError(text) {
  if ($("#log").lastElementChild?.dataset.text === text) return;
  applyLog({ time: timeNow(), source: "joseante", level: "error", text, repeat: 1 });
  view.localError = $("#log").lastElementChild;
}

/* Todos los métodos de Api devuelven JSON; un fallo es {error: texto} */
async function call(method, ...args) {
  const result = await view.api[method](...args);
  if (result?.error) showLocalError(result.error);
  return result ?? {};
}

function timeNow() {
  return new Date().toTimeString().slice(0, 8);
}

/* ---------- Filas de transferencias ---------- */

function formatName(item) {
  if (!item.ext) return "";
  if (item.ext === ".flac") return "FLAC";
  if (item.ext === ".mp3") return item.bitrate ? `MP3 ${item.bitrate}` : "MP3";
  return item.ext.replace(".", "").toUpperCase();
}

const joinParts = (parts) => parts.filter(Boolean).join(" · ");

function waitedText(item) {
  return item.wait_limit > 0 ? `${clock(item.waited)} de ${clock(item.wait_limit)}` : clock(item.waited);
}

function queuedText(item) {
  const place = item.place >= 0 ? `puesto ${item.place}` : "sin puesto";
  if (item.attempts <= 1) {
    const parts = ["único candidato", "esperando turno", place];
    if (item.wait_limit > 0) parts.push(waitedText(item));
    return joinParts(parts);
  }
  const next = item.attempt < item.attempts ? "otro usuario" : "otra fuente";
  const then = item.wait_limit > 0 ? `, luego ${next}` : "";
  return `${joinParts([item.user, place, waitedText(item)])}${then}`;
}

function downloadingText(item) {
  const amount = item.total > 0 ? `${decimal(item.bytes / MB)} de ${megabytes(item.total)}` : megabytes(item.bytes);
  const left = item.total > 0 && item.speed > 0 ? `queda ${clock((item.total - item.bytes) / item.speed)}` : "";
  return joinParts([amount, item.user, left]);
}

/* Lo que se escribe en «qué pasa»: solo campos de TrackUpdate */
function detailText(item, lastTotal) {
  switch (item.phase) {
    case "pendiente":
      return "espera su búsqueda";
    case "buscando":
      return "sin coincidencia segura todavía";
    case "encontrada":
      return item.source === "soulseek"
        ? joinParts([formatName(item), item.user, `candidato ${item.attempt} de ${item.attempts}`, "espera plaza"])
        : "coincidencia segura · espera su turno";
    case "conectando":
      return joinParts([item.user, `candidato ${item.attempt}/${item.attempts}`, "sin respuesta", waitedText(item)]);
    case "en-cola":
      return queuedText(item);
    case "bajando":
      return downloadingText(item);
    case "convirtiendo":
      return `ffmpeg a ${item.bitrate ? `${formatName(item)} kbps` : formatName(item) || "MP3"}`;
    case "etiquetando":
      return item.source === "soulseek" ? "etiquetas y portada, sin recodificar" : "etiquetas y portada";
    case "lista":
      return joinParts([formatName(item), item.source === "soulseek" && lastTotal > 0 ? megabytes(lastTotal) : "", item.user]);
    case "fallida":
      return item.error;
    case "dudosa":
      return `${item.error} · se revisa al final`;
    case "saltada":
      return "la saltaste en la revisión";
    case "cancelada":
      return "el trabajo se paró antes de acabarla";
    default:
      return "";
  }
}

/* En cola y conectando la barra mide paciencia, no datos: va en lila */
function barOf(item) {
  switch (item.phase) {
    case "bajando":
    case "convirtiendo":
      return { css: "meter", value: item.fraction };
    case "etiquetando":
      return { css: "meter meter--ok", value: 1 };
    case "lista":
      return { css: "meter meter--done", value: 1 };
    case "en-cola":
    case "conectando":
      return { css: "meter meter--queue", value: item.wait_limit > 0 ? Math.min(1, item.waited / item.wait_limit) : 0 };
    default:
      return null;
  }
}

function buildRow() {
  const tr = document.createElement("tr");
  tr.innerHTML = `<td class="num-cell"></td><td class="title"></td><td></td>`
    + `<td class="state"><span class="state__glyph" aria-hidden="true"></span><span></span></td>`
    + `<td class="bar"></td><td class="detail"></td><td class="speed" hidden></td>`;
  tr.tabIndex = 0;
  const [num, title, source, state, bar, detail, speed] = tr.children;
  return { tr, num, title, source, state, glyph: state.children[0], label: state.children[1], bar, detail, speed, meter: null, item: null, lastTotal: 0, srcHref: null, srcLabel: null, sourceLink: null };
}

function insertRow(index, row) {
  const body = $("#transfers");
  const next = [...view.rows.keys()].filter((key) => key > index).sort((a, b) => a - b)[0];
  body.insertBefore(row.tr, next === undefined ? null : view.rows.get(next).tr);
}

function paintBar(row, item) {
  const bar = barOf(item);
  if (!bar) {
    if (row.meter) row.meter.remove();
    row.meter = null;
    return;
  }
  if (!row.meter) {
    row.meter = document.createElement("span");
    row.bar.append(row.meter);
  }
  setClass(row.meter, bar.css);
  setVar(row.meter, "--v", bar.value);
}

function paintDetail(row, item) {
  const text = detailText(item, row.lastTotal);
  const showsSpeed = item.phase === "bajando";
  setText(row.detail, text);
  setAttr(row.detail, "title", text);
  if (row.detail.colSpan !== (showsSpeed ? 1 : 2)) row.detail.colSpan = showsSpeed ? 1 : 2;
  if (row.speed.hidden !== !showsSpeed) row.speed.hidden = !showsSpeed;
  setText(row.speed, showsSpeed ? `${decimal(item.speed / MB)} MB/s` : "");
}

/* La fuente web es un enlace; Soulseek y las filas sin URL quedan en texto plano */
function paintSource(row, item) {
  const label = SOURCE_SHORT[item.source] ?? "—";
  const href = item.source !== "soulseek" && /^https?:\/\//i.test(item.url ?? "") ? item.url : "";
  if (row.srcHref === href && row.srcLabel === label) return;
  row.srcHref = href;
  row.srcLabel = label;
  if (!href) {
    if (row.sourceLink) {
      row.sourceLink.remove();
      row.sourceLink = null;
    }
    setText(row.source, label);
    return;
  }
  if (!row.sourceLink) {
    row.source.textContent = "";
    row.sourceLink = document.createElement("a");
    row.sourceLink.className = "src-link";
    row.source.append(row.sourceLink);
  }
  setText(row.sourceLink, label);
  setAttr(row.sourceLink, "href", href);
  setAttr(row.sourceLink, "title", href);
}

/* Toca solo las celdas que cambian: el giro de `.spin` no vuelve a su primer glifo */
function paintRow(row) {
  const { item } = row;
  const meta = PHASES[item.phase] ?? PHASES.pendiente;
  setClass(row.tr, meta.row);
  setText(row.num, pad2(item.number));
  setText(row.title, item.title);
  setAttr(row.title, "title", item.title);
  paintSource(row, item);
  setClass(row.state, `state ${meta.css}`);
  setClass(row.glyph, meta.spin ? "state__glyph spin" : "state__glyph");
  setText(row.glyph, meta.spin ? "" : meta.glyph);
  setText(row.label, meta.label ?? item.phase);
  paintBar(row, item);
  paintDetail(row, item);
}

function applyTrack(item) {
  let row = view.rows.get(item.index);
  if (!row) {
    row = buildRow();
    row.tr.dataset.index = String(item.index);
    insertRow(item.index, row);
    view.rows.set(item.index, row);
  }
  if (item.total > 0) row.lastTotal = item.total;
  thiefTrack(row.item, item);
  row.item = item;
  paintRow(row);
  paintMapCell(item);
  updateSpeedColumn();
  scheduleSummary();
  if (view.rowMenuIndex === item.index
    && $("#row-menu").matches(":popover-open")
    && rowMenuGroup(item.index) !== view.rowMenuGroup) {
    $("#row-menu").hidePopover();
  }
}

/* La columna de velocidad solo existe mientras alguna fila baja o acaba de bajar */
function updateSpeedColumn() {
  clearTimeout(view.speedTimer);
  view.speedTimer = null;
  const downloading = [...view.rows.values()].some((row) => row.item?.phase === "bajando");
  if (downloading) view.speedUntil = performance.now() + 3000;
  const show = downloading || performance.now() < view.speedUntil;
  $("#transfers-table").classList.toggle("no-speed", !show);
  if (!show || downloading) return;
  view.speedTimer = setTimeout(updateSpeedColumn, Math.max(0, view.speedUntil - performance.now()) + 20);
}

/* ---------- Resumen de transferencias ---------- */

function paintMapCell(item) {
  const map = $("#sum-map");
  while (map.children.length <= item.index) map.append(document.createElement("i"));
  setClass(map.children[item.index], (PHASES[item.phase] ?? PHASES.pendiente).css);
}

function scheduleSummary() {
  if (view.summaryTimer !== null) return;
  const wait = Math.max(0, SUMMARY_MS - (performance.now() - view.summaryAt));
  view.summaryTimer = setTimeout(() => {
    view.summaryTimer = null;
    view.summaryAt = performance.now();
    paintSummary();
  }, wait);
}

/* Listas, en curso, en cola y fallidas por separado: una fallida nunca cuenta como terminada */
function countRows(items) {
  const by = (...phases) => items.filter((item) => phases.includes(item.phase)).length;
  return {
    done: by("lista"),
    active: by("buscando", "conectando", "bajando", "convirtiendo", "etiquetando"),
    queued: by("en-cola"),
    pending: by("pendiente", "encontrada") + Math.max(0, view.total - items.length),
    review: by("dudosa"),
    failed: by("fallida"),
    searching: by("buscando"),
    waiting: by("conectando", "en-cola"),
    working: by("bajando", "convirtiendo", "etiquetando"),
  };
}

/* Avance: (listas + fracción de las activas) / total */
function jobNumbers(rows) {
  let fractions = 0;
  let bytes = 0;
  let speed = 0;
  for (const { item, lastTotal } of rows) {
    if (item.phase === "lista") {
      fractions += 1;
      bytes += lastTotal;
    } else if (["bajando", "convirtiendo", "etiquetando"].includes(item.phase)) {
      fractions += item.fraction;
      bytes += item.phase === "bajando" ? item.bytes : lastTotal;
      speed += item.speed;
    }
  }
  const total = view.total || rows.length || 1;
  return { fraction: fractions / total, bytes, speed };
}

/* Solo hay cifra si todo lo que falta está bajando o procesándose, con tamaño conocido */
function remaining(rows, counts, speed) {
  if (counts.searching) return { left: "no se sabe", why: ", aún se busca" };
  if (!counts.working && speed === 0 && counts.waiting) return { left: "no se sabe", why: ", nadie envía aún" };
  if (counts.queued) return { left: "no se sabe", why: ", hay pistas en cola" };
  if (counts.pending || counts.waiting) return { left: "no se sabe", why: ", quedan pistas sin empezar" };
  const downloading = rows.filter(({ item }) => item.phase === "bajando");
  if (speed <= 0 || downloading.some(({ item }) => item.total <= 0)) return { left: "no se sabe", why: "" };
  const bytes = downloading.reduce((sum, { item }) => sum + item.total - item.bytes, 0);
  return { left: clock(bytes / speed), why: "" };
}

function sparkText() {
  const samples = view.samples.slice(-SPARK_SIZE);
  const padded = [...new Array(SPARK_SIZE - samples.length).fill(0), ...samples];
  const top = Math.max(SPARK_FLOOR, ...padded);
  const last = SPARK_GLYPHS.length - 1;
  return padded.map((value) => SPARK_GLYPHS[Math.round((value / top) * last)]).join("");
}

function paintCounts(counts) {
  setText($("#sum-done"), String(counts.done));
  setText($("#sum-done-t"), plural(counts.done, "lista", "listas"));
  setText($("#sum-active"), String(counts.active));
  setText($("#sum-queued"), String(counts.queued));
  setText($("#sum-pending"), String(counts.pending));
  setText($("#sum-pending-t"), plural(counts.pending, "pendiente", "pendientes"));
  $("#sum-review-box").hidden = !counts.review;
  setText($("#sum-review"), String(counts.review));
  $("#sum-failed-box").hidden = !counts.failed;
  setText($("#sum-failed"), String(counts.failed));
  setText($("#sum-failed-t"), plural(counts.failed, "fallida", "fallidas"));
}

function paintSummary() {
  if (!view.job || view.job.kind !== "music" || view.result) return;
  const rows = [...view.rows.values()];
  const counts = countRows(rows.map((row) => row.item));
  const numbers = jobNumbers(rows);
  const percent = `${Math.round(numbers.fraction * 100)}%`;
  paintCounts(counts);
  setVar($("#sum-meter"), "--v", numbers.fraction);
  setText($("#sum-percent"), percent);
  setText($("#st-progress"), percent);
  setText($("#sum-bytes"), megabytes(numbers.bytes));
  setText($("#sum-speed"), numbers.speed ? `${decimal(numbers.speed / MB)} MB/s` : "0 B/s");
  setText($("#sum-spark"), sparkText());
  const { left, why } = remaining(rows, counts, numbers.speed);
  setText($("#sum-left"), left);
  setText($("#sum-why"), why);
  paintLadder();
}

const LADDER_GLYPH = { done: "✓", now: "▸", none: "·", wait: "·", off: "–" };

function ladderStep(row, finished) {
  const update = view.sources.get(row.source);
  if (!row.enabled) return [row.label, "desmarcada", "off"];
  if (!update) return finished ? [row.label, "no hizo falta", "off"] : [row.label, "", "wait"];
  const count = `${update.found} de ${update.found + update.pending}`;
  if (update.state === "probando") return [row.label, `${count}, busca`, "now"];
  if (update.state === "desactivada") return [row.label, update.reason || "desmarcada", "off"];
  return [row.label, count, update.found > 0 ? "done" : "none"];
}

/* Las marcadas en el orden del usuario y al final las desmarcadas. Si ya no queda nada, las demás no hicieron falta */
function paintLadder() {
  const finished = [...view.sources.values()].some((u) => u.state === "terminada" && u.pending === 0);
  const rows = [...view.sourceRows.filter((row) => row.enabled), ...view.sourceRows.filter((row) => !row.enabled)];
  setHtml($("#sum-ladder"), rows.map((row) => {
    const [name, text, kind] = ladderStep(row, finished);
    return `<span class="ladder__step ladder__step--${kind}"><i aria-hidden="true">${LADDER_GLYPH[kind]}</i> ${esc(name)}${text ? ` ${esc(text)}` : ""}</span>`;
  }).join(""));
}

function sampleSpeed() {
  const rows = [...view.rows.values()];
  view.samples.push(jobNumbers(rows).speed);
  view.samples = view.samples.slice(-SPARK_SIZE);
  scheduleSummary();
}

/* ---------- Trabajo ---------- */

function resetWork() {
  $("#transfers").replaceChildren();
  $("#sum-map").replaceChildren();
  view.rows.clear();
  view.rowMenuIndex = null;
  view.sources.clear();
  view.samples = [];
  view.activity = "";
  view.result = null;
  view.stages = {};
  view.stageNow = null;
  $("#p-result").hidden = true;
  $("#p-video").hidden = true;
  $("#p-transfers").hidden = true;
  $("#summary").hidden = false;
  $(".transfers__wrap").style.marginBlockStart = "";
  $("#transfers-table").classList.remove("is-final");
  clearTimeout(view.speedTimer);
  view.speedTimer = null;
  view.speedUntil = 0;
  updateSpeedColumn();
  setText($("#st-progress"), "—");
  syncSplit();
}

function applyJob(job) {
  resetWork();
  thief.counters.done = 0;
  thief.counters.failed = 0;
  thief.counters.sure = 0;
  thief.counters.warnings = 0;
  thief.alternative = false;
  thief.alternativeAt = -Infinity;
  view.job = job;
  view.total = job.total ?? 0;
  if (job.kind === "video") {
    $("#p-video").hidden = false;
    setupVideo(job);
  } else {
    $("#p-transfers").hidden = false;
    setText($("#transfers-title"), job.title ?? "");
    setAttr($("#transfers-title"), "title", job.title ?? "");
    paintLadder();
    paintSummary();
  }
  syncSplit();
  paintHeader();
}

function applySource(update) {
  const before = view.sources.get(update.source);
  const found = Number(update.found) || 0;
  const previous = Number(before?.found) || 0;
  if (found > previous) thief.counters.sure += found - previous;
  view.sources.set(update.source, update);
  scheduleSummary();
}

/* ---------- Vídeo ---------- */

const VIDEO_STAGES = {
  download: { name: "bajar", busy: "bajando", data: "—" },
  convert: { name: "convertir", busy: "convirtiendo", data: "H.264" },
  mp3: { name: "convertir", busy: "convirtiendo", data: "ffmpeg a MP3" },
};

function buildStage(key) {
  const row = document.createElement("div");
  row.className = "stage stage--wait";
  row.innerHTML = `<span class="stage__name">${VIDEO_STAGES[key].name}</span><span><span class="meter" style="--n:24;--v:0"></span></span>`
    + `<span>—</span><span>${VIDEO_STAGES[key].data}</span><span>—</span><span>—</span><span class="st-pending">pendiente</span>`;
  const [, bar, percent, data, speed, time, state] = row.children;
  return { row, meter: bar.firstElementChild, percent, data, speed, time, state, startedAt: null };
}

function setupVideo(job) {
  const facts = [["título", `<span class="figure ellipsis">${esc(job.title ?? "")}</span>`, ""], ["enlace", esc(job.url || $("#url").value || "—"), "ellipsis"], ["guarda en", esc(view.options.output_dir ?? "—"), "ellipsis"]];
  $("#video-facts").innerHTML = facts.map(([label, value, css]) => `<dt>${label}</dt><dd class="${css}">${value}</dd>`).join("");
  setText($("#video-title"), "");
  const head = `<div class="stage stage--head"><span>etapa</span><span>avance</span><span></span><span>datos</span><span>velocidad</span><span>tiempo</span><span>estado</span></div>`;
  $("#video-stages").innerHTML = head;
  view.stages = { download: buildStage("download"), convert: buildStage("convert") };
  $("#video-stages").append(view.stages.download.row, view.stages.convert.row);
}

function finishStage(stage) {
  stage.row.className = "stage";
  stage.meter.className = "meter meter--done";
  setVar(stage.meter, "--v", 1);
  setText(stage.percent, "100%");
  setText(stage.speed, "—");
  setClass(stage.state, "st-done");
  setText(stage.state, "lista");
  const took = stage.startedAt === null || view.elapsed === null ? null : view.elapsed - stage.startedAt;
  setText(stage.time, took === null ? "—" : clock(took));
}

function paintStage(key, progress) {
  const info = VIDEO_STAGES[key];
  const isDownload = key === "download";
  const stage = view.stages[isDownload ? "download" : "convert"];
  if (!isDownload && view.stageNow === "download") finishStage(view.stages.download);
  if (stage.startedAt === null) stage.startedAt = view.elapsed;
  view.stageNow = isDownload ? "download" : "convert";
  stage.row.className = "stage";
  stage.meter.className = "meter";
  setVar(stage.meter, "--v", progress.fraction);
  setText(stage.percent, `${Math.round(progress.fraction * 100)}%`);
  setText(stage.data, isDownload && progress.bytes_done ? bytesText(progress.bytes_done) : info.data);
  const speed = progress.speed > 0 ? (isDownload ? `${decimal(progress.speed / MB)} MB/s` : `×${decimal(progress.speed)}`) : "—";
  setText(stage.speed, speed);
  setText(stage.time, progress.eta === null || progress.eta === undefined ? "—" : `queda ${clock(progress.eta)}`);
  setClass(stage.state, "st-downloading");
  setText(stage.state, info.busy);
  const position = isDownload ? "1/2" : "2/2";
  setText($("#st-progress"), `${position} · ${Math.round(progress.fraction * 100)}%`);
}

function applyProgress(progress) {
  view.activity = progress.label;
  if (view.job?.kind === "video" && VIDEO_STAGES[progress.stage]) paintStage(progress.stage, progress);
  paintHeader();
}

/* ---------- Resultado ---------- */

/* Cifras grandes de píxel: 5 x 8 celdas de 4 px */
const PIXELS = {
  0: ["01110", "10001", "10011", "10101", "11001", "10001", "01110", "00000"],
  1: ["00100", "01100", "00100", "00100", "00100", "00100", "01110", "00000"],
  2: ["01110", "10001", "00001", "00110", "01000", "10000", "11111", "00000"],
  3: ["11110", "00001", "00001", "01110", "00001", "00001", "11110", "00000"],
  4: ["00010", "00110", "01010", "10010", "11111", "00010", "00010", "00000"],
  5: ["11111", "10000", "11110", "00001", "00001", "10001", "01110", "00000"],
  6: ["00110", "01000", "10000", "11110", "10001", "10001", "01110", "00000"],
  7: ["11111", "00001", "00010", "00100", "01000", "01000", "01000", "00000"],
  8: ["01110", "10001", "10001", "01110", "10001", "10001", "01110", "00000"],
  9: ["01110", "10001", "10001", "01111", "00001", "00010", "01100", "00000"],
  "/": ["00001", "00010", "00010", "00100", "01000", "01000", "10000", "00000"],
};
const COLOR_OK = "#A8DE7C"; // --ok
const COLOR_PARTIAL = "#F2D06B"; // --warn
const COLOR_FAIL = "#F4816F"; // --err

function pixelText(text, color) {
  let x = 0;
  const rects = [];
  for (const ch of text) {
    PIXELS[ch].forEach((line, y) => [...line].forEach((bit, i) => {
      if (bit === "1") rects.push(`<rect x="${x + i * 4}" y="${y * 4}" width="4" height="4"/>`);
    }));
    x += 24;
  }
  return `<svg class="result__big" width="${x}" height="32" viewBox="0 0 ${x} 32" fill="${color}" shape-rendering="crispEdges" role="img" aria-label="${text.replace("/", " de ")}">${rects.join("")}</svg>`;
}

function missesHtml(failed) {
  const rows = failed.map((miss) => {
    const meta = PHASES[miss.phase] ?? PHASES.fallida;
    return `<div class="miss" role="row"><span class="dim">${pad2(miss.number)}</span><span class="ellipsis">${esc(miss.title)}</span><span class="${meta.css}">${meta.glyph} ${esc(miss.phase ?? "fallida")}</span><span>${esc(SOURCE_SHORT[miss.source] ?? "—")}</span><span class="ellipsis" title="${esc(miss.reason ?? "")}">${esc(miss.reason ?? "")}</span></div>`;
  }).join("");
  return `<div class="misses" role="table" aria-label="Pistas que no bajaron"><div class="miss miss--head" role="row"><span></span><span>no bajaron</span><span>estado</span><span>fuente</span><span>motivo</span></div>${rows}</div>`;
}

/* Lo que sigue al primer « · » es matiz: va apagado */
function factValue(text) {
  const cut = text.indexOf(" · ");
  return cut < 0 ? esc(text) : `${esc(text.slice(0, cut))} <span class="dim">${esc(text.slice(cut + 1))}</span>`;
}

/* El año del título no va en negrita */
function titleHtml(title) {
  const [, name, year] = /^(.*?)( \(\d{4}\))?$/.exec(title);
  return `<span class="figure">${esc(name)}</span>${year ? esc(year) : ""}`;
}

function factsHtml(summary, missing) {
  const fails = summary.failed.filter((m) => m.phase !== "saltada").length;
  const skipped = missing - fails;
  const counts = `<span class="st-done">${summary.done} ${plural(summary.done, "lista", "listas")}</span>`
    + (fails ? ` · <span class="st-failed">${fails} ${plural(fails, "fallida", "fallidas")}</span>` : "")
    + (skipped ? ` · <span class="dim">${skipped} ${plural(skipped, "saltada", "saltadas")}</span>` : "");
  const lines = [
    ["álbum", titleHtml(summary.title ?? "")],
    missing ? ["pistas", counts] : null,
    summary.format ? ["formato", factValue(summary.format)] : null,
    ["tiempo", clock(summary.elapsed)],
    summary.folder ? ["carpeta", esc(summary.folder)] : null,
  ];
  return lines.filter(Boolean).map(([label, value]) => `<dt>${label}</dt><dd>${value}</dd>`).join("");
}

const CODEC_NAMES = { h264: "H.264", hevc: "H.265", vp9: "VP9", av1: "AV1", aac: "AAC", opus: "Opus", mp3: "MP3", vorbis: "Vorbis", flac: "FLAC" };

function codecName(codec) {
  const name = String(codec ?? "").toLowerCase();
  return CODEC_NAMES[name] ?? name.toUpperCase();
}

function resolutionText(file) {
  if (!(file.width > 0) || !(file.height > 0)) return "";
  return `${file.width}×${file.height} · ${file.height}p`;
}

function shortResolution(file) {
  return file.height > 0 ? `${file.height}p` : "";
}

function mediaCodecs(file) {
  return [file.video_codec, file.audio_codec].filter(Boolean).map(codecName).join(" + ");
}

/* Ficha de un único fichero: solo los campos que traen dato */
function mediaFacts(summary) {
  const file = summary.files[0];
  const codecs = mediaCodecs(file);
  const lines = [
    ["título", titleHtml(summary.title ?? file.name ?? "")],
    resolutionText(file) ? ["resolución", factValue(resolutionText(file))] : null,
    codecs ? ["códec", esc(codecs)] : null,
    durationText(file.duration) ? ["duración", durationText(file.duration)] : null,
    file.size > 0 ? ["tamaño", megabytes(file.size)] : null,
    summary.folder ? ["carpeta", esc(summary.folder)] : null,
    ["tiempo", clock(summary.elapsed)],
  ];
  return lines.filter(Boolean).map(([label, value]) => `<dt>${label}</dt><dd>${value}</dd>`).join("");
}

function totalSize(files) {
  return files.reduce((sum, file) => sum + (Number(file.size) || 0), 0);
}

function fileRowHtml(file, index) {
  const size = file.size > 0 ? megabytes(file.size) : "—";
  return `<li class="result__file" tabindex="0" data-index="${index}" title="${esc(file.name)}">`
    + `<span class="result__file-name">${esc(file.name)}</span>`
    + `<span class="result__file-res">${esc(shortResolution(file) || "—")}</span>`
    + `<span class="result__file-time">${esc(durationText(file.duration) || "—")}</span>`
    + `<span class="result__file-size">${size}</span></li>`;
}

function multiFacts(summary) {
  const count = summary.files.length;
  const size = totalSize(summary.files);
  const lines = [
    ["ficheros", `${count} ${plural(count, "fichero", "ficheros")}`],
    size > 0 ? ["tamaño total", megabytes(size)] : null,
    summary.folder ? ["carpeta", esc(summary.folder)] : null,
    ["tiempo", clock(summary.elapsed)],
  ];
  return lines.filter(Boolean).map(([label, value]) => `<dt>${label}</dt><dd>${value}</dd>`).join("");
}

function actionButton(summary) {
  if (summary.action === "login") {
    const site = view.sessions.find((item) => item.key === summary.login);
    return site ? `<button class="btn" id="btn-login-result">Iniciar sesión en ${esc(site.label)}</button>` : "";
  }
  if (summary.action === "update") return `<button class="btn" id="btn-update-result">Actualizar yt-dlp y reintentar</button>`;
  if (summary.action === "retry") return `<button class="btn" id="btn-retry-result">Reintentar</button>`;
  return "";
}

function isFailureSummary(summary) {
  return summary.done === 0
    && Boolean(summary.text)
    && !summary.failed?.length
    && !summary.folder
    && ("action" in summary || "login" in summary);
}

function paintFailure(summary) {
  const button = actionButton(summary);
  const action = button ? `<p class="result__action">${button}</p>` : "";
  const hint = summary.hint ? `<p class="result__hint">${esc(summary.hint)}</p>` : "";
  const detail = summary.detail ? `<p class="result__detail" title="${esc(summary.detail)}">${esc(summary.detail)}</p>` : "";
  $("#result").innerHTML = `<div class="result"><div>`
    + `${pixelText(`${summary.done}/${summary.total}`, COLOR_FAIL)}`
    + `</div><div class="result__failure">`
    + `<p class="result__state result__state--failed">${esc(summary.text)}</p>`
    + hint + detail + action
    + `</div></div>`;
  $("#btn-login-result")?.addEventListener("click", () => call("login", summary.login));
  $("#btn-update-result")?.addEventListener("click", (event) => {
    event.currentTarget.disabled = true;
    call("update_tools");
  });
  $("#btn-retry-result")?.addEventListener("click", () => call("retry_failed"));
}

function paintMediaResult(summary) {
  const many = summary.files.length > 1;
  const facts = many ? multiFacts(summary) : mediaFacts(summary);
  const list = many
    ? `<ul class="result__files" aria-label="Ficheros bajados">${summary.files.map(fileRowHtml).join("")}</ul>`
    : "";
  $("#result").innerHTML = `<div class="result"><div>`
    + `${pixelText(`${summary.done}/${summary.total}`, COLOR_OK)}`
    + `<p class="result__state result__state--ok">✓ Terminado</p>`
    + `<p class="result__action"><button class="btn" id="btn-open-file">Abrir <span class="key">f</span>ichero</button>`
    + `<button class="btn" id="btn-open-result"><span class="key">A</span>brir carpeta</button></p>`
    + `</div><div class="result__data"><dl class="result__facts">${facts}</dl>${list}</div></div>`;
  $("#btn-open-file").addEventListener("click", () => call("open_result_file", 0));
  $("#btn-open-result").addEventListener("click", () => call("open_folder"));
  for (const row of document.querySelectorAll(".result__file")) {
    const open = () => call("open_result_file", Number(row.dataset.index));
    row.addEventListener("dblclick", open);
    row.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      open();
    });
  }
}

function paintMusicResult(summary) {
  const missing = summary.failed.length;
  const ok = missing === 0;
  const state = ok
    ? `<p class="result__state result__state--ok">✓ Terminado</p>`
    : `<p class="result__state result__state--partial">! Faltan ${missing} ${plural(missing, "pista", "pistas")}</p>`;
  $("#result").innerHTML = `<div class="result"><div>${pixelText(`${summary.done}/${summary.total}`, ok ? COLOR_OK : COLOR_PARTIAL)}${state}`
    + `<p class="result__action"><button class="btn" id="btn-open-result"><span class="key">A</span>brir carpeta</button></p></div>`
    + `<dl class="result__facts">${factsHtml(summary, missing)}</dl></div>${ok ? "" : missesHtml(summary.failed)}`;
  $("#btn-open-result").addEventListener("click", () => call("open_folder"));
}

function paintResult(summary) {
  if (isFailureSummary(summary)) paintFailure(summary);
  else if (summary.kind !== "music" && summary.files?.length) paintMediaResult(summary);
  else paintMusicResult(summary);
}

function applySummary(summary) {
  view.result = summary;
  clearTimeout(view.summaryTimer);
  view.summaryTimer = null;
  paintResult(summary);
  $("#p-result").hidden = false;
  $("#p-video").hidden = true;
  $("#summary").hidden = true;
  $(".transfers__wrap").style.marginBlockStart = "0";
  $("#transfers-table").classList.add("is-final");
  $("#p-transfers").hidden = view.rows.size === 0;
  syncSplit();
  setText($("#st-progress"), `${Math.round((summary.done / (summary.total || 1)) * 100)}%`);
  paintHeader();
  paintKeys(currentKeys());
}

/* ---------- Cabecera y estado ---------- */

function headerHtml() {
  switch (view.state) {
    case "running": {
      const detail = view.activity ? ` <span class="dim">· ${esc(view.activity)}</span>` : "";
      return `<span class="st-downloading">en curso</span>${detail}`;
    }
    case "finished": {
      const missing = view.result?.failed?.length ?? 0;
      return `<span class="${missing ? "st-doubtful" : "st-done"}">${esc(view.result?.text ?? "terminado")}</span>`;
    }
    case "failed":
      return `<span class="st-failed">falló</span>`;
    case "cancelled":
      return `<span class="st-doubtful">cancelado</span>`;
    default:
      return "en reposo";
  }
}

function paintHeader() {
  setHtml($("#st-state"), headerHtml());
}

/* Marca los valores de la cabecera que no caben: difuminado y texto entero en `title` */
function fitStats() {
  for (const dd of document.querySelectorAll(".stat dd")) {
    const clipped = dd.scrollWidth > dd.clientWidth;
    dd.classList.toggle("is-clipped", clipped);
    if (clipped) setAttr(dd, "title", dd.textContent);
    else dd.removeAttribute("title");
  }
}

function queueItemHtml(item, position, active) {
  const tabindex = position === active ? "0" : "-1";
  return `<li class="queue__item" tabindex="${tabindex}" data-index="${position}"><span class="queue__pos">${position + 1}</span>`
    + `<span class="queue__svc">${esc(item.label)}</span>`
    + `<span class="queue__url" title="${esc(item.url)}">${esc(item.url.replace(/^https?:\/\/(www\.)?/, ""))}</span></li>`;
}

function paintQueue(items) {
  view.queueSize = items.length;
  view.queueItems = items;
  view.queueActive = Math.min(view.queueActive, Math.max(0, items.length - 1));
  if ($("#queue-menu").matches(":popover-open")) $("#queue-menu").hidePopover();
  setHtml($("#queue"), items.map((item, index) => queueItemHtml(item, index, view.queueActive)).join(""));
  $("#p-queue").hidden = items.length === 0;
  $(".dock").classList.toggle("no-queue", items.length === 0);
  const text = items.length ? `${items.length} ${plural(items.length, "enlace", "enlaces")}` : "vacía";
  setText($("#queue-count"), text);
  setText($("#st-queue"), text);
}

function paintPrimary(running) {
  const go = $("#btn-go");
  const html = running ? "Añadir a la cola" : '<span class="key">D</span>escargar';
  if (go.innerHTML !== html) go.innerHTML = html;
  $("#btn-cancel").disabled = !running;
}

function paintKeys(keys) {
  setHtml($("#keys"), `<div class="keys__group">${keys.map(([k, t]) => `<span><kbd>${k}</kbd> ${t}</span>`).join("")}</div><span class="keys__right"><kbd>f1</kbd> atajos</span>`);
}

function currentKeys() {
  if (view.dialog || $("#dlg-history").open) return KEYS_DLG;
  if (document.activeElement?.closest?.("#queue")) return KEYS_QUEUE;
  if (view.state === "running") return KEYS_RUN;
  if (view.state === "idle") return KEYS_IDLE;
  return view.result?.files?.length ? KEYS_END_FILE : KEYS_END_FOLDER;
}

function setOptionsOpen(open) {
  $("#src-options").hidden = !open;
  $("#toggle-options").setAttribute("aria-expanded", open);
  setText($("#toggle-glyph"), open ? "▾" : "▸");
}

function toggleSparks(running) {
  if (running && view.sparkTimer === null) {
    view.sparkTimer = setInterval(sampleSpeed, SPARK_SAMPLE_MS);
  } else if (!running && view.sparkTimer !== null) {
    clearInterval(view.sparkTimer);
    view.sparkTimer = null;
  }
}

/* Con trabajo, las opciones se pliegan solas; alt+o las abre */
function applyState(event) {
  const running = event.state === "running";
  const busy = event.state !== "idle";
  if (busy && view.state !== event.state && (running || view.state === "idle")) setOptionsOpen(false);
  if (!busy && view.state !== "idle") setOptionsOpen(true);
  view.state = event.state;
  if (!running) view.cancelRequested = false;
  view.elapsed = busy ? event.elapsed ?? null : null; // en reposo no hay tiempo que contar
  document.body.dataset.job = running ? "running" : busy ? "done" : "idle";
  if (!running) view.destOpen = false;
  paintDestination();
  $("#src-side").hidden = !busy;
  paintPrimary(running);
  toggleSparks(running);
  setTab(event.tab);
  paintQueue(event.queue);
  setText($("#st-time"), view.elapsed === null ? "—" : clock(view.elapsed));
  paintHeader();
  paintKeys(currentKeys());
}

function setTab(tab) {
  view.tab = tab;
  document.body.dataset.tab = tab;
  for (const button of document.querySelectorAll(".tab")) {
    const on = button.dataset.tab === tab;
    button.setAttribute("aria-selected", on);
    button.tabIndex = on ? 0 : -1;
  }
  for (const panel of document.querySelectorAll("[data-panel]")) {
    panel.hidden = panel.dataset.panel !== tab;
  }
  $("#url").placeholder = URL_HINTS[tab];
  paintLink();
}

/* ---------- Bitácora ---------- */

function lineHeight() {
  return parseFloat(getComputedStyle($("#log")).lineHeight) || 24;
}

/* Final de la bitácora con una línea de holgura: media línea arriba aún cuenta como final */
function logAtEnd() {
  const scroller = $("#log-scroll");
  return scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - lineHeight();
}

/* Alto de un panel que no es su zona de desplazamiento: rellenos, resumen, márgenes */
function chromeOf(panel, scroller) {
  return Math.max(0, panel.getBoundingClientRect().height - scroller.clientHeight);
}

function tableHeadHeight() {
  return $("#transfers-table thead").getBoundingClientRect().height;
}

/*
 * Líneas enteras para la tabla y la bitácora juntas: se descuenta todo lo que no es
 * línea. El sobrante (menos de una línea) queda bajo la bitácora, en el color de fondo.
 */
function splitRoom() {
  const work = $("#work");
  const transfers = $("#p-transfers");
  const log = $("#p-log");
  let fixed = chromeOf(log, $("#log-scroll"));
  for (const child of work.children) {
    if (child.hidden || child === log || child.id === "split") continue;
    fixed += child === transfers
      ? chromeOf(transfers, $("#transfers-scroll")) + tableHeadHeight()
      : child.getBoundingClientRect().height;
  }
  return Math.floor((work.clientHeight - fixed) / lineHeight());
}

function maximumLogLines() {
  return Math.max(LOG_MIN_LINES, splitRoom() - LOG_MIN_LINES);
}

function setPanelLines(panel, scroller, lines, extra = 0) {
  const size = chromeOf(panel, scroller) + extra + lines * lineHeight();
  panel.style.flex = "0 0 auto";
  panel.style.minBlockSize = "0";
  panel.style.blockSize = `${size}px`;
}

/* El resultado cede primero: sus líneas enteras, dejando tres de tabla y tres de bitácora */
function capResult() {
  const result = $("#p-result");
  result.style.blockSize = "";
  if (result.hidden) return;
  const lh = lineHeight();
  const scroller = $("#result");
  const transfers = $("#p-transfers");
  let reserved = chromeOf($("#p-log"), $("#log-scroll")) + LOG_MIN_LINES * lh;
  if (!transfers.hidden) {
    reserved += chromeOf(transfers, $("#transfers-scroll")) + tableHeadHeight() + LOG_MIN_LINES * lh;
  }
  const chrome = chromeOf(result, scroller);
  const room = Math.floor(($("#work").clientHeight - reserved - chrome) / lh) * lh;
  const content = Math.min(scroller.scrollHeight, Math.max(LOG_MIN_LINES * lh, room));
  result.style.blockSize = `${chrome + content}px`;
}

/* Tamaño por defecto: el flex-basis de 6lh del CSS (5lh con la ventana baja) */
function defaultLogLines() {
  return window.matchMedia("(max-height: 859px)").matches ? 3 : 6;
}

function paintSplitAria() {
  const split = $("#split");
  setAttr(split, "aria-valuemin", String(Math.min(LOG_MIN_LINES, view.logLinesApplied)));
  setAttr(split, "aria-valuenow", String(view.logLinesApplied));
  setAttr(split, "aria-valuemax", String(maximumLogLines()));
}

function applyLogLines(value, follow = null) {
  capResult();
  const room = splitRoom();
  const log = $("#p-log");
  if ($("#p-transfers").hidden) {
    /* Sin tabla, si no caben las tres líneas, la bitácora cede antes de invadir los atajos */
    setPanelLines(log, $("#log-scroll"), Math.max(0, room));
  } else {
    const wanted = Math.max(Math.round(value), LOG_MIN_LINES);
    const max = Math.max(LOG_MIN_LINES, room - LOG_MIN_LINES);
    const lines = room < LOG_MIN_LINES * 2 ? Math.max(0, room - LOG_MIN_LINES) : Math.min(wanted, max);
    view.logLinesApplied = lines;
    paintSplitAria();
    setPanelLines($("#p-transfers"), $("#transfers-scroll"), Math.max(LOG_MIN_LINES, room - lines), tableHeadHeight());
    setPanelLines(log, $("#log-scroll"), lines);
  }
  if (follow ?? logAtEnd()) {
    const scroller = $("#log-scroll");
    scroller.scrollTop = scroller.scrollHeight;
    view.logFollow = true;
  }
}

/* 0 en config = tamaño por defecto; si no, el número de líneas guardado, recortado a lo que cabe */
function refreshLogLines() {
  const follow = view.logFollow || logAtEnd();
  const saved = Number(view.options.log_lines) || 0;
  applyLogLines(saved > 0 ? saved : defaultLogLines(), follow);
}

function syncSplit() {
  const visible = !$("#p-transfers").hidden;
  if (!visible) {
    const transfers = $("#p-transfers");
    transfers.style.flex = "";
    transfers.style.minBlockSize = "";
    transfers.style.blockSize = "";
  }
  $("#split").hidden = !visible;
  refreshLogLines();
}

function applyLog(entry) {
  const scroller = $("#log-scroll");
  const pinned = logAtEnd();
  let li = entry.id === undefined ? null : view.logItems.get(entry.id);
  if (!li && view.localError?.dataset.text === entry.text) {
    li = view.localError;
    view.logItems.set(entry.id, li);
  }
  if (!li) {
    li = document.createElement("li");
    li.innerHTML = `<span class="log__time"></span> <span class="log__src"></span> <span class="log__glyph" aria-hidden="true"></span> <span class="log__text"></span>`;
    $("#log").append(li);
    if (entry.id !== undefined) view.logItems.set(entry.id, li);
    if (entry.level === "warn") thief.counters.warnings += 1;
  }
  paintLogItem(li, entry);
  trimLog();
  if (pinned) {
    scroller.scrollTop = scroller.scrollHeight;
    view.logFollow = true;
  } else {
    view.logFollow = false;
  }
}

function trimLog() {
  const list = $("#log");
  while (list.children.length > view.logLimit) {
    const oldest = list.firstElementChild;
    view.logItems.delete(Number(oldest.dataset.id));
    oldest.remove();
  }
}

function paintLogItem(li, entry) {
  const level = LOG_CLASS[entry.level] ?? "info";
  const [time, source, glyph, text] = li.children;
  li.className = `log__item log__item--${level}`;
  li.dataset.text = entry.text;
  if (entry.id !== undefined) li.dataset.id = entry.id;
  setText(time, entry.time);
  setText(source, entry.source);
  setText(glyph, LOG_GLYPHS[level]);
  text.innerHTML = `${esc(entry.text)}${entry.repeat > 1 ? ` <span class="log__count">×${entry.repeat}</span>` : ""}`;
}

/* ---------- Opciones y fuentes ---------- */

function paintAudioFormat() {
  const mp3 = (view.options.audio_format ?? "mp3") === "mp3";
  $("#audio-mp3").checked = mp3;
  $("#audio-original").checked = !mp3;
}

function paintSubtitles() {
  const on = Boolean(view.options.subtitles);
  $("#subtitles").checked = on;
  $("#subtitle-langs").disabled = !on;
}

function paintDestination() {
  const running = view.state === "running";
  const compact = running && !view.destOpen;
  $("#dest-full").hidden = compact;
  $("#dest-compact").hidden = !compact;
  if (!compact) return;
  const marks = [];
  if ($("#done-sound").checked) marks.push("sonido");
  if ($("#done-close").checked) marks.push("cerrar");
  const tail = marks.length ? `al terminar: ${marks.join(", ")}` : "al terminar: nada";
  setText($("#dest-compact-text"), `guarda en ${view.options.output_dir ?? "—"} · ${tail}`);
}

/* ---------- Línea de detección ---------- */

const INSPECT_MS = 600;

function defaultScope(info) {
  if (info.has_list_param) return "one";
  if (info.is_list && info.count > 1) return info.list_kind === "post" ? "all" : "one";
  return "";
}

function linkNeedsScope(info) {
  return Boolean(info.has_list_param) || (info.is_list && info.count > 1);
}

function linkText(info) {
  const site = info.site || "enlace";
  if (info.music) return `${site} · álbum`;
  if (info.has_list_param) {
    return info.title ? `${site} · «${info.title}» · está en una playlist` : `${site} · está en una playlist`;
  }
  if (info.is_list && info.count > 1) {
    if (info.list_kind === "post") return `${site} · post con ${info.count} vídeos`;
    return info.title
      ? `${site} · playlist «${info.title}» · ${info.count} vídeos`
      : `${site} · playlist · ${info.count} vídeos`;
  }
  return info.title ? `${site} · «${info.title}»` : `${site} · vídeo`;
}

function scopeRadios(info, scope) {
  const options = info.has_list_param
    ? [["one", "solo este"], ["all", "la playlist entera"]]
    : [["one", "solo el primero"], ["all", `los ${info.count}`]];
  if (view.tab === "audio" && !info.has_list_param) options.push(["album", "como álbum"]);
  return options.map(([value, label]) => `<label class="check check--radio"><input type="radio" name="scope" value="${value}"${value === scope ? " checked" : ""}><span class="check__box" aria-hidden="true"></span>${esc(label)}</label>`).join("");
}

function paintSeen(seen) {
  const label = $("#detect-seen");
  label.hidden = !seen;
  if (!seen) {
    setText(label, "");
    label.removeAttribute("title");
    return;
  }
  setText(label, `· ya lo bajaste el ${shortDay(seen.date)}`);
  setAttr(label, "title", `${seen.title ?? ""} · ${seen.date}`);
}

function paintLink() {
  const url = $("#url").value.trim();
  const info = view.link;
  if (!url || !info || info.url !== url) {
    $("#detect-row").hidden = true;
    setHtml($("#detect-radios"), "");
    paintSeen(null);
    return;
  }
  $("#detect-row").hidden = false;
  const label = $("#detect-text");
  if (info.pending) {
    setClass(label, "detect__text note");
    setText(label, "analizando…");
    setHtml($("#detect-radios"), "");
    paintSeen(null);
    return;
  }
  if (info.error) {
    setClass(label, "detect__text note--warn");
    setText(label, `no se reconoce: ${info.error}`);
    setHtml($("#detect-radios"), "");
    paintSeen(null);
    return;
  }
  setClass(label, "detect__text");
  setText(label, linkText(info));
  paintSeen(info.seen);
  if (!linkNeedsScope(info)) {
    info.scope = "";
    setHtml($("#detect-radios"), "");
    return;
  }
  let scope = info.scope || defaultScope(info);
  if (view.tab !== "audio" && scope === "album") scope = defaultScope(info);
  info.scope = scope;
  setHtml($("#detect-radios"), scopeRadios(info, scope));
}

function paintSessions() {
  const active = view.sessions.filter((site) => site.active);
  setText($("#sessions-count"), active.length ? ` ✓${active.length}` : "");
  $("#sessions-list").innerHTML = view.sessions.map((site) => {
    const state = site.active ? `<span class="session__ok">✓ dentro</span>` : `<span class="dim">fuera</span>`;
    const action = site.active
      ? `<button class="btn" role="menuitem" data-logout="${esc(site.key)}">Cerrar sesión</button>`
      : `<button class="btn" role="menuitem" data-login="${esc(site.key)}">Iniciar sesión</button>`;
    return `<div class="sessions-menu__row"><span>${esc(site.label)}</span>${state}${action}</div>`;
  }).join("");
}

/* El menú de sesiones cuelga del botón de la barra de destino, siempre visible:
 * iniciar sesión no depende de la pestaña ni de que haya un trabajo. */
function toggleSessionsMenu() {
  const menu = $("#sessions-menu");
  if (menu.matches(":popover-open")) {
    menu.hidePopover();
    return;
  }
  const box = $("#btn-login").getBoundingClientRect();
  menu.showPopover();
  const width = menu.offsetWidth;
  menu.style.left = `${Math.max(4, Math.min(box.right - width, window.innerWidth - width - 4))}px`;
  menu.style.top = `${box.bottom + 2}px`;
  menu.querySelector("button")?.focus();
}

function applySessions(event) {
  view.sessions = event.sites ?? [];
  paintSessions();
}

function scheduleInspect() {
  clearTimeout(view.inspectTimer);
  view.link = null;
  const url = $("#url").value.trim();
  if (!url) {
    paintLink();
    return;
  }
  view.link = { url, pending: true };
  paintLink();
  view.inspectTimer = setTimeout(() => {
    view.inspectTimer = null;
    call("inspect", url);
  }, INSPECT_MS);
}

function applyLink(event) {
  const url = $("#url").value.trim();
  if (!url || event.url !== url) return;
  view.link = event.error ? { url, error: event.error } : { ...event, scope: defaultScope(event) };
  paintLink();
}

function currentScope() {
  const url = $("#url").value.trim();
  if (!view.link || view.link.url !== url || view.link.pending) return "";
  return view.link.scope || "";
}

function submitCurrent() {
  call("submit", $("#url").value, currentScope());
}

/* ---------- Historial ---------- */

const KIND_LABELS = { video: "vídeo", audio: "audio", music: "música" };

function historyRowHtml(entry) {
  const title = entry.title || entry.url;
  return `<div class="history__row" data-index="${entry.index}">`
    + `<span class="history__date">${esc(shortDate(entry.date))}</span>`
    + `<span class="history__title" title="${esc(title)}">${esc(title)}</span>`
    + `<span class="history__kind">${esc(KIND_LABELS[entry.kind] ?? entry.kind ?? "")}</span>`
    + `<button class="btn" data-open="${entry.index}"${entry.exists ? "" : " disabled"}>abrir</button>`
    + `<button class="btn" data-again="${entry.index}">volver a bajar</button>`
    + `</div>`;
}

function paintHistory() {
  $("#history-list").innerHTML = view.history.length
    ? view.history.map(historyRowHtml).join("")
    : `<p class="note">Aún no has bajado nada.</p>`;
}

async function openHistory() {
  const result = await call("history");
  view.history = result.entries ?? [];
  paintHistory();
  $("#dlg-history").showModal();
  paintKeys(KEYS_DLG);
}

function replayHistory(index) {
  const entry = view.history.find((item) => item.index === index);
  if (!entry) return;
  const tab = entry.kind === "audio" || entry.kind === "music" ? "audio" : "video";
  $("#url").value = entry.url;
  call("set_url", entry.url);
  scheduleInspect();
  if (view.tab !== tab) chooseTab(tab);
  $("#dlg-history").close();
  $("#btn-go").focus();
}

function onHistoryClick(event) {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.dataset.open !== undefined) call("open_history", Number(button.dataset.open));
  else if (button.dataset.again !== undefined) replayHistory(Number(button.dataset.again));
}

function sourceHtml(row, index, rows) {
  const name = esc(row.label);
  return `<li class="source ${row.enabled ? "" : "source--off"}" data-source="${esc(row.source)}">
    <span class="source__pos">${row.position ?? "–"}</span>
    <label class="check ${row.locked ? "check--locked" : ""}"><input type="checkbox" data-role="toggle" ${row.enabled ? "checked" : ""} ${row.locked ? "disabled" : ""}><span class="check__box" aria-hidden="true"></span>${name}</label>
    <button class="step" data-role="up" ${index === 0 ? "disabled" : ""} aria-label="Subir ${name}">▲</button>
    <button class="step" data-role="down" ${index === rows.length - 1 ? "disabled" : ""} aria-label="Bajar ${name}">▼</button>
  </li>`;
}

function applySources(event) {
  const list = $("#sources");
  const focused = document.activeElement?.closest?.("#sources [data-source]");
  const focusTarget = focused && { id: focused.dataset.source, role: document.activeElement.dataset.role };
  view.sourceRows = event.rows;
  list.innerHTML = event.rows.map(sourceHtml).join("");
  const notice = $("#sources-notice");
  setText(notice, event.notice);
  setClass(notice, event.notice_warn ? "note--warn" : "note");
  const warning = event.account_warning;
  const account = $("#sl-note");
  setText(account, warning || "Abrir esta cuenta en otro cliente de Soulseek (Nicotine+, SoulseekQt…) desconecta a joseante.");
  setClass(account, `account__wide ${warning ? "note--warn" : "note"}`);
  if (focusTarget) {
    list.querySelector(`[data-source="${focusTarget.id}"] [data-role="${focusTarget.role}"]`)?.focus();
  }
  paintLadder();
}

/* El orden y lo desmarcado los valida Python y vuelven con un evento `sources` */
function onSourcesEvent(event) {
  const role = event.target.dataset.role;
  const li = event.target.closest("[data-source]");
  if (!role || !li) return;
  const id = li.dataset.source;
  const order = view.sourceRows.map((row) => row.source);
  let off = view.sourceRows.filter((row) => !row.enabled).map((row) => row.source);
  if (role === "toggle") {
    off = event.target.checked ? off.filter((other) => other !== id) : [...off, id];
  } else {
    const from = order.indexOf(id);
    const to = from + (role === "up" ? -1 : 1);
    [order[from], order[to]] = [order[to], order[from]];
  }
  call("set_sources", order, off);
}

/* Cambia desde Python: se escribe en el control sin volver a llamar a set_option */
function applyOption(event) {
  const { key, value } = event;
  view.options[key] = value;
  const every = (table) => Object.keys(table).filter((selector) => table[selector] === key);
  const find = (table) => every(table)[0];
  const select = find(SELECT_OPTIONS);
  const check = find(CHECK_OPTIONS);
  const value2 = value ?? "";
  for (const selector of every(TEXT_OPTIONS)) $(selector).value = value2;
  if (select) $(select).value = value2;
  if (check) $(check).checked = Boolean(value);
  if (key === "audio_format") paintAudioFormat();
  if (key === "subtitles") paintSubtitles();
  if (key === "url") {
    $("#url").value = value ?? "";
    scheduleInspect();
  }
  if (key === "log_lines") refreshLogLines();
}

function setOption(key, value) {
  view.options[key] = value;
  if (key === "subtitles") paintSubtitles();
  if (key === "audio_format") paintAudioFormat();
  if (key === "output_dir") paintDestination();
  call("set_option", key, value);
}

function bindOptions() {
  for (const [selector, key] of Object.entries(TEXT_OPTIONS)) {
    $(selector).addEventListener("input", (event) => setOption(key, event.target.value));
    $(selector).addEventListener("blur", (event) => setOption(key, event.target.value));
  }
  for (const [selector, key] of Object.entries(SELECT_OPTIONS)) {
    $(selector).addEventListener("change", (event) => setOption(key, event.target.value));
  }
  for (const [selector, key] of Object.entries(CHECK_OPTIONS)) {
    $(selector).addEventListener("change", (event) => setOption(key, event.target.checked));
  }
  for (const selector of ["#audio-mp3", "#audio-original"]) {
    $(selector).addEventListener("change", (event) => {
      setOption("audio_format", event.target.value);
      paintAudioFormat();
    });
  }
  $("#detect-radios").addEventListener("change", (event) => {
    if (event.target.name === "scope" && view.link) view.link.scope = event.target.value;
  });
  $("#sources").addEventListener("change", onSourcesEvent);
  $("#sources").addEventListener("click", (event) => {
    if (event.target.matches?.(".step")) onSourcesEvent(event);
  });
}

/* Python dice si Probar se puede pulsar: con trabajo, sin cuenta o probando, no */
function applyTest(event) {
  const result = $("#test-result");
  setText(result, event.text);
  setClass(result, `grow ellipsis ${TEST_CLASS[event.state] ?? "note"}`);
  const button = $("#btn-test");
  button.disabled = !event.enabled;
  button.toggleAttribute("aria-busy", event.state === "busy");
}

/* ---------- Diálogos ---------- */

function showCover(prefix, cover) {
  const image = $(`#${prefix}-cover`);
  const empty = $(`#${prefix}-nocover`);
  image.hidden = !cover;
  empty.hidden = Boolean(cover);
  if (cover) image.src = cover;
  else image.removeAttribute("src");
}

function fillAlbum(data) {
  showCover("ca", data.cover);
  setText($("#ca-caption"), data.footer);
  $("#ca-artist").innerHTML = data.candidates
    .map((c) => `<option value="${esc(c.name)}">${esc(c.label)}</option>`).join("");
  $("#ca-artist").value = data.artist;
  $("#ca-album").value = data.album;
  $("#ca-year").value = data.year;
  $("#ca-warning").hidden = !data.warning;
  setText($("#ca-folder"), data.folder);
}

function fillPlaylist(data) {
  showCover("cp", data.cover);
  $("#cp-name").value = data.name;
  $("#cp-year").value = data.year;
  $("#cp-artist").value = data.artist;
  setText($("#cp-folder"), data.folder);
  $("#cp-warning-row").hidden = !data.warning;
  setText($("#cp-warning"), data.warning ? `! ${data.warning}` : "");
  setText($("#btn-cover"), data.choose_label);
}

function fillArtist(data) {
  const [intro, hint] = data.intro.split("\n");
  setText($("#artist-intro"), intro);
  setText($("#artist-hint"), hint ?? "");
  $("#artists").innerHTML = data.candidates.map((c, i) => `<label class="check check--radio"><input type="radio" name="artist" value="${esc(c.name)}" ${i === 0 ? "checked autofocus" : ""}><span class="check__box" aria-hidden="true"></span>${esc(c.label)}</label>`).join("");
  $("#artist-other-name").value = "";
  $("#artist-other").checked = false;
}

function stopCountdown() {
  clearInterval(view.countdownTimer);
  view.countdownTimer = null;
}

/* La cuenta se calcula con `opened_at` para que un diálogo restaurado siga su plazo real */
function startCountdown(data) {
  const seconds = Number(data.auto_seconds) || 0;
  const auto = $("#queue-auto");
  const countdown = $("#queue-countdown");
  stopCountdown();
  if (seconds <= 0) {
    auto.hidden = true;
    countdown.hidden = true;
    setText(auto, "");
    setText(countdown, "");
    return;
  }
  const received = Date.now();
  const deadline = (data.opened_at !== undefined ? data.opened_at * 1000 : received) + seconds * 1000;
  const tick = () => {
    const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
    setText(countdown, ` · ${clock(remaining)}`);
  };
  auto.hidden = false;
  countdown.hidden = false;
  setText(auto, `Sin respuesta en ${seconds} s, se usa la alternativa.`);
  tick();
  view.countdownTimer = setInterval(tick, COUNTDOWN_TICK_MS);
}

function fillQueue(data) {
  setText($("#queue-title"), data.header);
  setText($("#queue-wait"), data.wait_label);
  setText($("#queue-alternative-label"), data.alternative_label);
  $("#queuelist").innerHTML = `<li class="queuelist__item dim"><span></span><span>pista</span><span>usuario</span><span>en su cola</span><span>alternativa segura</span></li>`
    + data.tracks.map((t) => `<li class="queuelist__item"><span class="dim">${pad2(t.number)}</span><span>${esc(t.title)}</span><span>${esc(t.user)}</span><span class="st-queued">${esc(t.position)}</span><span>${esc(t.alternative)}</span></li>`).join("");
  startCountdown(data);
}

const REVIEW_REASON_CSS = { "dudosa": "st-doubtful", "no encontrada": "st-missing" };

/*
 * app.css da a .btn una caja de 44 px para una fila de 20. Aquí los botones van uno
 * sobre otro y la caja del de abajo taparía la mitad del de arriba al pulsar.
 */
const STACKED_BTN = 'style="padding-block:0;margin-block:0"';

function reviewOptions(item, id) {
  if (!item.matches.length) return `<span class="note">Sin candidatos.</span>`;
  const blank = item.selected === null ? `<option value="" selected></option>` : "";
  const off = item.skip ? "disabled" : "";
  const title = item.selected === null ? "" : item.matches[item.selected].label;
  return `<select class="select" id="${id}-opt" data-role="option" title="${esc(title)}" ${off}><button><selectedcontent></selectedcontent></button>${blank}${item.matches.map((m, i) => `<option value="${i}" ${i === item.selected ? "selected" : ""}>${esc(m.label)}</option>`).join("")}</select>`;
}

function reviewItemHtml(item) {
  const id = `rv-${item.index}`;
  const reasonCss = REVIEW_REASON_CSS[item.reason_label] ?? "st-failed";
  return `<div class="review__item ${item.skip ? "is-skipped" : ""}" data-index="${item.index}">
    <span class="review__num">${pad2(item.index)}</span>
    <p class="review__title"><b>${esc(item.title)}</b><span class="dim">${esc(joinParts([item.artist, item.duration]))}</span><span class="${reasonCss}">${esc(item.reason_label)}</span></p>
    <span class="review__act"><button class="btn btn--fixed" ${STACKED_BTN} data-role="original"></button></span>

    <label class="review__label" for="${id}-opt">opción</label>
    <span class="review__field">${reviewOptions(item, id)}</span>
    <span class="review__act"><button class="btn btn--fixed" ${STACKED_BTN} data-role="listen"></button></span>

    <label class="review__label" for="${id}-url">enlace</label>
    <span class="review__field"><input class="input" id="${id}-url" data-role="url" type="text" placeholder="${esc(item.link_hint)}" spellcheck="false"></span>
    <span class="review__act"><label class="check"><input type="checkbox" data-role="skip" ${item.skip ? "checked" : ""}><span class="check__box" aria-hidden="true"></span>Saltar</label></span>

    <p class="review__msg" data-role="message" hidden></p>
  </div>`;
}

function reviewNode(index) {
  return $(`#review [data-index="${index}"]`);
}

function chosenCandidate(node) {
  const select = node.querySelector('[data-role="option"]');
  return select && select.value !== "" ? Number(select.value) : null;
}

function isSkipped(node) {
  return node.querySelector('[data-role="skip"]').checked;
}

function linkOf(node) {
  return node.querySelector('[data-role="url"]').value.trim();
}

function playerFor(index, kinds) {
  const { player } = view;
  return player && player.track_index === index && kinds.includes(player.kind) ? player : null;
}

/* Error de esta fila, el del reproductor, la nota de la opción elegida o el mensaje de la pista */
function paintReviewMessage(item, node) {
  const error = view.dialog.data.errors?.find((e) => e.index === item.index)?.text;
  const player = playerFor(item.index, ["original", "choice", "link"])?.error;
  const note = item.matches[chosenCandidate(node)]?.note;
  const text = error || player || note || item.message;
  const message = node.querySelector('[data-role="message"]');
  message.hidden = !text;
  setText(message, text);
  setClass(message, `review__msg ${error || player || (text && text.startsWith("Último error")) ? "st-failed" : ""}`.trim());
}

function paintReviewButtons(item) {
  const node = reviewNode(item.index);
  const skipped = isSkipped(node);
  const original = node.querySelector('[data-role="original"]');
  const listen = node.querySelector('[data-role="listen"]');
  const match = item.matches[chosenCandidate(node)];
  original.disabled = !item.original_enabled;
  original.classList.toggle("btn--mute", !item.original_enabled);
  setText(original, playerFor(item.index, ["original"])?.label ?? item.original_label);
  listen.disabled = skipped || !(linkOf(node) || match?.listenable);
  setText(listen, playerFor(item.index, ["choice", "link"])?.label ?? match?.listen_label ?? item.listen_label);
  paintReviewMessage(item, node);
}

function paintReviewSum() {
  const nodes = [...document.querySelectorAll("#review .review__item")];
  const skipped = nodes.filter(isSkipped).length;
  setText($("#review-sum"), `${nodes.length - skipped} para descargar · ${skipped} ${plural(skipped, "saltada", "saltadas")}`);
}

function setRowSkipped(node, item, skipped) {
  node.querySelector('[data-role="skip"]').checked = skipped;
  node.classList.toggle("is-skipped", skipped);
  const select = node.querySelector('[data-role="option"]');
  if (select) select.disabled = skipped;
  paintReviewButtons(item);
  paintReviewSum();
}

function fillReview(data) {
  setText($("#review-count"), data.header);
  setText($("#review-note"), data.explanation);
  setText($("#review-skip-all"), data.skip_all_label);
  $("#review").innerHTML = data.items.map(reviewItemHtml).join("");
  $("#dlg-review [data-accept]").disabled = false;
  view.player = null;
  data.items.forEach(paintReviewButtons);
  paintReviewSum();
}

function reviewItemFor(node) {
  return view.dialog.data.items.find((item) => item.index === Number(node.dataset.index));
}

/* Pulsar otra vez lo que suena lo para: eso lo decide Python */
function onReviewClick(event) {
  const role = event.target.dataset?.role;
  const node = event.target.closest?.(".review__item");
  if (!node || (role !== "original" && role !== "listen")) return;
  const index = Number(node.dataset.index);
  if (role === "original") call("play", "original", index, null);
  else if (linkOf(node)) call("play", "link", index, linkOf(node));
  else call("play", "choice", index, chosenCandidate(node));
}

function onReviewChange(event) {
  const node = event.target.closest?.(".review__item");
  if (!node) return;
  const item = reviewItemFor(node);
  const role = event.target.dataset.role;
  if (role === "skip") setRowSkipped(node, item, event.target.checked);
  if (role === "url" && event.target.value && isSkipped(node)) setRowSkipped(node, item, false);
  if (role === "option") event.target.title = event.target.selectedOptions[0]?.textContent ?? "";
  if (role === "option" && playerFor(item.index, ["choice"])) call("stop_player");
  paintReviewButtons(item);
}

const TOOLS_CLASS = { installing: "note", ready: "note--ok", error: "note--err" };

function paintTools(tools) {
  const state = tools?.state ?? "installing";
  view.tools = { state, text: tools?.text ?? "" };
  const node = $("#welcome-tools");
  node.dataset.state = state;
  setClass(node, TOOLS_CLASS[state] ?? "note");
  setText(node, view.tools.text);
}

function applyTools(event) {
  paintTools(event);
}

function fillWelcome(data) {
  $("#welcome-folder").value = data.output_dir ?? "";
  paintTools(data.tools);
  setText($("#welcome-encoder"), data.encoder ?? "");
  $("#welcome-code").value = data.bookmarklet ?? "";
  setText($("#welcome-instructions"), data.instructions ?? "");
  setText($("#welcome-session-note"), data.session_note ?? "");
}

function albumValue() {
  return { artist: $("#ca-artist").value, album: $("#ca-album").value, year: $("#ca-year").value };
}

function playlistValue() {
  return { name: $("#cp-name").value, year: $("#cp-year").value, artist: $("#cp-artist").value };
}

function artistValue() {
  const chosen = $('#dlg-artist input[name="artist"]:checked');
  return chosen && chosen.id !== "artist-other" ? chosen.value : $("#artist-other-name").value;
}

function reviewValue() {
  return [...document.querySelectorAll("#review .review__item")].map((node) => ({
    index: Number(node.dataset.index),
    candidate: chosenCandidate(node),
    link: linkOf(node),
    skip: isSkipped(node),
  }));
}

/*
 * accept y cancel dan lo que se responde. Quien valida y cierra es Python: un campo mal
 * vuelve como dialog_update {error, field}; lo aceptado, como dialog_close.
 */
const DIALOGS = {
  welcome: { element: "#dlg-welcome", fill: fillWelcome, accept: () => ({ output_dir: $("#welcome-folder").value }), cancel: () => null, error: "#welcome-error", fields: { output_dir: "#welcome-folder" } },
  artist: { element: "#dlg-artist", fill: fillArtist, accept: artistValue, cancel: () => null, error: "#artist-error", fields: { artist: "#artist-other-name" } },
  album: { element: "#dlg-album", fill: fillAlbum, accept: albumValue, cancel: () => null, error: "#ca-error", fields: { artist: "#ca-artist", album: "#ca-album", year: "#ca-year" } },
  playlist: { element: "#dlg-playlist", fill: fillPlaylist, accept: playlistValue, cancel: () => null, error: "#cp-error", fields: { name: "#cp-name", year: "#cp-year", artist: "#cp-artist" } },
  review: { element: "#dlg-review", fill: fillReview, accept: reviewValue, cancel: () => null },
  queue: { element: "#dlg-queue", fill: fillQueue, accept: () => view.dialog.data.alternative_value, cancel: () => view.dialog.data.wait_value },
};

function showDialogError(spec, data) {
  for (const selector of Object.values(spec.fields ?? {})) $(selector).removeAttribute("aria-invalid");
  if (!spec.error) return;
  const box = $(spec.error);
  box.hidden = !data.error;
  setText(box, data.error ?? "");
  const field = spec.fields[data.field];
  if (field) {
    $(field).setAttribute("aria-invalid", "true");
    $(field).focus();
  }
}

function applyDialog(event) {
  /* Reenvío tras una entrega fallida: ya abierto, no se pisa lo que lleva escrito */
  if (view.dialog?.id === event.id) return;
  const spec = DIALOGS[event.kind];
  closeCurrentDialog();
  view.dialog = { id: event.id, kind: event.kind, data: event.data };
  spec.fill(event.data);
  showDialogError(spec, event.data);
  $(spec.element).showModal();
  paintKeys(currentKeys());
}

function closeCurrentDialog() {
  if (!view.dialog) return;
  stopCountdown();
  $(DIALOGS[view.dialog.kind].element).close();
  view.dialog = null;
  paintKeys(currentKeys());
}

function applyDialogClose(event) {
  if (view.dialog?.id === event.id) closeCurrentDialog();
}

function applyReviewUpdate(update) {
  const { data } = view.dialog;
  if ("player" in update) view.player = update.player;
  if ("checking" in update) $("#dlg-review [data-accept]").disabled = update.checking;
  data.items.forEach(paintReviewButtons);
  if (update.summary) setText($("#review-sum"), update.summary);
  else if ("checking" in update) paintReviewSum();
}

function applyFormUpdate(kind, update) {
  const prefix = kind === "album" ? "ca" : "cp";
  if ("cover" in update) showCover(prefix, update.cover);
  if ("folder" in update) setText($(`#${prefix}-folder`), update.folder);
  if ("choose_label" in update) setText($("#btn-cover"), update.choose_label);
  if ("loading" in update) $("#btn-cover").disabled = update.loading;
}

function applyDialogUpdate(event) {
  if (view.dialog?.id !== event.id) return;
  const { kind, data } = view.dialog;
  Object.assign(data, event.data);
  if (kind === "review") {
    applyReviewUpdate(event.data);
    return;
  }
  if (kind === "album" || kind === "playlist") applyFormUpdate(kind, event.data);
  if (kind === "welcome" && event.data.tools) paintTools(event.data.tools);
  if ("error" in event.data) showDialogError(DIALOGS[kind], event.data);
}

function acceptDialog() {
  call("answer", view.dialog.id, DIALOGS[view.dialog.kind].accept());
}

function cancelDialog() {
  call("answer", view.dialog.id, DIALOGS[view.dialog.kind].cancel());
}

/* La carpeta que saldrá la calcula Python: se le pregunta con `preview` */
function refreshFolderPreview() {
  const { dialog } = view;
  if (dialog?.kind !== "album" && dialog?.kind !== "playlist") return;
  call("answer", dialog.id, { ...DIALOGS[dialog.kind].accept(), preview: true });
}

function bindDialogs() {
  for (const dialog of document.querySelectorAll("dialog")) {
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      if (OWN_DIALOGS.includes(dialog.id)) dialog.close();
      else if (view.dialog) cancelDialog();
    });
    dialog.addEventListener("keydown", (event) => onDialogKey(event, dialog));
    dialog.addEventListener("input", refreshFolderPreview);
  }
  document.querySelectorAll("[data-accept]").forEach((button) => button.addEventListener("click", acceptDialog));
  document.querySelectorAll("[data-cancel]").forEach((button) => button.addEventListener("click", () => {
    const dialog = button.closest("dialog");
    if (OWN_DIALOGS.includes(dialog.id)) dialog.close();
    else cancelDialog();
  }));
  $("#btn-cover").addEventListener("click", () => call("choose_image", view.dialog.id));
  $("#review").addEventListener("click", onReviewClick);
  $("#review").addEventListener("input", onReviewChange);
  $("#review").addEventListener("change", onReviewChange);
  $("#artist-other-name").addEventListener("input", () => {
    $("#artist-other").checked = true;
  });
}

/* El foco no sale del diálogo: al pasar del último control vuelve al primero, y al revés */
function trapTab(event, dialog) {
  const controls = [...dialog.querySelectorAll(FOCUSABLE)].filter((node) => node.offsetParent !== null);
  if (!controls.length) return;
  const first = controls[0];
  const last = controls[controls.length - 1];
  const active = document.activeElement;
  if (!dialog.contains(active) || (event.shiftKey ? active === first : active === last)) {
    event.preventDefault();
    (event.shiftKey ? last : first).focus();
  }
}

function onDialogKey(event, dialog) {
  if (event.key === "Tab") {
    trapTab(event, dialog);
  } else if (event.key === "Enter" && view.dialog && event.target.matches("input, select")) {
    event.preventDefault();
    acceptDialog();
  }
}

/* ---------- Letrero y Acerca de ---------- */

/* Una pasada de la escena; si ya está corriendo, se deja terminar */
function playSign(box) {
  if (box.classList.contains("is-playing")) return;
  box.classList.add("is-playing");
  setTimeout(() => box.classList.remove("is-playing"), window.JoseanteLetrero.sceneMs);
}

function paintAbout(about) {
  setText($("#about-name"), `${about.name} ${about.version}`);
  setText($("#about-synopsis"), about.synopsis);
  setText($("#about-text"), about.text);
  const link = $("#about-link");
  setText(link, about.url);
  link.href = about.url;
}

function openAbout() {
  $("#btn-about").classList.remove("is-playing");
  $("#dlg-about").showModal();
  playSign($("#about-sign"));
}

function initSign() {
  const button = $("#btn-about");
  const big = $("#about-sign");
  button.innerHTML = window.JoseanteLetrero.svg;
  big.innerHTML = window.JoseanteLetrero.svg;
  $("#about-photo").innerHTML = window.JoseanteLetrero.portrait;
  for (const box of [button, big]) box.addEventListener("pointerenter", () => playSign(box));
  button.addEventListener("focus", () => { if (button.matches(":focus-visible")) playSign(button); });
  button.addEventListener("click", openAbout);
  $("#about-link").addEventListener("click", (event) => {
    event.preventDefault();
    call("open_repository");
  });
}

/* ---------- Teclado ---------- */

function chooseTab(tab) {
  setTab(tab);
  call("set_option", "tab", tab);
}

function selectTabByKey(index) {
  const tab = TABS[index];
  chooseTab(tab);
  if ($("#src-options").hidden) setOptionsOpen(true);
  $(`#tab-${tab}`).focus();
}

function pressAltKey(selector) {
  const target = $(selector);
  if (target && !target.disabled && !target.closest("[hidden]")) target.click();
}

function handleKey(event) {
  if (event.defaultPrevented) return;
  if (event.key === "F1") {
    event.preventDefault();
    if (!$("#dlg-keys").open) $("#dlg-keys").showModal();
    return;
  }
  if (document.querySelector("dialog[open]")) return;
  const key = event.key.toLowerCase();
  if (event.ctrlKey && TABS[Number(event.key) - 1]) {
    event.preventDefault();
    selectTabByKey(Number(event.key) - 1);
  } else if (event.ctrlKey && PANEL_KEYS[event.key]) {
    event.preventDefault();
    const panel = $(PANEL_KEYS[event.key]);
    if (panel.hidden) return;
    const destination = event.key === "3" ? ($("#btn-dest-change").offsetParent ? $("#btn-dest-change") : $("#folder")) : null;
    (destination ?? [...panel.querySelectorAll(FOCUSABLE)].find((node) => node.offsetParent !== null))?.focus();
  } else if (event.altKey && ALT_KEYS[key]) {
    event.preventDefault();
    pressAltKey(ALT_KEYS[key]);
  } else if (event.target.matches?.(".tab") && (event.key === "ArrowLeft" || event.key === "ArrowRight")) {
    const step = event.key === "ArrowRight" ? 1 : -1;
    const tab = TABS[(TABS.indexOf(view.tab) + step + TABS.length) % TABS.length];
    chooseTab(tab);
    $(`#tab-${tab}`).focus();
  } else if (event.key === "Enter" && !event.target.matches?.("button, a.src-link, #transfers tr")) {
    event.preventDefault();
    $(event.target.matches?.("#sl-user, #sl-pass") ? "#btn-test" : "#btn-go").click();
  } else if (event.key === "Escape" && view.state === "running" && !document.querySelector(":popover-open")) {
    $("#btn-cancel").click();
  } else if (event.ctrlKey && key === "c" && event.target.closest?.("#p-log") && !getSelection().toString()) {
    event.preventDefault();
    call("copy_log");
  }
}

/* ---------- Acciones principales ---------- */

function applyFieldError({ field, text }) {
  if (field === "output_dir") {
    $("#folder").setAttribute("aria-invalid", Boolean(text));
    return;
  }
  if (field === "trim_from" || field === "trim_to") {
    const input = field === "trim_from" ? $("#trim-from") : $("#trim-to");
    input.setAttribute("aria-invalid", Boolean(text));
    $("#trim-error-row").hidden = !text;
    setText($("#trim-error"), text ? `✗ ${text}` : "");
    return;
  }
  $("#url").setAttribute("aria-invalid", Boolean(text));
  $("#url-error-row").hidden = !text;
  setText($("#url-error"), text ? `✗ ${text}` : "");
}

function showLogMenu(event) {
  event.preventDefault();
  const menu = $("#log-menu");
  menu.style.left = `${event.clientX}px`;
  menu.style.top = `${event.clientY}px`;
  menu.showPopover();
}

function rowIndexFromEvent(event) {
  const tr = event.target.closest?.("tr");
  return tr && tr.dataset.index !== undefined ? Number(tr.dataset.index) : null;
}

function rowMenuGroup(index) {
  const row = view.rows.get(index);
  if (!row) return null;
  if (row.item.phase === "lista") return "done";
  return ["fallida", "saltada", "cancelada"].includes(row.item.phase) ? "retry" : null;
}

function visibleRowMenuButtons() {
  return [...document.querySelectorAll("#row-menu [data-group]")].filter((button) => !button.hidden);
}

function placeRowMenu(x, y, top) {
  const menu = $("#row-menu");
  if (!menu.matches(":popover-open")) menu.showPopover();
  const rect = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(0, Math.min(x, innerWidth - rect.width))}px`;
  menu.style.top = `${y + rect.height <= innerHeight ? y : Math.max(0, top - rect.height)}px`;
}

function showRowMenu(event) {
  const index = rowIndexFromEvent(event);
  const group = index === null ? null : rowMenuGroup(index);
  if (!group) return;
  event.preventDefault();
  const byKey = view.rowMenuByKey;
  view.rowMenuIndex = index;
  view.rowMenuGroup = group;
  for (const button of document.querySelectorAll("#row-menu [data-group]")) {
    button.hidden = button.dataset.group !== group;
  }
  const tr = event.target.closest("tr");
  const top = byKey ? tr.getBoundingClientRect().top : event.clientY;
  placeRowMenu(event.clientX, event.clientY, top);
  if (byKey) visibleRowMenuButtons()[0]?.focus();
}

function showRowMenuAtFocus(event) {
  const index = rowIndexFromEvent(event);
  if (index === null || !rowMenuGroup(index)) return;
  event.preventDefault();
  view.rowMenuByKey = true;
  const rect = event.target.closest("tr").getBoundingClientRect();
  showRowMenu({ preventDefault() {}, clientX: rect.left, clientY: rect.bottom, target: event.target });
}

function onRowMenuKey(event) {
  const buttons = visibleRowMenuButtons();
  if (!buttons.length) return;
  const current = buttons.indexOf(document.activeElement);
  if (event.key === "Tab") {
    event.preventDefault();
    $("#row-menu").hidePopover();
    return;
  }
  let next = current;
  if (event.key === "ArrowDown") next = current < 0 ? 0 : (current + 1) % buttons.length;
  else if (event.key === "ArrowUp") next = current < 0 ? buttons.length - 1 : (current - 1 + buttons.length) % buttons.length;
  else if (event.key === "Home") next = 0;
  else if (event.key === "End") next = buttons.length - 1;
  else return;
  event.preventDefault();
  buttons[next].focus();
}

/* Al cerrarse con teclado, el foco vuelve a la fila desde la que se abrió */
function onRowMenuClosed() {
  if (view.rowMenuByKey) {
    const active = document.activeElement;
    if (active === document.body || $("#row-menu").contains(active)) {
      document.querySelector(`#transfers tr[data-index="${view.rowMenuIndex}"]`)?.focus();
    }
  }
  view.rowMenuByKey = false;
  view.rowMenuGroup = null;
}

/* ---------- Menú de la cola ---------- */

function queueItemFromEvent(event) {
  return event.target.closest?.(".queue__item") ?? null;
}

function queueItemAt(index) {
  return document.querySelector(`#queue .queue__item[data-index="${index}"]`);
}

function activateQueueItem(index, focus = true) {
  if (!view.queueItems.length) return null;
  const active = Math.max(0, Math.min(Number(index), view.queueItems.length - 1));
  view.queueActive = active;
  for (const item of document.querySelectorAll("#queue .queue__item")) {
    item.tabIndex = Number(item.dataset.index) === active ? 0 : -1;
  }
  if (focus) queueItemAt(active)?.focus();
  return active;
}

/* Índice sobre el que actúan Menú y Supr: el de la fila si la hay o el activo de la cola */
function queueActionIndex(event) {
  const item = queueItemFromEvent(event);
  return item ? Number(item.dataset.index) : view.queueItems.length ? view.queueActive : null;
}

function visibleQueueMenuButtons() {
  return [...document.querySelectorAll("#queue-menu .btn")];
}

function placeQueueMenu(x, y, top) {
  const menu = $("#queue-menu");
  if (!menu.matches(":popover-open")) menu.showPopover();
  const rect = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(0, Math.min(x, innerWidth - rect.width))}px`;
  menu.style.top = `${y + rect.height <= innerHeight ? y : Math.max(0, top - rect.height)}px`;
}

function showQueueMenu(event, byKey = false) {
  const item = queueItemFromEvent(event);
  if (!item) return;
  event.preventDefault();
  view.queueMenuByKey = byKey;
  view.queueMenuIndex = activateQueueItem(Number(item.dataset.index), false);
  const rect = item.getBoundingClientRect();
  placeQueueMenu(byKey ? rect.left : event.clientX, byKey ? rect.bottom : event.clientY, rect.top);
  if (byKey) visibleQueueMenuButtons()[0]?.focus();
}

function showQueueMenuAtFocus(event) {
  if (event.key !== "ContextMenu" && !(event.shiftKey && event.key === "F10")) return false;
  event.preventDefault();
  const index = queueActionIndex(event);
  if (index === null) return true;
  const item = queueItemAt(activateQueueItem(index, false));
  if (item) showQueueMenu({ preventDefault() {}, target: item }, true);
  return true;
}

function onQueueKey(event) {
  if (showQueueMenuAtFocus(event)) return;
  if (event.key === "Delete") {
    const index = queueActionIndex(event);
    if (index === null) return;
    event.preventDefault();
    call("remove_queued", index);
    return;
  }
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key) || !view.queueSize) return;
  event.preventDefault();
  const item = queueItemFromEvent(event);
  let index;
  if (event.key === "Home") index = 0;
  else if (event.key === "End") index = view.queueSize - 1;
  else if (item) index = Number(item.dataset.index) + (event.key === "ArrowDown" ? 1 : -1);
  else index = event.key === "ArrowDown" ? view.queueActive : view.queueSize - 1;
  activateQueueItem(index);
}

function onQueueMenuKey(event) {
  const buttons = visibleQueueMenuButtons();
  const current = buttons.indexOf(document.activeElement);
  if (event.key === "Tab") {
    event.preventDefault();
    $("#queue-menu").hidePopover();
    return;
  }
  let next = current;
  if (event.key === "ArrowDown") next = current < 0 ? 0 : (current + 1) % buttons.length;
  else if (event.key === "ArrowUp") next = current < 0 ? buttons.length - 1 : (current - 1 + buttons.length) % buttons.length;
  else if (event.key === "Home") next = 0;
  else if (event.key === "End") next = buttons.length - 1;
  else return;
  event.preventDefault();
  buttons[next].focus();
}

function onQueueMenuClosed() {
  if (view.queueMenuByKey) {
    const active = document.activeElement;
    if (active === document.body || $("#queue-menu").contains(active)) {
      queueItemAt(view.queueMenuIndex)?.focus();
    }
  }
  view.queueMenuByKey = false;
}

async function copyQueueLink() {
  const item = view.queueItems[view.queueMenuIndex];
  $("#queue-menu").hidePopover();
  if (!item) return;
  try {
    await navigator.clipboard.writeText(item.url);
  } catch {
    showLocalError("No se pudo copiar el enlace.");
  }
}

function retryFromRowMenu(mode) {
  const index = view.rowMenuIndex;
  $("#row-menu").hidePopover();
  if (index === null || index === undefined) return;
  if (mode === "link") {
    const link = window.prompt("Pega el enlace de la pista:");
    if (link) call("retry_track", index, mode, link);
    return;
  }
  call("retry_track", index, mode);
}

/* Copia lo seleccionado o, sin selección, la bitácora entera */
function copyFromLogMenu() {
  if (getSelection().toString()) document.execCommand("copy");
  else call("copy_log");
  $("#log-menu").hidePopover();
}

function copyLog() {
  call("copy_log");
  setText($("#copy-label"), "copiada");
  setTimeout(() => setText($("#copy-label"), "copiar"), COPIED_MS);
}

/* Un único escuchador para toda la tabla: abre la página del candidato de la fila */
function followSource(event) {
  const link = event.target.closest?.("a.src-link");
  if (!link) return;
  event.preventDefault();
  if (event.detail > 1) return;
  call("open_source", Number(link.closest("tr").dataset.index));
}

function openDoneRowFile(event) {
  if (event.target.closest?.("a.src-link")) return;
  const index = rowIndexFromEvent(event);
  if (index === null || rowMenuGroup(index) !== "done") return;
  call("open_track_file", index);
}

function keepDoubleClickFromSelecting(event) {
  if (event.detail <= 1 || event.target.closest?.("a.src-link")) return;
  const index = rowIndexFromEvent(event);
  if (index !== null && rowMenuGroup(index) === "done") event.preventDefault();
}

function openDoneRowFileWithKey(event) {
  if (event.key !== "Enter" || !event.target.closest?.("tr") || event.target.closest("a.src-link")) return;
  event.preventDefault();
  const index = rowIndexFromEvent(event);
  if (index !== null && rowMenuGroup(index) === "done") call("open_track_file", index);
}

function bindActions() {
  for (const button of document.querySelectorAll(".tab")) {
    button.addEventListener("click", () => chooseTab(button.dataset.tab));
  }
  $("#toggle-options").addEventListener("click", () => setOptionsOpen($("#src-options").hidden));
  $("#url").addEventListener("input", (event) => {
    call("set_url", event.target.value);
    scheduleInspect();
  });
  $("#btn-go").addEventListener("click", submitCurrent);
  $("#btn-paste").addEventListener("click", () => call("paste"));
  $("#btn-cancel").addEventListener("click", () => {
    if (view.state === "running") view.cancelRequested = true;
    call("cancel");
  });
  $("#btn-dest-change").addEventListener("click", () => {
    view.destOpen = true;
    paintDestination();
    $("#folder").focus();
  });
  $("#btn-browse").addEventListener("click", () => call("browse_folder"));
  $("#btn-open").addEventListener("click", () => call("open_folder"));
  $("#btn-history").addEventListener("click", openHistory);
  $("#history-list").addEventListener("click", onHistoryClick);
  $("#btn-history-close").addEventListener("click", () => $("#dlg-history").close());
  $("#dlg-history").addEventListener("close", () => paintKeys(currentKeys()));
  $("#welcome-browse").addEventListener("click", () => call("browse_folder"));
  $("#welcome-bookmark").addEventListener("click", async () => {
    const result = await call("activate_bookmark");
    if (result.bookmarklet) $("#welcome-code").value = result.bookmarklet;
  });
  $("#welcome-copy").addEventListener("click", async () => {
    const code = $("#welcome-code");
    try {
      await navigator.clipboard.writeText(code.value);
    } catch {
      code.select();
      document.execCommand("copy");
    }
    setText($("#welcome-copy"), "copiada");
    setTimeout(() => setText($("#welcome-copy"), "Copiar"), COPIED_MS);
  });
  $("#welcome-login").addEventListener("click", () => call("login", "youtube"));
  $("#btn-welcome").addEventListener("click", () => {
    $("#dlg-keys").close();
    call("show_welcome");
  });
  $("#btn-test").addEventListener("click", () => call("test_soulseek"));
  $("#btn-login").addEventListener("click", toggleSessionsMenu);
  $("#sessions-menu").addEventListener("toggle", (event) => {
    $("#btn-login").setAttribute("aria-expanded", String(event.newState === "open"));
  });
  $("#sessions-menu").addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.login) call("login", button.dataset.login);
    if (button.dataset.logout) call("logout", button.dataset.logout);
    $("#sessions-menu").hidePopover();
  });
  $("#btn-copy-log").addEventListener("click", copyLog);
  $("#transfers").addEventListener("click", followSource);
  $("#transfers").addEventListener("dblclick", openDoneRowFile);
  $("#transfers").addEventListener("mousedown", keepDoubleClickFromSelecting);
  $("#transfers").addEventListener("contextmenu", showRowMenu);
  $("#transfers").addEventListener("keydown", (event) => {
    if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) showRowMenuAtFocus(event);
    else openDoneRowFileWithKey(event);
  });
  $("#row-menu-file").addEventListener("click", () => {
    $("#row-menu").hidePopover();
    call("open_track_file", view.rowMenuIndex);
  });
  $("#row-menu-folder").addEventListener("click", () => {
    $("#row-menu").hidePopover();
    call("open_track_folder", view.rowMenuIndex);
  });
  $("#row-menu-soulseek").addEventListener("click", () => retryFromRowMenu("soulseek"));
  $("#row-menu-all").addEventListener("click", () => retryFromRowMenu("all"));
  $("#row-menu-link").addEventListener("click", () => retryFromRowMenu("link"));
  $("#row-menu").addEventListener("keydown", onRowMenuKey);
  $("#row-menu").addEventListener("toggle", (event) => {
    if (event.newState === "closed") onRowMenuClosed();
  });
  $("#queue").addEventListener("contextmenu", showQueueMenu);
  $("#queue").addEventListener("keydown", onQueueKey);
  $("#queue").addEventListener("focusin", (event) => {
    const item = queueItemFromEvent(event);
    if (item) activateQueueItem(Number(item.dataset.index), false);
    paintKeys(currentKeys());
  });
  $("#queue").addEventListener("focusout", () => paintKeys(currentKeys()));
  $("#queue-menu-remove").addEventListener("click", () => {
    const index = view.queueMenuIndex;
    $("#queue-menu").hidePopover();
    if (index !== null) call("remove_queued", index);
  });
  $("#queue-menu-copy").addEventListener("click", copyQueueLink);
  $("#queue-menu").addEventListener("keydown", onQueueMenuKey);
  $("#queue-menu").addEventListener("toggle", (event) => {
    if (event.newState === "closed") onQueueMenuClosed();
  });
  $("#log-scroll").addEventListener("contextmenu", showLogMenu);
  $("#log-scroll").addEventListener("scroll", () => { view.logFollow = logAtEnd(); });
  $("#result").addEventListener("scrollend", () => {
    const scroller = $("#result");
    const lh = lineHeight();
    if (scroller.scrollTop % lh !== 0) scroller.scrollTo({ top: Math.round(scroller.scrollTop / lh) * lh });
  });
  $("#log-menu-copy").addEventListener("mousedown", (event) => event.preventDefault()); // conserva la selección
  $("#log-menu-copy").addEventListener("click", copyFromLogMenu);
  bindSplit();
  const stat = $(".stat");
  new MutationObserver(fitStats).observe(stat, { childList: true, characterData: true, subtree: true });
  new ResizeObserver(fitStats).observe(stat);
  document.addEventListener("keydown", handleKey);
  watchLogSize();
}

/* Causa: al cambiar el alto útil de #log-scroll (filas, ventana o separador) el scrollTop se quedaba atrás. */
function watchLogSize() {
  new ResizeObserver(() => {
    if (!view.logFollow) return;
    const scroller = $("#log-scroll");
    scroller.scrollTop = scroller.scrollHeight;
  }).observe($("#log-scroll"));
  const layoutObserver = new ResizeObserver(() => refreshLogLines());
  for (const selector of ["#work", "#summary", "#p-video"]) layoutObserver.observe($(selector));
}

/* ---------- Separador de la bitácora ---------- */

function splitLines(value) {
  applyLogLines(value);
  setOption("log_lines", view.logLinesApplied);
}

function onSplitPointerDown(event) {
  if (event.button !== 0) return;
  view.splitDrag = { id: event.pointerId, y: event.clientY, lines: view.logLinesApplied };
  $("#split").setPointerCapture(event.pointerId);
  $("#split").classList.add("is-dragging");
  document.body.classList.add("is-splitting");
  event.preventDefault();
}

function onSplitPointerMove(event) {
  const drag = view.splitDrag;
  if (!drag || event.pointerId !== drag.id) return;
  const steps = Math.round((event.clientY - drag.y) / lineHeight());
  applyLogLines(drag.lines - steps);
  event.preventDefault();
}

function onSplitPointerUp(event) {
  const drag = view.splitDrag;
  if (!drag || event.pointerId !== drag.id) return;
  view.splitDrag = null;
  const split = $("#split");
  split.classList.remove("is-dragging");
  document.body.classList.remove("is-splitting");
  if (split.hasPointerCapture(event.pointerId)) split.releasePointerCapture(event.pointerId);
  setOption("log_lines", view.logLinesApplied);
}

function onSplitKey(event) {
  const steps = { ArrowUp: 1, ArrowDown: -1, PageUp: LOG_PAGE_STEP, PageDown: -LOG_PAGE_STEP };
  let lines = view.logLinesApplied;
  if (event.key in steps) lines += steps[event.key];
  else if (event.key === "Home") lines = LOG_MIN_LINES;
  else if (event.key === "End") lines = maximumLogLines();
  else return;
  event.preventDefault();
  splitLines(lines);
}

function onSplitDoubleClick(event) {
  event.preventDefault();
  setOption("log_lines", 0);
  refreshLogLines();
}

function bindSplit() {
  const split = $("#split");
  split.addEventListener("pointerdown", onSplitPointerDown);
  split.addEventListener("pointermove", onSplitPointerMove);
  split.addEventListener("pointerup", onSplitPointerUp);
  split.addEventListener("pointercancel", onSplitPointerUp);
  split.addEventListener("keydown", onSplitKey);
  split.addEventListener("dblclick", onSplitDoubleClick);
}

/* ---------- Escena del ladrón ---------- */

/* Contadores y señales por fila del ladrón al llegar un `track`. Un intento
 * fallido con alternativa no pasa por «fallida»: la fila vuelve a «encontrada»
 * con el número de candidato más alto. */
function thiefTrack(previous, item) {
  if (item.phase === "lista" && previous?.phase !== "lista") thief.counters.done += 1;
  if (item.phase === "fallida" && previous?.phase !== "fallida") {
    thief.counters.failed += 1;
    thief.alternative = false;
  } else if (previous && Number(item.attempt) > Number(previous.attempt)) {
    thief.counters.failed += 1;
    thief.alternative = true;
  }
  if (previous?.phase === "en-cola" && previous.source === "soulseek" && item.source && item.source !== "soulseek") {
    thief.alternativeAt = performance.now();
  }
}

function thiefPhases() {
  const phases = {};
  for (const { item } of view.rows.values()) phases[item.phase] = (phases[item.phase] ?? 0) + 1;
  if (view.job?.kind === "video") {
    if (view.stageNow === "download") phases.bajando = (phases.bajando ?? 0) + 1;
    else if (view.stageNow === "convert") phases.convirtiendo = (phases.convirtiendo ?? 0) + 1;
  }
  return phases;
}

function thiefLanes() {
  const lane = (name) => {
    const update = view.sources.get(name);
    if (!update) return "off";
    if (update.state === "terminada") return "done";
    if (update.state === "probando") return "searching";
    return "off";
  };
  return { soulseek: lane("soulseek"), youtube: lane("youtube"), soundcloud: lane("soundcloud"), bandcamp: lane("bandcamp") };
}

/* Fases de fila con trabajo en marcha (las que no son de espera ni finales). */
const THIEF_ACTIVE_PHASES = new Set(["buscando", "conectando", "en-cola", "bajando", "convirtiendo", "etiquetando"]);

/* Señales del contrato, calculadas desde `view` en cada tic. */
function thiefSignals(now) {
  const items = [...view.rows.values()].map((row) => row.item);
  const queued = items.filter((item) => item.phase === "en-cola");
  const places = queued.map((item) => item.place).filter((place) => place >= 0).sort((a, b) => a - b);
  const downloading = items.find((item) => item.phase === "bajando");
  const doneRows = items.filter((item) => item.phase === "lista" && item.ext);
  return {
    now,
    /* Desde que se pulsa cancelar, el ladrón ya recoge: no espera a que paren los hilos. */
    jobState: view.cancelRequested ? "cancelled" : view.state,
    retrying: view.state !== "running" && items.some((item) => THIEF_ACTIVE_PHASES.has(item.phase)),
    kind: view.job ? (view.job.kind === "video" ? "video" : "music") : null,
    dialog: view.dialog?.kind ?? null,
    queueSize: view.queueSize,
    total: view.total,
    phases: thiefPhases(),
    lanes: thiefLanes(),
    speed: jobNumbers([...view.rows.values()]).speed,
    queuePlace: queued.length === 0 ? null : (places.length ? places[0] : -1),
    downloadingSource: downloading?.source || null,
    format: view.job?.kind === "video" ? "video" : (view.job?.mp3 ? "mp3" : "flac"),
    done: thief.counters.done,
    failed: thief.counters.failed,
    sure: thief.counters.sure,
    warnings: thief.counters.warnings,
    allFlac: view.job?.kind === "music" && doneRows.length > 0 && doneRows.every((item) => item.ext === ".flac"),
    doneSound: Boolean(view.options.play_sound_when_done),
    queueDialogAuto: Number(view.dialog?.data?.auto_seconds) > 0,
    alternativeTaken: now - thief.alternativeAt < THIEF_ALTERNATIVE_MS,
    alternative: thief.alternative,
  };
}

/* La franja mide W x 48 a escala 3, con W según el ancho de la cabecera. */
function thiefLayout() {
  const head = thief.canvas.parentElement;
  const style = getComputedStyle(head);
  const inner = head.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
  const width = window.LadronAmbiente.widthFor(inner);
  head.style.setProperty("--pano-w", String(width));
  if (width === thief.width) return false;
  thief.width = width;
  thief.canvas.width = width;
  thief.lastKey = "";
  return true;
}

/* Cambiar el ancho del lienzo lo vacía: se repinta en el acto, sin esperar al
 * temporizador, para que la franja no parpadee al estirar la ventana. */
function thiefResize() {
  if (!thiefLayout()) return;
  if (thief.timer !== null) clearTimeout(thief.timer);
  thiefTick();
}

function thiefAmbientInput(now) {
  const pose = window.LadronEscena.pose ? window.LadronEscena.pose() : null;
  return {
    now,
    date: new Date(),
    W: thief.width,
    working: view.state === "running" && !view.cancelRequested,
    thiefMoving: Boolean(pose && THIEF_MOVING.has(pose.sprite)),
    reducedMotion: Boolean(thief.reduced?.matches),
  };
}

/* Ambiente a lo ancho y, encima, la escena desde su columna 26 pegada a la derecha. */
function thiefPaint(frame, now) {
  window.LadronEscena.draw(thief.sceneCtx, frame, now, {
    reducedMotion: Boolean(thief.reduced?.matches),
    hour: new Date().getHours(),
  });
  const input = thiefAmbientInput(now);
  const crop = window.LadronDecorado.layout.sceneCropX;
  thief.ambient.update(input);
  thief.ctx.imageSmoothingEnabled = false;
  thief.ambient.draw(thief.ctx, input);
  /* La escena dobla su lienzo con devicePixelRatio: se copia entera y se reduce a 160 x 48. */
  const k = thief.scene.width / 160;
  thief.ctx.drawImage(thief.scene, crop * k, 0, (160 - crop) * k, 48 * k, thief.width - 160 + crop, 0, 160 - crop, 48);
}

/* Un temporizador por fotograma: entre fotogramas no se recorren filas ni se
 * llama al director. 8 fps, y 2 con movimiento reducido. */
function thiefSchedule(delay) {
  if (thief.timer !== null) clearTimeout(thief.timer);
  thief.timer = null;
  if (document.hidden || !thief.director) return;
  thief.timer = setTimeout(thiefTick, delay);
}

function thiefTick() {
  thief.timer = null;
  if (document.hidden || !thief.director) return;
  const now = performance.now();
  const reduced = Boolean(thief.reduced?.matches);
  const frame = thief.director.update(thiefSignals(now));
  const band = window.LadronAmbiente.bandFor(new Date().getHours());
  const key = `${frame.scene}:${frame.variation}:${frame.gesture}:${band}`;
  if (!reduced || key !== thief.lastKey) thiefPaint(frame, now);
  thief.lastKey = key;
  thiefSchedule(reduced ? 500 : 1000 / THIEF_FPS);
}

function thiefClick(event) {
  if (!thief.canvas || !thief.director) return;
  const rect = thief.canvas.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const x = ((event.clientX - rect.left) / rect.width) * thief.width - (thief.width - 160);
  const y = ((event.clientY - rect.top) / rect.height) * 48;
  if (!window.LadronEscena.hitThief(x, y)) return;
  thief.director.click(performance.now());
  thiefSchedule(0);
}

function thiefVisibility() {
  if (!document.hidden) thief.lastKey = "";
  thiefSchedule(0);
}

function initThief() {
  if (!window.LadronDirector || !window.LadronEscena || !window.LadronAmbiente) return;
  thief.canvas = $("#thief");
  if (!thief.canvas) return;
  thief.ctx = thief.canvas.getContext("2d");
  thief.reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  thief.director = window.LadronDirector.create({
    random: Math.random,
    durations: window.LadronEscena.durations,
    transitionLeft: window.LadronEscena.transitionLeft,
  });
  thief.ambient = window.LadronAmbiente.create({ random: Math.random });
  thief.scene = document.createElement("canvas");
  thief.scene.width = 160;
  thief.scene.height = 48;
  thief.sceneCtx = thief.scene.getContext("2d");
  /* La cabecera cambia de ancho con la ventana y también al cargar la fuente (el ch). */
  new ResizeObserver(thiefResize).observe(thief.canvas.parentElement);
  thiefLayout();
  thief.canvas.addEventListener("click", thiefClick);
  document.addEventListener("visibilitychange", thiefVisibility);
  thiefSchedule(0);
}

/* ---------- Entrada de eventos ---------- */

const HANDLERS = {
  state: applyState,
  job: applyJob,
  track: applyTrack,
  source: applySource,
  sources: applySources,
  progress: applyProgress,
  log: applyLog,
  dialog: applyDialog,
  dialog_close: applyDialogClose,
  dialog_update: applyDialogUpdate,
  summary: applySummary,
  soulseek_test: applyTest,
  option: applyOption,
  field_error: applyFieldError,
  link: applyLink,
  sessions: applySessions,
  tools: applyTools,
};

function apply(events) {
  for (const event of events) {
    try {
      HANDLERS[event.type](event);
    } catch (error) {
      console.error(`Evento ${event.type} sin pintar: ${error.message}`);
    }
  }
}

function applyChoices({ bitrates, qualities }) {
  const html = (items) => items.map((c) => `<option value="${esc(c.value)}">${esc(c.label)}</option>`).join("");
  $("#mp3-bitrate").innerHTML = html(bitrates);
  $("#sl-quality").innerHTML = html(qualities);
}

function applySnapshot(snapshot) {
  const event = (type, fields) => ({ ...fields, type });
  view.logLimit = snapshot.log_limit;
  applyChoices(snapshot.choices);
  paintAbout(snapshot.about);
  view.options = snapshot.options;
  for (const [key, value] of Object.entries(view.options)) applyOption({ key, value });
  $("#url").value = snapshot.urls[snapshot.state.tab] ?? "";
  apply([
    event("sources", snapshot.sources),
    event("soulseek_test", snapshot.soulseek_test),
    ...(snapshot.job ? [event("job", snapshot.job)] : []),
    ...snapshot.tracks.map((row) => event("track", row)),
    ...snapshot.source_states.map((row) => event("source", row)),
    ...snapshot.log.map((line) => event("log", line)),
    event("sessions", { sites: snapshot.sessions ?? [] }),
    event("state", snapshot.state),
    ...(snapshot.progress ? [event("progress", snapshot.progress)] : []),
    ...(snapshot.summary ? [event("summary", snapshot.summary)] : []),
    ...snapshot.dialogs.map((dialog) => event("dialog", dialog)),
  ]);
}

async function boot() {
  view.api = window.pywebview.api;
  const snapshot = await call("ready");
  if (!snapshot.error) applySnapshot(snapshot);
}

function init() {
  $("#keytable").innerHTML = KEY_TABLE.map((line) => line.map((cell, i) => (i % 2 === 0 ? `<kbd>${cell}</kbd>` : `<span class="note">${cell}</span>`)).join("")).join("");
  setTab("video");
  paintKeys(KEYS_IDLE);
  paintQueue([]);
  syncSplit();
  bindOptions();
  bindDialogs();
  bindActions();
  initSign();
  initThief();
  $("#url").focus();
  window.joseante = { apply };
  if (window.pywebview?.api?.ready) boot();
  else window.addEventListener("pywebviewready", boot);
}

init();

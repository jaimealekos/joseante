// Ambiente de la franja panorámica de la cabecera: decorado, ventanal según la hora y
// sucesos ocasionales (avión, lluvia, policía, gato…).
// Determinista: no lee Date.now ni Math.random; el reloj (`now`, `date`) y el azar
// (`random`) llegan de fuera, para que las pruebas y el banco los fijen.
// Pinta todo salvo el grupo derecho (la escena del ladrón), que pega app.js encima.
(function () {
  "use strict";

  var DECORADO = window.LadronDecorado;
  var ATREZO = window.LadronAtrezo;
  var LAYOUT = DECORADO.layout;
  var AMB = LAYOUT.ambient;
  var PALETTE = Object.assign({}, ATREZO.palette, DECORADO.palette);
  var HEIGHT = LAYOUT.height;
  var ROOM_X0 = LAYOUT.wallpaper.x0;
  var WINDOW_Y = LAYOUT.window.y;
  var GLASS = LAYOUT.window.glass;
  var SCENE_CROP = LAYOUT.sceneCropX;
  var MIN_W = 336; // jamba (hasta x 121) + ventanal (80) + grupo derecho (134): nada más cabe
  var MAX_W = 640;
  var SCALE = 3;
  var SECOND = 1000;
  var MINUTE = 60 * SECOND;
  var SYNODIC_DAYS = 29.530588853;
  var NEW_MOON_REF = Date.UTC(2000, 0, 6, 18, 14); // luna nueva de referencia
  var MOON_FRAMES = 8;
  var ZONE_RETRY = [10 * SECOND, 30 * SECOND]; // espera si el sitio está ocupado
  var CHIME_WINDOW_S = 30; // segundos tras la hora en punto en que aún suena la campanada

  /* ---------- Hora, luna y fiestas ---------- */

  function bandFor(hour) {
    for (var i = 0; i < LAYOUT.hours.length; i += 1) {
      var f = LAYOUT.hours[i];
      var inside = f.from < f.to ? hour >= f.from && hour < f.to : hour >= f.from || hour < f.to;
      if (inside) return f.variant;
    }
    throw new Error("Hora sin franja en LadronDecorado.layout.hours: " + hour);
  }

  function minuteOfDay(date) {
    return date.getHours() * 60 + date.getMinutes() + date.getSeconds() / 60;
  }

  /* Fase de 0 (nueva) a 1, pasando por 0,5 (llena). */
  function moonPhase(date) {
    var days = (date.getTime() - NEW_MOON_REF) / 86400000;
    var phase = (days / SYNODIC_DAYS) % 1;
    return phase < 0 ? phase + 1 : phase;
  }

  function moonFrame(date) {
    return Math.round(moonPhase(date) * MOON_FRAMES) % MOON_FRAMES;
  }

  /* Nochevieja (31 dic, 21 h, a 1 ene, 6 h) y San Juan (23 jun, 21 h, a 24 jun, 6 h). */
  function festiveNight(date) {
    var m = date.getMonth() + 1, d = date.getDate(), h = date.getHours();
    return (m === 12 && d === 31 && h >= 21) || (m === 1 && d === 1 && h < 6)
      || (m === 6 && d === 23 && h >= 21) || (m === 6 && d === 24 && h < 6);
  }

  /* Parte de las ventanas de la ciudad encendidas según la hora (minutos del día). */
  var LIT_CURVE = [[0, 0.9], [60, 0.85], [360, 0.3], [480, 0], [1140, 0], [1141, 0.1], [1260, 0.8], [1380, 1], [1440, 0.9]];

  function litFraction(minutes) {
    for (var i = 1; i < LIT_CURVE.length; i += 1) {
      var a = LIT_CURVE[i - 1], b = LIT_CURVE[i];
      if (minutes <= b[0]) return a[1] + (b[1] - a[1]) * (minutes - a[0]) / (b[0] - a[0]);
    }
    return LIT_CURVE[LIT_CURVE.length - 1][1];
  }

  /* ---------- Reparto según W ---------- */

  function clampWidth(W) {
    return Math.max(MIN_W, Math.min(MAX_W, Math.floor(W)));
  }

  /* W lógico para un ancho disponible en px CSS (escala 3). */
  function widthFor(pixels) {
    return clampWidth(pixels / SCALE);
  }

  /* Piezas que se colocan, de izquierda a derecha, con lo que ocupan al animarse (span). */
  function decorUnits(kept) {
    var decor = LAYOUT.decor;
    var units = [];
    if (kept.grupo) {
      var end = kept.velador ? decor.group.velador.dx + decor.velador.span[1] : decor.cuadro.span[1];
      units.push({ name: "grupo", w: kept.velador ? decor.group.w : decor.cuadro.w, span: [0, end] });
    }
    if (kept.reloj) units.push({ name: "reloj", w: decor.reloj.w, span: decor.reloj.span });
    return units;
  }

  function spanWidth(unit) {
    return unit.span[1] - unit.span[0];
  }

  /* Comprueba los huecos mínimos entre lo que ocupa cada pieza, la jamba y el ventanal. */
  function placementFits(units, xs, x0, windowX) {
    var decor = LAYOUT.decor;
    var limit = x0 + decor.firstGap;
    for (var i = 0; i < units.length; i += 1) {
      if (xs[i] + units[i].span[0] < limit) return false;
      limit = xs[i] + units[i].span[1] + decor.gap;
    }
    return limit <= windowX;
  }

  /* Posiciones con un primer hueco `first` y el resto iguales entre los anchos visibles. */
  function spread(units, x0, windowX, first) {
    var widths = units.reduce(function (sum, u) { return sum + u.w; }, 0);
    var g = (windowX - x0 - widths - first) / units.length;
    var xs = [], x = x0 + first;
    units.forEach(function (u) { xs.push(Math.round(x)); x += u.w + g; });
    return xs;
  }

  /* Huecos iguales entre los anchos visibles (como en el boceto); si el primero no deja
   * sitio al policía, ese va al mínimo y el resto se iguala; si aun así las piezas se
   * pisan al animarse, se juntan a los mínimos y el sobrante se reparte. */
  function placeUnits(units, x0, windowX) {
    var decor = LAYOUT.decor;
    if (!units.length) return [];
    var widths = units.reduce(function (sum, u) { return sum + u.w; }, 0);
    var equal = (windowX - x0 - widths) / (units.length + 1);
    var xs = spread(units, x0, windowX, Math.max(equal, decor.firstGap));
    if (placementFits(units, xs, x0, windowX)) return xs;
    var spans = units.reduce(function (sum, u) { return sum + spanWidth(u); }, 0);
    var extra = Math.floor((windowX - x0 - decor.firstGap - spans - decor.gap * units.length) / (units.length + 1));
    var x = x0 + decor.firstGap + extra;
    xs = [];
    units.forEach(function (u) { xs.push(x - u.span[0]); x += spanWidth(u) + decor.gap + extra; });
    return xs;
  }

  function unitsFit(units, x0, windowX) {
    var decor = LAYOUT.decor;
    var spans = units.reduce(function (sum, u) { return sum + spanWidth(u); }, 0);
    return x0 + decor.firstGap + spans + decor.gap * units.length <= windowX;
  }

  /* Qué piezas caben a este W: se quitan en el orden de layout.decor.drop. */
  function keptPieces(x0, windowX) {
    var kept = { grupo: true, velador: true, reloj: true };
    var drop = LAYOUT.decor.drop;
    for (var i = 0; !unitsFit(decorUnits(kept), x0, windowX) && i < drop.length; i += 1) {
      kept[drop[i]] = false;
      if (drop[i] === "grupo") kept.velador = false;
    }
    return kept;
  }

  function layoutFor(W) {
    var w = clampWidth(W);
    var decor = LAYOUT.decor;
    var x0 = decor.x0, windowX = w - 214;
    var kept = keptPieces(x0, windowX);
    var units = decorUnits(kept);
    var xs = placeUnits(units, x0, windowX);
    var at = {};
    units.forEach(function (u, i) { at[u.name] = xs[i]; });
    var grupo = kept.grupo ? at.grupo : null;
    var reloj = kept.reloj ? at.reloj : null;
    return {
      W: w,
      windowX: windowX,
      sceneX: w - 160,
      roomX1: w - 160 + SCENE_CROP - 1, // última columna antes del grupo derecho
      police: windowX - x0 >= decor.firstGap, // el policía asomado cabe antes del ventanal
      grupo: grupo,
      cuadro: kept.grupo ? grupo + decor.group.cuadro.dx : null,
      sillon: kept.grupo ? grupo + decor.group.sillon.dx : null,
      velador: kept.velador ? grupo + decor.group.velador.dx : null,
      reloj: reloj,
      hole: kept.reloj ? reloj + decor.reloj.w + AMB.mouseHole.dx : null,
    };
  }

  /* ---------- Sprites en canvas (memoria de pintado) ---------- */

  var spriteCache = {};

  function spriteData(name) {
    var sprite = DECORADO.sprites[name] || ATREZO.sprites[name];
    if (!sprite) throw new Error("Sprite inexistente en el decorado: " + name);
    return sprite;
  }

  function remapKey(remap) {
    return remap ? Object.keys(remap).map(function (k) { return k + remap[k]; }).join("") : "";
  }

  function spriteCanvas(name, flip, remap) {
    var key = name + "|" + (flip ? 1 : 0) + "|" + remapKey(remap);
    if (spriteCache[key]) return spriteCache[key];
    var sprite = spriteData(name);
    var canvas = document.createElement("canvas");
    canvas.width = sprite.w;
    canvas.height = sprite.h;
    var ctx = canvas.getContext("2d");
    for (var row = 0; row < sprite.h; row += 1) {
      for (var col = 0; col < sprite.w; col += 1) {
        var ch = sprite.rows[row].charAt(flip ? sprite.w - 1 - col : col);
        if (remap && remap[ch]) ch = remap[ch];
        if (ch === "." || !PALETTE[ch]) continue;
        ctx.fillStyle = PALETTE[ch];
        ctx.fillRect(col, row, 1, 1);
      }
    }
    spriteCache[key] = canvas;
    return canvas;
  }

  /* Pinta un sprite por su ancla; el ancla voltea con él. */
  function drawSprite(ctx, name, x, y, flip, remap) {
    var sprite = spriteData(name);
    var ax = flip ? sprite.w - 1 - sprite.ax : sprite.ax;
    ctx.drawImage(spriteCanvas(name, flip, remap), Math.round(x - ax), Math.round(y - sprite.ay));
  }

  function dot(ctx, ch, x, y) {
    ctx.fillStyle = PALETTE[ch];
    ctx.fillRect(Math.round(x), Math.round(y), 1, 1);
  }

  function spritePixels(name, skip) {
    var sprite = spriteData(name), list = [];
    for (var row = 0; row < sprite.h; row += 1) {
      for (var col = 0; col < sprite.w; col += 1) {
        var ch = sprite.rows[row].charAt(col);
        if (ch !== "." && ch !== skip) list.push({ x: col, y: row - sprite.ay + LAYOUT.window.h - 1, ch: ch });
      }
    }
    return list;
  }

  /* Pseudoazar fijo por índice, para que cada ventana o estrella tenga su carácter. */
  function hash(n) {
    var x = Math.imul((n | 0) ^ 0x9E3779B9, 0x85EBCA6B);
    x = Math.imul(x ^ (x >>> 13), 0xC2B2AE35);
    return ((x ^ (x >>> 16)) >>> 0) / 4294967296;
  }

  /* ---------- Salón estático (por W) ---------- */

  var roomCache = {};
  var FLAME_PIXELS = [[4, 0], [4, 1], [2, 1], [6, 1], [2, 2], [6, 2]]; // velador: llamas que se pintan aparte
  var PENDULUM_HOLE = { col0: 3, col1: 7, row0: 12, row1: 19 }; // reloj: hueco del péndulo

  function paintWallAndFloor(ctx, W) {
    for (var y = 0; y <= LAYOUT.wallpaper.y1; y += 1) {
      for (var x = ROOM_X0; x < W; x += 1) {
        if (((x + y) % 8 === 0 && (x - y) % 16 === 0) || ((x + y) % 8 === 4 && (x - y) % 16 === 8)) dot(ctx, "Q", x, y);
      }
    }
    var wc = LAYOUT.wainscot;
    for (var xx = wc.x0; xx < W; xx += 1) {
      dot(ctx, "H", xx, wc.rail);
      dot(ctx, "K", xx, wc.shadow);
      dot(ctx, "K", xx, wc.line);
      for (var yy = wc.panel[0]; yy <= wc.panel[1]; yy += 1) {
        if ((xx - wc.x0) % wc.stile === 0 || yy === wc.panel[0] || yy === wc.panel[1]) dot(ctx, "Q", xx, yy);
      }
    }
    ctx.fillStyle = PALETTE.p;
    ctx.fillRect(0, LAYOUT.floor, W, 1);
    ctx.fillStyle = PALETTE.P;
    ctx.fillRect(0, LAYOUT.floor + 1, W, HEIGHT - LAYOUT.floor - 1);
    var ft = LAYOUT.floorUnderText;
    for (var fx = 0; fx <= ft.x1; fx += 1) {
      for (var fy = LAYOUT.floor; fy < HEIGHT; fy += 1) {
        if (fx >= ft.fade[0] && (fx + fy) % 2 === 1) continue; // a cuadros con el suelo normal
        dot(ctx, fy === LAYOUT.floor ? ft.line : ft.base, fx, fy);
      }
    }
  }

  function paintFurniture(ctx, L) {
    var g = LAYOUT.decor.group;
    drawSprite(ctx, LAYOUT.jamb.sprite, LAYOUT.jamb.x, LAYOUT.jamb.y);
    if (L.grupo !== null) {
      drawSprite(ctx, "cuadro", L.cuadro, g.cuadro.y);
      drawSprite(ctx, "sillon", L.sillon, g.sillon.y);
    }
    if (L.velador !== null) {
      drawSprite(ctx, "velador", L.velador, g.velador.y);
      var top = g.velador.y - spriteData("velador").ay;
      FLAME_PIXELS.forEach(function (p) { ctx.clearRect(L.velador + p[0], top + p[1], 1, 1); });
    }
    if (L.reloj !== null) paintClock(ctx, L);
  }

  function paintClock(ctx, L) {
    drawSprite(ctx, "reloj", L.reloj, LAYOUT.decor.reloj.y);
    var clockTop = LAYOUT.decor.reloj.y - spriteData("reloj").ay;
    ctx.fillStyle = PALETTE.K;
    ctx.fillRect(L.reloj + PENDULUM_HOLE.col0, clockTop + PENDULUM_HOLE.row0,
      PENDULUM_HOLE.col1 - PENDULUM_HOLE.col0 + 1, PENDULUM_HOLE.row1 - PENDULUM_HOLE.row0 + 1);
    drawSprite(ctx, "ratonera", L.hole, AMB.mouseHole.y);
  }

  function roomCanvas(L) {
    if (roomCache[L.W]) return roomCache[L.W];
    var canvas = document.createElement("canvas");
    canvas.width = L.W;
    canvas.height = HEIGHT;
    var ctx = canvas.getContext("2d");
    paintWallAndFloor(ctx, L.W);
    paintFurniture(ctx, L);
    roomCache[L.W] = canvas;
    return canvas;
  }

  /* ---------- Sucesos: tabla y programación ---------- */

  function between(random, range) {
    return range[0] + random() * (range[1] - range[0]);
  }

  function side(random) {
    return random() < 0.5 ? 1 : -1;
  }

  function flightY(random) {
    return Math.round(between(random, [AMB.flight.y0, AMB.flight.y1]));
  }

  /* Cruce del vidrio a `speed` px/s con un sprite de ancho `w`. */
  function crossing(random, w, speed, extra) {
    var data = { dir: side(random), y: flightY(random), w: w, speed: speed, duration: ((GLASS.x1 - GLASS.x0 + 1) + w + 2) / speed * SECOND };
    return Object.assign(data, extra || {});
  }

  /* zone: sitio que ocupa (nunca dos a la vez en el mismo); bands: franjas en que puede salir;
   * every: intervalo en ms (o función de la entrada); working: solo con trabajo en marcha;
   * dry: no sale con lluvia; begin: datos al empezar (duración incluida). */
  var EVENTS = {
    avion: { zone: "cielo", bands: ["noche"], every: [3 * MINUTE, 5 * MINUTE], dry: false,
      begin: function (r) { return crossing(r, 6, 5); } },
    pajaros: { zone: "cielo", bands: ["dia", "intermedia"], every: [2 * MINUTE, 4 * MINUTE], dry: true,
      begin: function (r) { return crossing(r, 14, 8); } },
    fugaz: { zone: "cielo", bands: ["noche"], every: [5 * MINUTE, 10 * MINUTE], dry: true,
      begin: function (r) {
        return { dir: side(r), x: Math.round(between(r, [14, 58])), y: Math.round(between(r, [2, 6])), duration: 900 };
      } },
    globo: { zone: "cielo", bands: ["dia"], every: [12 * MINUTE, 18 * MINUTE], dry: true,
      begin: function (r) {
        return r() < 0.5 ? crossing(r, 16, 1.2, { sprite: "dirigible" }) : crossing(r, 7, 0.8, { sprite: "globo", y: 12 });
      } },
    destello: { zone: "torre", bands: ["dia"], every: [1 * MINUTE, 2 * MINUTE], dry: true,
      begin: function (r) { return { y: Math.round(between(r, [AMB.glint.y0, AMB.glint.y1])), duration: 600 }; } },
    fuegos: { zone: "cielo", bands: ["noche"], dry: true,
      every: function (input) { return festiveNight(input.date) ? [3 * SECOND, 8 * SECOND] : [40 * MINUTE, 80 * MINUTE]; },
      begin: function (r) {
        var colors = ["C", "O", "G", "W", "L"];
        return { x: Math.round(between(r, [8, 58])), y: Math.round(between(r, [5, 11])), // lejos de la luna
          color: colors[Math.floor(r() * colors.length)], duration: 1800 };
      } },
    helicoptero: { zone: "cielo", bands: ["noche"], every: [8 * MINUTE, 12 * MINUTE], dry: false,
      begin: function (r) { return crossing(r, 10, 4, { y: Math.round(between(r, [4, 6])) }); } },
    lluvia: { zone: "vidrio", bands: null, every: [60 * MINUTE, 120 * MINUTE], dry: false,
      begin: function (r) { return { seed: Math.floor(r() * 1e6), duration: between(r, [4 * MINUTE, 6 * MINUTE]) }; } },
    policia: { zone: "jamba", bands: null, every: [4 * MINUTE, 8 * MINUTE], working: true,
      begin: function () { return { duration: 6700 }; } },
    mosca: { zone: "cuadro", bands: null, every: [2 * MINUTE, 3 * MINUTE],
      begin: function (r) { return { from: r(), to: r(), duration: 11000 }; } },
    polilla: { zone: "velador", bands: ["noche"], every: [3 * MINUTE, 5 * MINUTE],
      begin: function () { return { duration: 12000 }; } },
    gato: { zone: "suelo", also: "jamba", bands: null, every: [10 * MINUTE, 15 * MINUTE],
      begin: function (r) { return { sit: between(r, [20 * SECOND, 30 * SECOND]), duration: 0 }; } },
    ojos: { zone: "cuadro", bands: null, every: [6 * MINUTE, 10 * MINUTE],
      begin: function () { return { duration: 3000 }; } },
    raton: { zone: "zocalo", bands: null, every: [8 * MINUTE, 12 * MINUTE],
      begin: function () { return { duration: 6600 }; } },
    corriente: { zone: "velador", bands: null, every: [4 * MINUTE, 6 * MINUTE],
      begin: function (r) { return { candle: Math.floor(r() * AMB.candles.length), duration: 2200 }; } },
    campanada: { zone: "reloj", bands: null, every: null, // a cada hora en punto
      begin: function (r, input) {
        var strokes = input.date.getHours() % 12 || 12;
        return { strokes: strokes, duration: strokes * 600 + 2400 };
      } },
  };

  var CAT_SPEED = 12; // px/s
  var CAT_JUMP_MS = 600;

  /* Lo que cada suceso del salón necesita en el reparto de layoutFor (si falta, no sale). */
  var NEEDS = { policia: "police", mosca: "grupo", ojos: "grupo", gato: "grupo", polilla: "velador",
    corriente: "velador", raton: "reloj", campanada: "reloj" };

  function fitsLayout(name, L) {
    var need = NEEDS[name];
    return !need || (need === "police" ? L.police : L[need] !== null);
  }

  /* El gato entra por la jamba, salta al sillón, se sienta y se va por donde vino. */
  function catTimeline(L, sit) {
    var start = ROOM_X0 - 13, front = L.sillon - 8;
    var walk = (front - start) / CAT_SPEED * SECOND;
    return { start: start, front: front, walk: walk, sit: sit, total: walk * 2 + CAT_JUMP_MS * 2 + sit };
  }

  function zonesOf(name) {
    var def = EVENTS[name];
    return def.also ? [def.zone, def.also] : [def.zone];
  }

  function intervalOf(name, input) {
    var every = EVENTS[name].every;
    return typeof every === "function" ? every(input) : every;
  }

  function create(options) {
    if (!options || typeof options.random !== "function") {
      throw new Error("LadronAmbiente.create necesita { random }: una función que dé números en [0, 1).");
    }
    var random = options.random;
    var next = {};
    var active = [];
    var lastChime = null;
    var started = false;

    function isActive(name) {
      return active.some(function (ev) { return ev.name === name; });
    }

    function zoneBusy(name) {
      var zones = zonesOf(name);
      return active.some(function (ev) {
        return zonesOf(ev.name).some(function (z) { return zones.indexOf(z) >= 0; });
      });
    }

    function begin(name, input) {
      var data = EVENTS[name].begin(random, input);
      if (name === "gato") data.duration = catTimeline(layoutFor(input.W), data.sit).total;
      var ev = Object.assign({ name: name, start: input.now }, data);
      active.push(ev);
      return ev;
    }

    function allowed(name, input) {
      var def = EVENTS[name];
      if (def.bands && def.bands.indexOf(bandFor(input.date.getHours())) < 0) return false;
      if (def.working && !input.working) return false;
      if (def.dry && isActive("lluvia")) return false;
      return fitsLayout(name, layoutFor(input.W));
    }

    function schedule(name, input) {
      var range = intervalOf(name, input);
      if (range) next[name] = input.now + between(random, range);
    }

    function retire(input) {
      active = active.filter(function (ev) { return input.now < ev.start + ev.duration; });
    }

    function scareMouse(input) {
      active.forEach(function (ev) {
        if (ev.name === "raton" && input.thiefMoving && ev.fleeAt === undefined && input.now - ev.start > 300) {
          ev.fleeAt = input.now;
          ev.duration = input.now - ev.start + 300;
        }
      });
    }

    function chime(input) {
      var d = input.date;
      if (d.getMinutes() !== 0 || d.getSeconds() >= CHIME_WINDOW_S) return;
      var key = d.getFullYear() + "-" + d.getMonth() + "-" + d.getDate() + "-" + d.getHours();
      if (key === lastChime) return;
      lastChime = key;
      if (!fitsLayout("campanada", layoutFor(input.W))) return;
      endZone("campanada");
      begin("campanada", input);
    }

    function endZone(name) {
      var zones = zonesOf(name);
      active = active.filter(function (ev) {
        return !zonesOf(ev.name).some(function (z) { return zones.indexOf(z) >= 0; });
      });
    }

    /* Retira lo que acabó, asusta al ratón, toca la hora y arranca lo que toque. */
    function update(input) {
      if (!started) {
        Object.keys(EVENTS).forEach(function (name) { schedule(name, input); });
        started = true;
      }
      retire(input);
      scareMouse(input);
      chime(input);
      Object.keys(next).forEach(function (name) {
        if (input.now < next[name]) return;
        if (!allowed(name, input)) { schedule(name, input); return; }
        if (zoneBusy(name)) { next[name] = input.now + between(random, ZONE_RETRY); return; }
        begin(name, input);
        schedule(name, input);
      });
    }

    /* Para el banco: arranca un suceso ya, quitando lo que ocupe su sitio.
     * Devuelve null si su pieza no cabe a este W. */
    function trigger(name, input) {
      if (!EVENTS[name]) throw new Error("Suceso desconocido: " + name + ". Los hay: " + Object.keys(EVENTS).join(", "));
      if (!fitsLayout(name, layoutFor(input.W))) return null;
      endZone(name);
      return Object.assign({}, begin(name, input));
    }

    function snapshot() {
      return active.map(function (ev) { return Object.assign({}, ev); });
    }

    function draw(ctx, input) {
      paint(ctx, input, input.reducedMotion ? [] : active);
    }

    return { update: update, trigger: trigger, active: snapshot, draw: draw, next: function () { return Object.assign({}, next); } };
  }

  /* ---------- Pintado del ventanal ---------- */

  var STARS = null;
  var LIGHTS = null;

  function starPixels() {
    if (!STARS) STARS = spritePixels("ventanal.estrellas");
    return STARS;
  }

  function lightPixels() {
    if (!LIGHTS) {
      LIGHTS = spritePixels("ventanal.luces.noche", "C").map(function (p, i) {
        return Object.assign({ threshold: hash(i * 7 + 3) }, p);
      });
    }
    return LIGHTS;
  }

  function layer(band, kind) {
    return "ventanal." + kind + "." + band;
  }

  function cloudLayers(band) {
    return LAYOUT.window.layers[band].filter(function (l) { return l.sprite.indexOf(".nube.") > 0; });
  }

  var RAIN_GREY = {
    dia: { W: "p", s: "P" },
    intermedia: { M: "P", R: "p", C: "p", O: "p" },
    noche: { I: "P", A: "p" },
  };

  function drift(baseX, w, offset) {
    var span = GLASS.x1 + 2 + w;
    return (((baseX + w + offset) % span) + span) % span - w;
  }

  function paintClouds(ctx, wx, band, now, raining) {
    var remap = raining ? RAIN_GREY[band] : null;
    cloudLayers(band).forEach(function (l, i) {
      var speed = (AMB.clouds[i] || AMB.clouds[0]).speed;
      var w = spriteData(l.sprite).w;
      drawSprite(ctx, l.sprite, wx + drift(l.x, w, Math.floor(now * speed / SECOND)), WINDOW_Y + l.y, false, remap);
    });
    if (!raining) return;
    AMB.rainClouds.forEach(function (c, i) {
      var name = "ventanal.nube." + c.sprite + "." + band;
      var w = spriteData(name).w;
      drawSprite(ctx, name, wx + drift(c.x, w, Math.floor(now * AMB.clouds[i % AMB.clouds.length].speed / SECOND)), WINDOW_Y + c.y, false, remap);
    });
  }

  function paintStars(ctx, wx, now) {
    var tick = Math.floor(now / 400);
    starPixels().forEach(function (s, i) {
      var beat = (tick + i * 5) % 13;
      if (beat === 0) return;
      var ch = s.ch === "W" && beat === 6 ? "p" : s.ch;
      dot(ctx, ch, wx + s.x, WINDOW_Y + s.y);
    });
  }

  function sunPosition(minutes) {
    var evening = minutes >= 12 * 60;
    var k = evening ? (minutes - 19 * 60) / 120 : (8 * 60 - minutes) / 120; // 0 alto, 1 tras la cúpula
    k = Math.max(0, Math.min(1, k));
    var a = AMB.sunPath.from, b = AMB.sunPath.to;
    return { x: Math.round(a.x + (b.x - a.x) * k), y: Math.round(a.y + (b.y - a.y) * k) };
  }

  function paintSunOrMoon(ctx, wx, band, input, raining) {
    if (band === "noche") {
      drawSprite(ctx, "luna." + moonFrame(input.date), wx + AMB.moon.x, WINDOW_Y + AMB.moon.y);
      return;
    }
    if (raining && band === "dia") return;
    var base = LAYOUT.window.layers[band].filter(function (l) { return l.sprite.indexOf(".sol.") > 0; })[0];
    var pos = band === "dia" ? base : sunPosition(minuteOfDay(input.date));
    drawSprite(ctx, layer(band, "sol"), wx + pos.x, WINDOW_Y + pos.y);
  }

  function paintCity(ctx, wx, band) {
    ["lejos", "torres", "cerca"].forEach(function (kind) { drawSprite(ctx, layer(band, kind), wx, WINDOW_Y + 31); });
    if (band === "dia") drawSprite(ctx, "ventanal.luces.dia", wx, WINDOW_Y + 31);
  }

  function paintLights(ctx, wx, band, input) {
    if (band === "dia") return;
    var lit = litFraction(minuteOfDay(input.date));
    lightPixels().forEach(function (p) {
      if (p.threshold < lit) dot(ctx, p.ch, wx + p.x, WINDOW_Y + p.y);
    });
    if (input.now % AMB.beacon.period < AMB.beacon.on) dot(ctx, "C", wx + AMB.beacon.x, WINDOW_Y + AMB.beacon.y);
  }

  /* x de un viajero que cruza el vidrio, relativo al ventanal. */
  function travelX(ev, t) {
    var run = t / SECOND * ev.speed;
    return ev.dir > 0 ? GLASS.x0 - ev.w + run : GLASS.x1 + 1 - run;
  }

  var SKY_PAINTERS = {
    avion: function (ctx, wx, ev, t, now) {
      drawSprite(ctx, "avion." + (Math.floor(now / 500) % 2), wx + travelX(ev, t), WINDOW_Y + ev.y, ev.dir < 0);
    },
    pajaros: function (ctx, wx, ev, t) {
      drawSprite(ctx, "pajaros." + (Math.floor(t / 250) % 2), wx + travelX(ev, t), WINDOW_Y + ev.y, ev.dir < 0);
    },
    globo: function (ctx, wx, ev, t) {
      var bob = ev.sprite === "globo" ? Math.round(Math.sin(t / 2000)) : 0;
      drawSprite(ctx, ev.sprite, wx + travelX(ev, t), WINDOW_Y + ev.y + bob, ev.sprite === "dirigible" && ev.dir > 0);
    },
    fugaz: function (ctx, wx, ev, t) {
      var k = t / ev.duration;
      var x = ev.x + ev.dir * Math.round(k * 18);
      drawSprite(ctx, "fugaz." + (k < 0.65 ? 0 : 1), wx + x, WINDOW_Y + ev.y + Math.round(k * 6), ev.dir < 0);
    },
    fuegos: function (ctx, wx, ev, t) {
      if (t < 500) {
        var y = Math.round(GLASS.y1 - (GLASS.y1 - ev.y) * t / 500);
        dot(ctx, "L", wx + ev.x, WINDOW_Y + y);
        dot(ctx, "b", wx + ev.x, WINDOW_Y + y + 1);
        return;
      }
      var frame = Math.min(3, Math.floor((t - 500) / 325));
      drawSprite(ctx, "fuegos." + frame, wx + ev.x, WINDOW_Y + ev.y, false, { W: ev.color });
    },
  };

  function paintSky(ctx, wx, events, now) {
    events.forEach(function (ev) {
      var painter = SKY_PAINTERS[ev.name];
      if (painter) painter(ctx, wx, ev, now - ev.start, now);
    });
  }

  /* Foco del helicóptero: un cono punteado que barre la ciudad. */
  function paintSearchlight(ctx, wx, lampX, lampY, now) {
    var sweep = Math.sin(now / 1500) * 14;
    for (var y = lampY + 1; y <= GLASS.y1; y += 1) {
      var k = (y - lampY) / (GLASS.y1 - lampY);
      var cx = lampX + sweep * k, half = 0.5 + k * 2.5;
      for (var x = Math.ceil(cx - half); x <= Math.floor(cx + half); x += 1) {
        var edge = x === Math.ceil(cx - half) || x === Math.floor(cx + half);
        if ((x + 2 * y) % 3 === 0) dot(ctx, edge ? "b" : "L", wx + x, WINDOW_Y + y);
      }
    }
  }

  function paintNear(ctx, wx, events, now) {
    events.forEach(function (ev) {
      var t = now - ev.start;
      if (ev.name === "helicoptero") {
        var x = travelX(ev, t);
        paintSearchlight(ctx, wx, Math.round(x) + 5, ev.y, now);
        drawSprite(ctx, "helicoptero." + (Math.floor(now / 90) % 2), wx + x, WINDOW_Y + ev.y, ev.dir < 0);
      } else if (ev.name === "destello") {
        drawSprite(ctx, "destello." + Math.min(2, Math.floor(t / 200)), wx + AMB.glint.x, WINDOW_Y + ev.y);
      }
    });
  }

  var RAIN_DROPS = 12;
  var RAIN_STREAKS = 18;
  var RAIN_RAMP_MS = 20 * SECOND;

  function glassColumn(x) {
    return LAYOUT.window.mullions.indexOf(x) >= 0 ? x + 1 : x;
  }

  function paintRain(ctx, wx, ev, band, now) {
    var t = now - ev.start;
    var ramp = Math.max(0, Math.min(1, t / RAIN_RAMP_MS, (ev.duration - t) / RAIN_RAMP_MS));
    var bead = band === "dia" ? "s" : "p", trail = band === "dia" ? "p" : "P";
    var height = GLASS.y1 - GLASS.y0;
    for (var s = 0; s < Math.round(RAIN_STREAKS * ramp); s += 1) {
      var sx = GLASS.x0 + Math.floor(hash(ev.seed + s * 31) * (GLASS.x1 - GLASS.x0));
      var sy = GLASS.y0 + Math.floor((now / 30 + hash(ev.seed + s * 17) * 40) % (height + 4)) - 2;
      dot(ctx, trail, wx + sx, WINDOW_Y + sy);
      dot(ctx, trail, wx + sx, WINDOW_Y + sy + 1);
    }
    for (var d = 0; d < Math.round(RAIN_DROPS * ramp); d += 1) {
      var x = glassColumn(GLASS.x0 + Math.floor(hash(ev.seed + d * 13) * (GLASS.x1 - GLASS.x0)));
      var period = 2500 + hash(ev.seed + d * 7) * 3000;
      var k = ((now + hash(ev.seed + d * 3) * period) % period) / period;
      var y0 = GLASS.y0 + 1 + Math.floor(hash(ev.seed + d * 5) * 10);
      var slide = k < 0.4 ? 0 : Math.pow((k - 0.4) / 0.6, 2);
      var y = Math.round(y0 + slide * (GLASS.y1 - y0));
      if (slide > 0) dot(ctx, trail, wx + x, WINDOW_Y + y - 1);
      dot(ctx, bead, wx + x, WINDOW_Y + y);
    }
  }

  function paintWindow(ctx, L, input, events) {
    var band = bandFor(input.date.getHours());
    var wx = L.windowX, now = input.now;
    var rain = events.filter(function (ev) { return ev.name === "lluvia"; })[0];
    ctx.save();
    ctx.beginPath();
    ctx.rect(wx + GLASS.x0, WINDOW_Y + GLASS.y0, GLASS.x1 - GLASS.x0 + 1, GLASS.y1 - GLASS.y0 + 1);
    ctx.clip();
    drawSprite(ctx, layer(band, "cielo"), wx, WINDOW_Y + 31);
    if (band === "noche") paintStars(ctx, wx, now);
    paintSunOrMoon(ctx, wx, band, input, Boolean(rain));
    paintClouds(ctx, wx, band, now, Boolean(rain));
    paintSky(ctx, wx, events, now);
    paintCity(ctx, wx, band);
    paintLights(ctx, wx, band, input);
    paintNear(ctx, wx, events, now);
    if (rain) paintRain(ctx, wx, rain, band, now);
    ctx.restore();
    drawSprite(ctx, "ventanal.marco", wx, WINDOW_Y + 31);
  }

  /* ---------- Pintado del salón ---------- */

  function paintPendulum(ctx, L, now) {
    var s = Math.sin(2 * Math.PI * now / AMB.pendulum.period);
    var frame = s < -0.5 ? 0 : (s > 0.5 ? 2 : 1);
    drawSprite(ctx, "pendulo." + frame, L.reloj + AMB.pendulum.dx, AMB.pendulum.bottom);
  }

  var FLICKER = [0, 0, 1, 0, 2, 0, 0, 3, 0, 1];

  function flameFrame(candle, now) {
    return FLICKER[Math.floor(hash(Math.floor(now / (140 + candle * 37)) * 3 + candle) * FLICKER.length)];
  }

  function paintFlames(ctx, L, now, draft) {
    AMB.candles.forEach(function (c, i) {
      var x = L.velador + c.dx, y = c.y;
      var frame = flameFrame(i, now);
      if (draft) {
        var t = now - draft.start;
        if (t < 500) frame = 2;
        if (i === draft.candle && t >= 500 && t < 1900) { drawSprite(ctx, "llama.apagada", x, y); return; }
        if (i === draft.candle && t >= 1900) frame = 1;
      }
      drawSprite(ctx, "llama." + frame, x, y);
    });
  }

  var POLICE_STEPS = [[500, "asoma.0"], [1200, "asoma.1"], [5200, null], [6200, "asoma.1"], [6700, "esconde.0"]];

  function policeFrame(t) {
    for (var i = 0; i < POLICE_STEPS.length; i += 1) {
      if (t < POLICE_STEPS[i][0]) return POLICE_STEPS[i][1] || "prismaticos." + (Math.floor(t / 400) % 2);
    }
    return null;
  }

  function catPose(L, ev, t) {
    var c = catTimeline(L, ev.sit);
    var seatX = L.sillon + AMB.seat.dx, seatY = AMB.seat.y, floor = LAYOUT.floor;
    var frame = "gato.andar." + (Math.floor(t / 150) % 4);
    if (t < c.walk) return { sprite: frame, x: c.start + t / SECOND * CAT_SPEED, y: floor, flip: false };
    t -= c.walk;
    if (t < CAT_JUMP_MS) return jumpPose(c.front, floor, seatX, seatY, t / CAT_JUMP_MS, false);
    t -= CAT_JUMP_MS;
    if (t < c.sit) return { sprite: "gato.sentado." + (Math.floor(t / 700) % 3 === 2 ? 1 : 0), x: seatX, y: seatY, flip: false };
    t -= c.sit;
    if (t < CAT_JUMP_MS) return jumpPose(seatX, seatY, c.front, floor, t / CAT_JUMP_MS, true);
    t -= CAT_JUMP_MS;
    return { sprite: frame, x: c.front - t / SECOND * CAT_SPEED, y: floor, flip: true };
  }

  function jumpPose(x0, y0, x1, y1, k, flip) {
    var lift = Math.sin(Math.PI * k) * 6;
    return { sprite: "gato.salto", x: x0 + (x1 - x0) * k, y: y0 + (y1 - y0) * k - lift, flip: flip };
  }

  function mouseSprite(ev, t) {
    if (ev.fleeAt !== undefined && t > ev.fleeAt - ev.start + 120) return null;
    if (ev.fleeAt !== undefined) return { name: "raton.asoma.0", dx: 0 };
    if (t < 600) return { name: "raton.asoma.0", dx: 0 };
    if (t < 3000) return { name: "raton.asoma." + (Math.floor(t / 300) % 2), dx: 0 };
    if (t < 6000) return { name: "raton.fuera." + (Math.floor(t / 400) % 2), dx: 3 };
    return { name: "raton.asoma.0", dx: 0 };
  }

  function flyPose(L, ev, t) {
    var perch = { x: L.cuadro + AMB.perch.dx, y: AMB.perch.y };
    var span = L.windowX - ROOM_X0;
    var from = { x: ROOM_X0 + 6 + ev.from * span, y: -2 }, to = { x: ROOM_X0 + 6 + ev.to * span, y: -3 };
    var wings = "mosca.vuela." + (Math.floor(t / 60) % 2);
    if (t < 3000) return wobble(from, perch, t / 3000, t, wings);
    if (t < 8000) return { sprite: "mosca.posada." + (Math.floor(t / 250) % 4 === 3 ? 1 : 0), x: perch.x, y: perch.y };
    return wobble(perch, to, (t - 8000) / 3000, t, wings);
  }

  function wobble(a, b, k, t, sprite) {
    var fade = Math.sin(Math.PI * k);
    return { sprite: sprite, x: a.x + (b.x - a.x) * k + Math.sin(t / 120) * 3 * fade, y: a.y + (b.y - a.y) * k + Math.cos(t / 90) * 2 * fade };
  }

  function mothPose(L, t) {
    var cx = L.velador + AMB.moth.dx, cy = AMB.moth.y;
    var a = t / 600;
    var orbit = { x: cx + Math.cos(a) * AMB.moth.rx, y: cy + Math.sin(2 * a) * AMB.moth.ry };
    var k = t < 1500 ? 1 - t / 1500 : (t > 10500 ? (t - 10500) / 1500 : 0);
    return { x: orbit.x, y: orbit.y - k * 24, frame: Math.floor(t / 120) % 2 }; // baja y sube en vertical
  }

  function paintNotes(ctx, L, ev, now) {
    var t = now - ev.start;
    for (var i = 0; i < ev.strokes; i += 1) {
      var age = t - i * 600;
      if (age < 0 || age > 2400) continue;
      var k = age / 2400;
      var x = L.reloj + AMB.chime.dx + (i % 2 ? 1 : -1) * Math.round(k * 4) - 1;
      drawSprite(ctx, "nota." + (i % 2), x, AMB.chime.y - Math.round(k * AMB.chime.rise));
    }
  }

  var ROOM_PAINTERS = {
    policia: function (ctx, L, ev, t) {
      var frame = policeFrame(t);
      if (frame) drawSprite(ctx, "policia." + frame, LAYOUT.police.x, LAYOUT.police.y);
    },
    ojos: function (ctx, L, ev, t) {
      if (t > 300 && t < 2700) drawSprite(ctx, "retrato.ojos.0", L.cuadro + AMB.eyes.dx, AMB.eyes.y);
    },
    gato: function (ctx, L, ev, t) {
      var pose = catPose(L, ev, t);
      drawSprite(ctx, pose.sprite, pose.x, pose.y, pose.flip);
    },
    raton: function (ctx, L, ev, t) {
      var m = mouseSprite(ev, t);
      if (m) drawSprite(ctx, m.name, L.hole + m.dx, AMB.mouseHole.y);
    },
    mosca: function (ctx, L, ev, t) {
      var pose = flyPose(L, ev, t);
      drawSprite(ctx, pose.sprite, pose.x, pose.y);
    },
    polilla: function (ctx, L, ev, t) {
      var pose = mothPose(L, t);
      drawSprite(ctx, "polilla." + pose.frame, pose.x, pose.y);
    },
    campanada: function (ctx, L, ev, t, now) { paintNotes(ctx, L, ev, now); },
  };

  function paintRoom(ctx, L, input, events) {
    var now = input.now;
    var draft = events.filter(function (ev) { return ev.name === "corriente"; })[0] || null;
    ctx.save();
    ctx.beginPath();
    ctx.rect(ROOM_X0, 0, L.roomX1 - ROOM_X0 + 1, HEIGHT);
    ctx.clip();
    if (L.reloj !== null) paintPendulum(ctx, L, now);
    if (L.velador !== null) paintFlames(ctx, L, now, draft);
    events.forEach(function (ev) {
      var painter = ROOM_PAINTERS[ev.name];
      if (painter && fitsLayout(ev.name, L)) painter(ctx, L, ev, now - ev.start, now);
    });
    ctx.restore();
  }

  /* Pinta la franja en coordenadas lógicas (el llamante fija la escala del ctx). */
  function paint(ctx, input, events) {
    var L = layoutFor(input.W);
    var frozen = input.reducedMotion ? Object.assign({}, input, { now: 0 }) : input;
    events = events.filter(function (ev) { return frozen.now >= ev.start && frozen.now < ev.start + ev.duration; });
    ctx.imageSmoothingEnabled = false;
    /* La pared es transparente (se ve el fondo del lienzo): sin borrar, lo que
     * pintó el fotograma anterior donde ahora no hay nada quedaría como estela. */
    ctx.clearRect(0, 0, L.W, HEIGHT);
    ctx.drawImage(roomCanvas(L), 0, 0);
    paintWindow(ctx, L, frozen, events);
    paintRoom(ctx, L, frozen, events);
  }

  window.LadronAmbiente = {
    MIN_W: MIN_W,
    MAX_W: MAX_W,
    HEIGHT: HEIGHT,
    SCALE: SCALE,
    EVENTS: Object.keys(EVENTS),
    bandFor: bandFor,
    moonPhase: moonPhase,
    moonFrame: moonFrame,
    festiveNight: festiveNight,
    litFraction: litFraction,
    widthFor: widthFor,
    layoutFor: layoutFor,
    create: create,
  };
}());

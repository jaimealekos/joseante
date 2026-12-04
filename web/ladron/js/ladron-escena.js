/* Escena del ladrón: coreografía y pintado en un canvas lógico de 160 x 48.
 *
 * Las escenas las elige ladron-director.js; los dibujos, ladron-personaje.js y ladron-atrezo.js.
 * Sin dependencias: usa los datos de LadronPersonaje y LadronAtrezo.
 */
(function () {
  "use strict";

  var PERSONAJE = window.LadronPersonaje;
  var ATREZO = window.LadronAtrezo;
  var PERSONAJE_SPRITES = PERSONAJE.sprites;
  var ATREZO_SPRITES = ATREZO.sprites;
  var PLACES = ATREZO.places;
  var PALETTE = PERSONAJE.palette;
  var FUENTE = ATREZO.fuente;

  var WIDTH = 160;
  var HEIGHT = 48;
  var FLOOR = 45;
  var FPS_WORK = 8;
  var FPS_IDLE = 4;
  var SAFE_FLOOR = 39;

  /* Velocidad de cada forma de andar, en píxeles lógicos por segundo. */
  var SPEED = { andar: 18, puntillas: 11, correr: 32 };

  /* Carácter de vinilo según formato: FLAC, MP3 y vídeo (bobina). */
  var VINYL = {
    flac: ["O", "b"],
    mp3: ["G", "d"],
    video: ["p", "P"],
  };

  var HOME_X = 104;
  var WAIT_X = 68;
  var PLAN_X = 68;
  var SEARCH_X = 100;
  var CONVERT_X = 68;
  var TAG_X = 68;
  /* Caída del disco: un trabajo tan corto que pasa a convertir sin que el
   * ladrón llegara a sacar nada de la caja (`params.drop`). El disco (o la
   * bobina) cae del cielo sobre la máquina, se la frota y se pone a convertir. */
  var DROP_FALL_MS = 650;
  var DROP_CHEER_MS = 700;
  var DROP_FROM_Y = -1; // fila inferior del disco al empezar: fuera del lienzo
  var DROP_WORK_MS = 3600000; // la máquina sigue hasta que cambie la escena
  var TURN_X = 128;
  var SACK_X = 103;
  var DOOR_X = 110;
  /* Bajando: plantado ante la puerta abierta, la mano llega a los estantes. */
  var REACH_X = 107;
  var REACH_MS = 1500;
  var CARRY_TURN_MS = 250;
  var LONG_PLAN_TRACKS = 20;
  var VARIATION_HOLD_MS = 3000;
  var HIDE_HOLD_MS = 4000;
  /* Esconderse: sale por el margen derecho (con el sprite entero fuera del
   * lienzo) y vuelve a asomar por él, con medio cuerpo dentro. */
  var EXIT_X = 174;
  var PEEK_X = 161;
  var PEEK_MS = 1000;
  var NOTE_X = 42;

  /* Puerta de la caja: se entra y se sale por (112, suelo) y (118, suelo de la caja). */
  var SAFE_OUT_X = 112;
  var SAFE_IN_X = 118;
  /* Sitio para abrir (gira la rueda con el estetoscopio) y para cerrar la caja. */
  var OPEN_X = SEARCH_X;
  var CLOSE_X = HOME_X;
  var WHEEL_MS = 500;
  var DOOR_MS = 600;
  var DOOR_SETTLE_MS = 300;
  /* Plano y máquinas se ponen y se quitan agachándose en el sitio de trabajo. */
  var PROP_X = PLAN_X;
  var PROP_MS = 800;
  /* Recoger o dejar algo del suelo: se para, se agacha (rodilla en tierra,
   * mano al suelo; a mitad cambia el atrezo) y se incorpora. */
  var STOOP_MS = 200;
  var CROUCH_MS = 400;
  /* Sentado (taburete, saco, suelo): medio incorporado antes de andar o de sentarse. */
  var STAND_MS = 250;
  var SEATED = { taburete: true, periodico: true, solitario: true, mirar_techo: true, sentado_dormitar: true, dormido: true };
  /* Detrás de la caja (error, el asomo de abriendo): x hasta la que anda
   * tapado por ella para salir, o desde la que se mete, sin que el canto lo corte de golpe. */
  var BEHIND_OUT_X = 102;
  var DELIVER_MS = 700;
  var DROP_MS = 600;

  /* Punto más hondo de la caja: de ahí parte la variación más larga de bajando. */
  var DEEPEST_START = { x: 132, y: 39, flip: true };

  /* El ladrón mira a la izquierda en x 68 y alcanza 12-13 px por ese lado: el
   * plano y las máquinas terminan justo bajo su mano, lejos del saco (x 81-94). */
  var PLAN_ABIERTO_X = 40;
  var PLAN_LARGO_X = 29;
  var PRESS_X = 44;
  var MOVIOLA_X = 40;

  /* ---------- Sprites ---------- */

  var frameCounts = {};

  function countFrames(name) {
    if (frameCounts[name] !== undefined) return frameCounts[name];
    var count = 0;
    while (PERSONAJE_SPRITES[name + "." + count] || ATREZO_SPRITES[name + "." + count]) count += 1;
    frameCounts[name] = count;
    return count;
  }

  function spriteAt(name, frame) {
    return PERSONAJE_SPRITES[name + "." + frame] || ATREZO_SPRITES[name + "." + frame]
      || PERSONAJE_SPRITES[name] || ATREZO_SPRITES[name]
      || PERSONAJE_SPRITES[name + ".0"] || ATREZO_SPRITES[name + ".0"] || null;
  }

  function colorOf(char, format) {
    if (char === "V") char = (VINYL[format] || VINYL.flac)[0];
    else if (char === "v") char = (VINYL[format] || VINYL.flac)[1];
    return PALETTE[char] || null;
  }

  function paintWith(ctx, sprite, x, y, flip, format) {
    if (!sprite) return null;
    var ax = flip ? sprite.w - 1 - sprite.ax : sprite.ax;
    var left = Math.round(x - ax);
    var top = Math.round(y - sprite.ay);
    for (var row = 0; row < sprite.h; row += 1) {
      var line = sprite.rows[row];
      for (var col = 0; col < sprite.w; col += 1) {
        var char = line.charAt(flip ? sprite.w - 1 - col : col);
        if (char === ".") continue;
        var color = colorOf(char, format);
        if (!color) continue;
        ctx.fillStyle = color;
        ctx.fillRect(left + col, top + row, 1, 1);
      }
    }
    return { left: left, top: top, right: left + sprite.w - 1, bottom: top + sprite.h - 1 };
  }

  function paintSprite(ctx, name, frame, x, y, flip, format) {
    return paintWith(ctx, spriteAt(name, frame), x, y, flip, format);
  }

  /* El atrezo tiene `prensa` y `moviola` con el mismo nombre que acciones del
   * personaje; el decorado debe salir siempre de LadronAtrezo. */
  function paintAtrezo(ctx, name, frame, x, y, flip, format) {
    var sprite = ATREZO_SPRITES[name + "." + frame] || ATREZO_SPRITES[name] || ATREZO_SPRITES[name + ".0"];
    return paintWith(ctx, sprite, x, y, flip, format);
  }

  function frameIndex(name, time, milliseconds) {
    var frames = countFrames(name) || 1;
    return Math.floor(Math.max(0, time) / milliseconds) % frames;
  }

  /* ---------- Líneas de tiempo ---------- */

  function Builder(fps) {
    this.fps = fps;
    this.time = 0;
    this.clips = [];
    this.x = HOME_X;
    this.y = FLOOR;
    this.flip = false;
  }

  Builder.prototype.at = function (x, y, flip) {
    this.x = x;
    this.y = y;
    if (flip !== undefined) this.flip = flip;
    return this;
  };

  Builder.prototype.hold = function (ms, sprite, options) {
    options = options || {};
    this.clips.push({
      start: this.time, end: this.time + ms, sprite: sprite,
      x0: this.x, y0: this.y, x1: this.x, y1: this.y,
      flip: this.flip, once: !!options.once, holdFrame: options.holdFrame,
    });
    this.time += ms;
    return this;
  };

  Builder.prototype.move = function (sprite, x, y, speed, options) {
    options = options || {};
    var dx = x - this.x;
    var dy = y - this.y;
    var distance = Math.sqrt(dx * dx + dy * dy);
    var ms = Math.max(1, Math.round((distance / speed) * 1000));
    this.clips.push({
      start: this.time, end: this.time + ms, sprite: sprite,
      x0: this.x, y0: this.y, x1: x, y1: y,
      flip: this.flip, once: !!options.once, holdFrame: options.holdFrame,
    });
    this.time += ms;
    this.x = x;
    this.y = y;
    return this;
  };

  Builder.prototype.build = function (options) {
    options = options || {};
    return {
      fps: this.fps, loop: options.loop || this.time, clamp: !!options.clamp,
      clips: this.clips.slice(), hat: options.hat || null,
    };
  };

  function evaluate(spec, time) {
    var loop = spec.loop || 1;
    var t = spec.clamp ? Math.min(time, loop) : ((time % loop) + loop) % loop;
    var clips = spec.clips;
    var clip = clips[clips.length - 1];
    for (var i = 0; i < clips.length; i += 1) {
      if (t < clips[i].end) { clip = clips[i]; break; }
    }
    var span = clip.end - clip.start;
    var local = Math.max(0, Math.min(t - clip.start, span));
    var used = span > 0 ? local / span : 1;
    var frames = countFrames(clip.sprite) || 1;
    var frame;
    if (clip.holdFrame !== undefined && clip.holdFrame !== null) frame = clip.holdFrame;
    else if (clip.once) frame = Math.min(frames - 1, Math.floor(local / (1000 / spec.fps)));
    else frame = Math.floor(local / (1000 / spec.fps)) % frames;
    return {
      sprite: clip.sprite, frame: frame,
      x: Math.round(clip.x0 + (clip.x1 - clip.x0) * used),
      y: Math.round(clip.y0 + (clip.y1 - clip.y0) * used),
      flip: clip.flip, elapsed: t,
    };
  }

  /* ---------- Coreografía ---------- */

  function idleFrames(sprite, ms) {
    var b = new Builder(FPS_IDLE);
    b.at(HOME_X, FLOOR, true);
    b.hold(ms, sprite);
    return b.build();
  }

  function workFrames(sprite, ms) {
    var b = new Builder(FPS_WORK);
    b.at(HOME_X, FLOOR, true);
    b.hold(ms, sprite);
    return b.build();
  }

  function dormitarFrames() {
    var b = new Builder(FPS_IDLE);
    b.at(HOME_X, FLOOR, true);
    b.move("andar", PLACES.saco.x, FLOOR, SPEED.andar);
    b.hold(STAND_MS, "levantarse_un_poco", { holdFrame: 0 });
    b.hold(3000 - 2 * STAND_MS, "sentado_dormitar");
    b.hold(STAND_MS, "levantarse_un_poco", { holdFrame: 0 });
    b.at(PLACES.saco.x, FLOOR, false);
    b.move("andar", HOME_X, FLOOR, SPEED.andar);
    return b.build();
  }

  function llegaFrames(params) {
    var b = new Builder(FPS_WORK);
    if ((params.notes || 0) > 0) {
      b.at(NOTE_X, FLOOR, false);
      b.hold(500, "quieto");
      b.hold(1000, "clavar_nota", { once: true });
      b.hold(500, "quieto");
    } else {
      b.at(HOME_X, FLOOR, true);
      b.hold(500, "despertar", { once: true });
      b.hold(700, "frotar_manos");
      b.hold(800, "recoger_plano", { once: true });
    }
    return b.build();
  }

  function readingBase() {
    var b = new Builder(FPS_WORK);
    b.at(PLAN_X, FLOOR, true);
    b.hold(4000, "estudiar_plano");
    return b.build();
  }

  function readingVariation(sprite) {
    var b = new Builder(FPS_WORK);
    b.at(PLAN_X, FLOOR, true);
    b.hold(4000, sprite);
    return b.build();
  }

  function waitingBase() {
    var b = new Builder(FPS_WORK);
    b.at(WAIT_X, FLOOR, false);
    b.hold(4000, "pie_impaciente");
    return b.build();
  }

  function waitingVariation(sprite) {
    var b = new Builder(FPS_WORK);
    b.at(WAIT_X, FLOOR, false);
    b.hold(4000, sprite);
    return b.build();
  }

  function reviewingFrames() {
    var b = new Builder(FPS_WORK);
    b.at(WAIT_X, FLOOR, false);
    b.hold(5000, "dos_vinilos");
    return b.build();
  }

  function searchingBase() {
    var b = new Builder(FPS_WORK);
    b.at(SEARCH_X, FLOOR, false);
    b.hold(5000, "estetoscopio");
    return b.build();
  }

  function searchingVariation(sprite) {
    var b = new Builder(FPS_WORK);
    b.at(SEARCH_X, FLOOR, false);
    b.hold(4000, sprite);
    return b.build();
  }

  function openingFrames() {
    var b = new Builder(FPS_WORK);
    b.at(HOME_X, FLOOR, false);
    b.move("andar", 112, FLOOR, SPEED.andar);
    b.hold(Math.max(0, 700 - b.time), "quieto");
    b.hold(900, "asomar", { once: true });
    b.hold(1400, "quieto");
    return b.build({ clamp: true });
  }

  function moveSprite(params) {
    if (params.speedBand === "lenta") return "puntillas";
    if (params.speedBand === "rapida") return "correr";
    return "andar";
  }

  function moveSpeed(params) {
    if (params.speedBand === "lenta") return SPEED.puntillas;
    if (params.speedBand === "rapida") return SPEED.correr;
    return SPEED.andar;
  }

  function carryingSprite(params) {
    return (params.stack || 1) > 1 ? "llevar_pila" : "llevar_vinilo";
  }

  /* Base de «bajando», siempre delante de la caja (dentro se pintaba detrás de
   * los estantes y desaparecía): se planta ante la puerta abierta, saca dos
   * vinilos del estante y los compara, se da la vuelta con el bueno, lo mete en
   * el saco, se frota las manos y vuelve a donde empezó (la posición en que lo
   * dejó la variación anterior, o HOME_X).
   * Corriendo, el gorro se le cae al arrancar: vuelve a por él y sigue con
   * `correr`, ya con el gorro puesto. */
  function downloadingBase(params, start) {
    var b = new Builder(FPS_WORK);
    var speed = moveSpeed(params);
    var walk = moveSprite(params);
    var carry = carryingSprite(params);
    var origin = start && start.y >= FLOOR ? Math.min(start.x, DOOR_X) : HOME_X;
    var hat = null;
    b.at(origin, FLOOR, false);
    if (params.speedBand === "rapida") {
      hat = { x: origin - 3, y: FLOOR };
      b.move("correr_sin_gorro", origin + 6, FLOOR, speed);
      b.at(origin + 6, FLOOR, true);
      b.move("correr_sin_gorro", hat.x, FLOOR, speed);
      b.hold(250, "quieto");
      b.at(hat.x, FLOOR, false);
    }
    if (b.x !== REACH_X) {
      b.at(b.x, FLOOR, REACH_X < b.x);
      b.move(walk, REACH_X, FLOOR, speed);
    }
    b.at(REACH_X, FLOOR, false);
    b.hold(250, "quieto");
    b.hold(REACH_MS, "dos_vinilos");
    b.at(REACH_X, FLOOR, true);
    b.hold(CARRY_TURN_MS, carry, { holdFrame: 0 });
    b.move(carry, SACK_X, FLOOR, speed);
    b.hold(700, "meter_saco", { once: true });
    b.hold(400, "frotar_manos");
    b.at(SACK_X, FLOOR, false);
    if (origin !== SACK_X) b.at(SACK_X, FLOOR, origin < SACK_X).move(walk, origin, FLOOR, speed);
    return b.build({ hat: hat });
  }

  /* Ruta andando de la posición actual a (x, y): por la puerta de la caja si
   * hay que entrar o salir de ella. */
  function routeTo(b, x, y, walk, speed) {
    if (b.y < FLOOR && y >= FLOOR) {
      if (b.x > SAFE_IN_X) walkTo(b, SAFE_IN_X, b.y, walk, speed);
      walkTo(b, SAFE_OUT_X, FLOOR, walk, speed);
    } else if (b.y >= FLOOR && y < FLOOR) {
      walkTo(b, SAFE_OUT_X, FLOOR, walk, speed);
      walkTo(b, SAFE_IN_X, SAFE_FLOOR, walk, speed);
    }
    walkTo(b, x, y, walk, speed);
  }

  function walkTo(b, x, y, walk, speed) {
    if (b.x === x && b.y === y) return;
    if (b.x !== x) b.at(b.x, b.y, x < b.x);
    b.move(walk, x, y, speed);
  }

  /* Esconderse del foco: sale andando por el margen derecho, espera fuera
   * mientras barre la luz (`sweep`), asoma por el borde como el policía de la
   * jamba y vuelve a entrar hasta los estantes. */
  function hidingVariation(start, params) {
    var b = new Builder(FPS_WORK);
    var speed = moveSpeed(params);
    var walk = moveSprite(params);
    b.at(start ? start.x : HOME_X, start ? start.y : FLOOR, false);
    routeTo(b, b.x, FLOOR, walk, speed);
    walkTo(b, EXIT_X, FLOOR, walk, speed);
    var sweep = { start: b.time, end: b.time + HIDE_HOLD_MS };
    b.at(EXIT_X, FLOOR, true);
    b.hold(HIDE_HOLD_MS, "quieto");
    b.move(walk, PEEK_X, FLOOR, speed);
    b.hold(PEEK_MS, "esconderse");
    b.move(walk, REACH_X, FLOOR, speed);
    b.hold(250, "quieto");
    var spec = b.build({ clamp: true });
    spec.sweep = sweep;
    return spec;
  }

  /* Sale de la caja (si está dentro) hasta su sitio y hace el gesto; dura el
   * paseo más el gesto, sin cortar. */
  function downloadingVariation(sprite, start, params) {
    var b = new Builder(FPS_WORK);
    var speed = moveSpeed(params);
    var walk = moveSprite(params);
    var x = start ? start.x : HOME_X;
    var y = start ? start.y : FLOOR;
    b.at(x, y, true);
    if (y < FLOOR || x > 112) {
      if (x > 118) b.move(walk, 118, y, speed);
      b.move(walk, 112, FLOOR, speed);
    }
    if (b.x !== WAIT_X) {
      b.at(b.x, FLOOR, WAIT_X < b.x);
      b.move(walk, WAIT_X, FLOOR, speed);
    }
    b.at(WAIT_X, FLOOR, true);
    b.hold(VARIATION_HOLD_MS, sprite);
    return b.build({ clamp: true });
  }

  function turnBase() {
    var b = new Builder(FPS_WORK);
    b.at(TURN_X, SAFE_FLOOR, false);
    b.hold(4000, "taburete");
    return b.build();
  }

  function turnVariation(sprite) {
    var b = new Builder(FPS_WORK);
    b.at(TURN_X, SAFE_FLOOR, false);
    b.hold(4000, sprite);
    return b.build();
  }

  function convertingBase(params) {
    var b = new Builder(FPS_WORK);
    var machine = params.kind === "video" ? "moviola" : "prensa";
    b.at(CONVERT_X, FLOOR, true);
    if (!params.drop) {
      b.hold(3000, machine);
      return b.build();
    }
    b.hold(DROP_FALL_MS, "quieto");
    b.hold(DROP_CHEER_MS, "frotar_manos");
    b.hold(DROP_WORK_MS, machine);
    return b.build({ clamp: true });
  }

  /* Disco: cae acelerado sobre la máquina y se queda encima mientras se frota
   * las manos; al ponerse a trabajar lo ha cargado. */
  function fallingDisc(params, t) {
    if (!params.drop || t >= DROP_FALL_MS + DROP_CHEER_MS) return null;
    var video = params.kind === "video";
    var landX = video ? MOVIOLA_X + 5 : PRESS_X + 3;
    var landY = FLOOR - 13;
    var used = Math.min(1, Math.max(0, t) / DROP_FALL_MS);
    return { x: landX, y: Math.round(DROP_FROM_Y + (landY - DROP_FROM_Y) * used * used) };
  }

  function taggingFrames() {
    var b = new Builder(FPS_WORK);
    b.at(TAG_X, FLOOR, true);
    b.hold(3000, "pegatina");
    return b.build();
  }

  function errorFrames() {
    var b = new Builder(FPS_WORK);
    b.at(110, FLOOR, true);
    b.hold(4000, "escondido_alarma");
    return b.build();
  }

  /* La caja ya llega cerrada: si estaba abierta, la cierra el prólogo. */
  function cancelledFrames() {
    var b = new Builder(FPS_WORK);
    b.at(HOME_X, FLOOR, false);
    b.hold(600, "soltar", { once: true });
    b.hold(1400, "sacudir_manos");
    b.hold(700, "quieto");
    /* Se ve una vez y se queda quieto: el director pasa luego a reposo. */
    return b.build({ clamp: true });
  }

  function finishedFrames(params) {
    var b = new Builder(FPS_WORK);
    var sack = sackLevel(params);
    b.at(HOME_X, FLOOR, true);
    if (params.cheer) b.hold(700, "saltar", { once: true });
    b.hold(600, "quieto");
    if (sack >= 4) {
      b.hold(700, "cargar_saco", { once: true });
      b.hold(900, "reverencia", { once: true });
      b.hold(DROP_MS, "soltar", { once: true });
    } else {
      b.hold(1200, "fruncir_contar");
    }
    b.hold(Math.max(0, 8000 - b.time), sack >= 4 ? "quieto" : "fruncir_contar");
    return b.build({ clamp: true, loop: 8000 });
  }

  var CHOREO = {
    "reposo:base": function () { return idleFrames("limar", 4000); },
    "reposo:bostezar": function () { return idleFrames("bostezar", 4000); },
    "reposo:dormitar": dormitarFrames,
    "reposo:soplar_vinilo": function () { return idleFrames("soplar_vinilo", 4000); },
    "reposo:mirar_reloj": function () { return idleFrames("mirar_reloj", 4000); },
    "reposo:silbar": function () { return idleFrames("silbar", 4000); },
    "reposo:polilla": function () { return idleFrames("seguir_polilla", 5000); },
    "dormido:base": function () { return idleFrames("dormido", 4000); },
    "llega:base": llegaFrames,
    "leyendo:base": readingBase,
    "leyendo:rascar_cabeza": function () { return readingVariation("rascar_cabeza"); },
    "leyendo:contar_dedos": function () { return readingVariation("contar_dedos"); },
    "leyendo:marcar_tiza": function () { return readingVariation("marcar_tiza"); },
    "esperando_usuario:base": waitingBase,
    "esperando_usuario:senalar": function () { return waitingVariation("senalar"); },
    "esperando_usuario:encoger_hombros": function () { return waitingVariation("encoger_hombros"); },
    "esperando_usuario:mirar_reloj": function () { return waitingVariation("mirar_reloj"); },
    "revisar:base": reviewingFrames,
    "buscando:base": searchingBase,
    "buscando:ganzua": function () { return searchingVariation("ganzua"); },
    "buscando:chuleta": function () { return searchingVariation("chuleta"); },
    "buscando:oreja": function () { return searchingVariation("oreja"); },
    "buscando:secar_sudor": function () { return searchingVariation("secar_sudor"); },
    "abriendo:base": openingFrames,
    "bajando:base": downloadingBase,
    "bajando:mirar_portada": function (params, start) { return downloadingVariation("mirar_portada", start, params); },
    "bajando:resbalar_atrapar": function (params, start) { return downloadingVariation("resbalar_atrapar", start, params); },
    "bajando:esconderse": function (params, start) { return hidingVariation(start, params); },
    "turno_soulseek:base": turnBase,
    "turno_soulseek:periodico": function () { return turnVariation("periodico"); },
    "turno_soulseek:solitario": function () { return turnVariation("solitario"); },
    "turno_soulseek:mirar_techo": function () { return turnVariation("mirar_techo"); },
    "convirtiendo:base": convertingBase,
    "etiquetando:base": taggingFrames,
    "error:base": errorFrames,
    "cancelado:base": cancelledFrames,
    "terminado:base": finishedFrames,
  };

  var specCache = {};

  function specCacheKey(scene, variation, params, start) {
    return scene + ":" + variation + "|" + (params.speedBand || "") + "|" + (params.stack || 1)
      + "|" + (params.kind || "") + "|" + ((params.notes || 0) > 0 ? 1 : 0)
      + "|" + (params.cheer ? 1 : 0) + "|" + (params.sack || 0) + "|" + (params.drop ? 1 : 0)
      + "|" + (start ? start.x + "," + start.y + "," + (start.flip ? 1 : 0) : "");
  }

  function specFor(scene, variation, params, start) {
    var key = specCacheKey(scene, variation, params, start);
    if (!specCache[key]) {
      var factory = CHOREO[scene + ":" + variation] || CHOREO[scene + ":base"] || CHOREO["reposo:base"];
      specCache[key] = factory(params || {}, start);
    }
    return specCache[key];
  }

  /* ---------- Atrezo por escena ---------- */

  function sackLevel(params) {
    return Math.max(0, Math.min(4, params.sack || 0));
  }

  function laneStates(lanes) {
    return {
      soulseek: (lanes && lanes.soulseek) || "off",
      youtube: (lanes && lanes.youtube) || "off",
      soundcloud: (lanes && lanes.soundcloud) || "off",
      bandcamp: (lanes && lanes.bandcamp) || "off",
    };
  }

  function anyLaneOn(lanes) {
    var states = laneStates(lanes);
    return states.soulseek !== "off" || states.youtube !== "off"
      || states.soundcloud !== "off" || states.bandcamp !== "off";
  }

  function shelfForSource(source) {
    if (source === "soulseek") return "soulseek";
    if (source === "bandcamp") return "bandcamp";
    if (source === "youtube" || source === "soundcloud") return "cajon";
    return null;
  }

  function polillaAt(t) {
    var u = (t % 5000) / 5000;
    return {
      x: Math.round(120 - u * 70),
      y: Math.round(16 + Math.sin(u * Math.PI * 2) * 5),
      frame: frameIndex("polilla", t, 200),
    };
  }

  function placeText(value) {
    if (value === null || value === undefined || value < 0) return "?";
    return String(Math.min(9, Number(value)));
  }

  var world = {
    safe: "cerrada", interior: false, shelf: null, wheel: null,
    pilots: { general: false, lanes: [false, false, false, false], blink: [false, false, false, false] },
    sack: 0, sackVisible: true, lata: false, sackOro: false, plano: null,
    ventanilla: false, cifra: null, prensa: false, moviola: false, humo: null,
    spark: null, chirrido: null, polilla: null, zetas: false, notaMusical: false,
    interrogacion: false, estrella: false, anicos: null, vigilante: null, disco: null,
    clavando: false, behindSafe: false, gorro: null, lamp: "swing", sirena: null,
    notas: 0, thief: null,
  };

  function resetWorld(params) {
    world.safe = "cerrada";
    world.interior = false;
    world.shelf = null;
    world.wheel = null;
    world.pilots.general = false;
    for (var i = 0; i < world.pilots.lanes.length; i += 1) {
      world.pilots.lanes[i] = false;
      world.pilots.blink[i] = false;
    }
    world.sack = sackLevel(params);
    world.sackVisible = true;
    world.lata = params.kind === "video";
    world.sackOro = !!params.flac;
    world.plano = null;
    world.ventanilla = false;
    world.cifra = null;
    world.prensa = false;
    world.moviola = false;
    world.humo = null;
    world.spark = null;
    world.chirrido = null;
    world.polilla = null;
    world.zetas = false;
    world.notaMusical = false;
    world.interrogacion = false;
    world.estrella = false;
    world.anicos = null;
    world.vigilante = null;
    world.disco = null;
    world.clavando = false;
    world.behindSafe = false;
    world.gorro = null;
    world.lamp = "swing";
    world.sirena = null;
    world.notas = Math.max(0, Math.min(5, params.notes || 0));
    world.thief = null;
  }

  /* Estado de la caja que cada escena quiere desde su primer fotograma.
   * `abriendo` la abre ella misma; las que no salen aquí, cerrada. */
  var SAFE_WANTED = { bajando: "abierta", turno_soulseek: "abierta" };
  var SAFE_ORDER = ["cerrada", "entornada", "abierta"];

  function safeWanted(scene) {
    return SAFE_WANTED[scene] || "cerrada";
  }

  /* Atrezo que el ladrón pone en el suelo para trabajar y quita al irse. */
  function propsFor(scene, params) {
    return {
      plano: scene === "leyendo" ? ((params.total || 0) > LONG_PLAN_TRACKS ? "largo" : "abierto") : null,
      prensa: scene === "convirtiendo" && params.kind !== "video",
      moviola: scene === "convirtiendo" && params.kind === "video",
    };
  }

  function sameProps(a, b) {
    return !!a.plano === !!b.plano && a.prensa === b.prensa && a.moviola === b.moviola;
  }

  function worldFor(scene, variation, thief, t, params, spec) {
    resetWorld(params);
    world.thief = thief;

    switch (scene) {
      case "reposo":
        if (variation === "dormitar") world.zetas = thief.sprite === "sentado_dormitar";
        if (variation === "polilla") world.polilla = polillaAt(t);
        if (variation === "silbar") world.notaMusical = true;
        break;

      case "dormido":
        world.lamp = "tenue";
        world.zetas = true;
        break;

      case "llega":
        world.clavando = thief.sprite === "clavar_nota";
        break;

      case "leyendo":
        world.plano = propsFor(scene, params).plano;
        break;

      case "esperando_usuario":
        world.interrogacion = true;
        if (params.place !== null && params.place !== undefined) world.cifra = placeText(params.place);
        break;

      case "revisar":
        break;

      case "buscando": {
        var lanes = laneStates(params.lanes);
        var names = ["soulseek", "youtube", "soundcloud", "bandcamp"];
        world.wheel = frameIndex("rueda", t, 700);
        world.pilots.general = anyLaneOn(params.lanes);
        for (var lane = 0; lane < names.length; lane += 1) {
          var state = lanes[names[lane]];
          world.pilots.lanes[lane] = state !== "off";
          world.pilots.blink[lane] = state === "searching";
        }
        break;
      }

      case "abriendo":
        if (t < 700) {
          world.safe = "cerrada";
          world.wheel = frameIndex("rueda", t, 120);
        } else if (t < 1700) {
          world.safe = "entornada";
          world.wheel = frameIndex("rueda", t, 120);
          world.chirrido = frameIndex("lineas_chirrido", t, 150);
          world.behindSafe = true;
        } else {
          world.safe = "abierta";
          world.interior = true;
        }
        break;

      case "bajando":
        world.safe = "abierta";
        world.interior = true;
        world.shelf = shelfForSource(params.source);
        /* Siempre delante: dentro de la caja abierta se pinta sobre los estantes. */
        if (spec && spec.sweep && t >= spec.sweep.start && t < spec.sweep.end) {
          world.vigilante = Math.round((t - spec.sweep.start) / (spec.sweep.end - spec.sweep.start) * 146);
        }
        break;

      case "turno_soulseek":
        world.safe = "abierta";
        world.interior = true;
        world.ventanilla = true;
        world.cifra = placeText(params.place);
        break;

      case "convirtiendo":
        world.disco = fallingDisc(params, t);
        var working = !params.drop || t >= DROP_FALL_MS + DROP_CHEER_MS;
        if (params.kind === "video") {
          world.moviola = true;
          world.spark = working ? frameIndex("chispa", t, 120) : null;
        } else {
          world.prensa = true;
          world.humo = working ? frameIndex("humo", t, 220) : null;
        }
        break;

      case "etiquetando":
        break;

      case "error":
        world.sirena = "fija";
        world.pilots.general = true;
        world.behindSafe = true;
        break;

      case "cancelado":
        break;

      case "terminado":
        world.sackVisible = thief.sprite !== "cargar_saco" && thief.sprite !== "reverencia";
        world.estrella = !!params.flac && sackLevel(params) >= 4 && thief.sprite !== "cargar_saco";
        break;

      default:
        break;
    }

    return world;
  }

  /* ---------- Transiciones ----------
   *
   * Al cambiar de escena o de variación, un prólogo lleva al ladrón y al
   * atrezo del estado en que quedaron al inicial de la escena nueva, andando y
   * con animación: entrega lo que lleva en brazos, recoge el plano o la
   * máquina que ya no sirven, sale de la caja si está dentro, la abre o la
   * cierra (siempre pasando por entornada), anda hasta el primer sitio de la
   * escena (entrando en la caja si hace falta) y coloca lo que la escena usa.
   * La escena empieza cuando acaba el prólogo. */

  function Prologue(from) {
    this.b = new Builder(FPS_WORK);
    this.b.at(from.x, from.y, from.flip);
    this.safe = from.safe;
    this.behind = !!from.behind;
    this.props = { plano: from.props.plano, prensa: from.props.prensa, moviola: from.props.moviola };
    this.track = [];
  }

  Prologue.prototype.record = function (start, end, extra) {
    if (end <= start) return;
    extra = extra || {};
    this.track.push({
      start: start, end: end, safe: this.safe, behind: this.behind,
      props: { plano: this.props.plano, prensa: this.props.prensa, moviola: this.props.moviola },
      chirrido: !!extra.chirrido, wheel: !!extra.wheel,
    });
  };

  Prologue.prototype.walk = function (x, y, sprite) {
    var start = this.b.time;
    if (sprite) walkTo(this.b, x, y, sprite, SPEED.andar);
    else routeTo(this.b, x, y, "andar", SPEED.andar);
    this.record(start, this.b.time);
  };

  Prologue.prototype.hold = function (ms, sprite, options, extra) {
    var start = this.b.time;
    this.b.hold(ms, sprite, options);
    this.record(start, this.b.time, extra);
  };

  Prologue.prototype.face = function (flip) {
    this.b.at(this.b.x, this.b.y, flip);
  };

  /* Se agacha de verdad (el de marcar con tiza, rodilla en tierra): a mitad
   * del agachado el atrezo pasa a `props`. */
  Prologue.prototype.swapProps = function (props) {
    this.hold(STOOP_MS, "quieto", { holdFrame: 0 });
    var start = this.b.time;
    this.b.hold(CROUCH_MS, "marcar_tiza", { holdFrame: 0 });
    this.record(start, start + CROUCH_MS / 2);
    this.props = props;
    this.record(start + CROUCH_MS / 2, this.b.time);
    this.hold(STOOP_MS, "quieto", { holdFrame: 0 });
  };

  /* Medio incorporado: entre sentado y de pie, al levantarse o al sentarse. */
  Prologue.prototype.halfStand = function () {
    this.hold(STAND_MS, "levantarse_un_poco", { holdFrame: 0 });
  };

  Prologue.prototype.deliver = function (sprite) {
    this.walk(SACK_X, FLOOR, sprite);
    this.face(this.b.x > PLACES.saco.x);
    this.hold(DELIVER_MS, "meter_saco", { once: true });
  };

  Prologue.prototype.openSafe = function () {
    this.walk(OPEN_X, FLOOR);
    this.face(false);
    if (this.safe === "cerrada") this.hold(WHEEL_MS, "estetoscopio", null, { wheel: true });
    this.safe = "entornada";
    this.hold(DOOR_MS, "quieto", null, { chirrido: true });
    this.safe = "abierta";
  };

  Prologue.prototype.closeSafe = function () {
    this.walk(CLOSE_X, FLOOR);
    this.face(false);
    if (this.safe === "abierta") this.hold(DOOR_SETTLE_MS, "quieto");
    this.safe = "entornada";
    this.hold(DOOR_MS, "quieto", null, { chirrido: true });
    this.safe = "cerrada";
    this.hold(WHEEL_MS, "frotar_manos", null, { wheel: true });
  };

  /* Lo que lleva en las manos al cortar la escena: lo mete en el saco andando
   * con ello, en vez de que desaparezca. */
  var CARRIED = {
    llevar_vinilo: "llevar_vinilo", llevar_pila: "llevar_pila", dos_vinilos: "llevar_vinilo",
    mirar_portada: "llevar_vinilo", resbalar_atrapar: "llevar_vinilo",
  };
  /* Con el saco al hombro: lo suelta en su sitio antes de nada. */
  var SACK_ON_SHOULDER = { cargar_saco: true, reverencia: true };

  /* `from`: { x, y, flip, sprite, safe, props } tal como quedó pintado. */
  function planTransition(scene, variation, params, from) {
    var p = new Prologue(from);
    var wantedProps = propsFor(scene, params);
    var wantedSafe = safeWanted(scene);
    var inside = scene === "turno_soulseek";

    var spec = specFor(scene, variation, params, { x: from.x, y: from.y, flip: from.flip });
    var seatedHere = SEATED[from.sprite] && SEATED[spec.clips[0].sprite]
      && spec.clips[0].x0 === from.x && spec.clips[0].y0 === from.y;
    if (SEATED[from.sprite] && !seatedHere) p.halfStand();
    /* Detrás de la caja: sale andando tapado por ella hasta quedar fuera del canto. */
    if (p.behind) {
      p.walk(Math.min(p.b.x, BEHIND_OUT_X), p.b.y);
      p.behind = false;
    }
    if (SACK_ON_SHOULDER[from.sprite]) p.hold(DROP_MS, "soltar", { once: true });
    if (CARRIED[from.sprite]) p.deliver(CARRIED[from.sprite]);
    if ((p.props.plano && !wantedProps.plano) || (p.props.prensa && !wantedProps.prensa)
      || (p.props.moviola && !wantedProps.moviola)) {
      p.walk(PROP_X, FLOOR);
      p.face(true);
      p.swapProps({
        plano: wantedProps.plano ? p.props.plano : null,
        prensa: p.props.prensa && wantedProps.prensa,
        moviola: p.props.moviola && wantedProps.moviola,
      });
    }
    if (p.b.y < FLOOR && (!inside || p.safe !== wantedSafe)) p.walk(SAFE_OUT_X, FLOOR);
    if (p.safe !== wantedSafe) {
      if (SAFE_ORDER.indexOf(wantedSafe) > SAFE_ORDER.indexOf(p.safe)) p.openSafe();
      else p.closeSafe();
    }

    var start = { x: p.b.x, y: p.b.y, flip: p.b.flip };
    spec = specFor(scene, variation, params, start);
    var first = spec.clips[0];
    /* La escena empieza detrás de la caja (error): se mete andando tras el canto. */
    if (scene === "error") {
      p.walk(Math.min(first.x0, BEHIND_OUT_X), first.y0);
      p.behind = true;
    }
    p.walk(first.x0, first.y0);
    if (!sameProps(p.props, wantedProps)) {
      p.face(first.flip);
      p.swapProps(wantedProps);
    }
    if (SEATED[first.sprite] && !seatedHere) {
      p.face(first.flip);
      p.halfStand();
    }
    return { ms: p.b.time, spec: p.b.build({ clamp: true }), track: p.track, start: start };
  }

  function trackAt(track, t) {
    for (var i = 0; i < track.length; i += 1) {
      if (t < track[i].end) return track[i];
    }
    return track[track.length - 1];
  }

  /* Mundo durante el prólogo: el de la escena nueva, con la caja y el atrezo
   * del tramo en curso y sin los efectos que dependen de su coreografía. */
  function prologueWorld(scene, variation, thief, t, params, transition) {
    var world = worldFor(scene, variation, thief, 0, params, null);
    var seg = trackAt(transition.track, t);
    world.safe = seg.safe;
    world.interior = seg.safe === "abierta";
    world.wheel = seg.wheel ? frameIndex("rueda", t, 120) : null;
    world.chirrido = seg.chirrido ? frameIndex("lineas_chirrido", t, 150) : null;
    world.plano = seg.props.plano;
    world.prensa = seg.props.prensa;
    world.moviola = seg.props.moviola;
    if (!world.prensa) world.humo = null;
    if (!world.moviola) world.spark = null;
    world.behindSafe = seg.behind;
    world.vigilante = null;
    world.zetas = false;
    world.notaMusical = false;
    world.interrogacion = false;
    world.estrella = false;
    world.clavando = false;
    world.polilla = null;
    world.sackVisible = true;
    return world;
  }

  /* ---------- Pintado ---------- */

  function drawFloor(ctx) {
    ctx.fillStyle = PALETTE.p;
    ctx.fillRect(0, FLOOR, WIDTH, 1);
    ctx.fillStyle = PALETTE.P;
    ctx.fillRect(0, FLOOR + 1, WIDTH, HEIGHT - FLOOR - 1);
  }

  function windowSprite(hour) {
    if (hour >= 21 || hour < 7) return "ventana.noche";
    if (hour >= 19) return "ventana.atardecer";
    return "ventana.dia";
  }

  function drawWindow(ctx, hour, format) {
    paintSprite(ctx, windowSprite(hour), 0, PLACES.ventana.x, PLACES.ventana.y, false, format);
  }

  function drawNotes(ctx, world, format) {
    for (var i = 0; i < world.notas; i += 1) {
      paintSprite(ctx, "nota", 0, PLACES.notas[i].x, PLACES.notas[i].y, false, format);
    }
    if (world.clavando) paintSprite(ctx, "nota", 0, 35, 18, false, format);
    paintSprite(ctx, "clavo", 0, PLACES.clavo.x, PLACES.clavo.y, false, format);
  }

  function drawLamp(ctx, world, t, format) {
    if (world.lamp === "tenue") {
      paintSprite(ctx, "lampara.tenue", 0, PLACES.lampara.x, PLACES.lampara.y, false, format);
      return;
    }
    paintSprite(ctx, "lampara", frameIndex("lampara", t, 500), PLACES.lampara.x, PLACES.lampara.y, false, format);
  }

  function drawSafe(ctx, world, format) {
    paintSprite(ctx, "caja." + (world.safe || "cerrada"), 0, PLACES.caja.x, PLACES.caja.y, false, format);
  }

  function drawInterior(ctx, world, format) {
    paintSprite(ctx, "caja.interior", 0, PLACES.interior.x, PLACES.interior.y, false, format);
    for (var shelf = 0; shelf < PLACES.shelves.length; shelf += 1) {
      for (var x = PLACES.shelfX[0]; x <= PLACES.shelfX[1] - 1; x += 3) {
        paintSprite(ctx, "vinilo.canto", 0, x, PLACES.shelves[shelf], false, format);
      }
    }
    if (world.shelf === "soulseek") {
      paintSprite(ctx, "vinilo.estante_fondo", 0, PLACES.shelfX[0], PLACES.shelves[0], false, format);
      paintSprite(ctx, "escalera", 0, PLACES.shelfX[1] - 6, PLACES.shelves[2], false, format);
    } else if (world.shelf === "cajon") {
      paintSprite(ctx, "cajon", 0, PLACES.shelfX[0], PLACES.shelves[2], false, format);
    } else if (world.shelf === "bandcamp") {
      paintSprite(ctx, "caja_carton", 0, PLACES.shelfX[0], PLACES.shelves[2], false, format);
    }
    if (world.ventanilla) drawVentanilla(ctx, world, format);
  }

  function drawDigits(ctx, text, x, y, color) {
    var cursor = x;
    for (var i = 0; i < text.length; i += 1) {
      var rows = FUENTE[text.charAt(i)] || FUENTE["?"];
      for (var row = 0; row < rows.length; row += 1) {
        for (var col = 0; col < rows[row].length; col += 1) {
          if (rows[row].charAt(col) === ".") continue;
          ctx.fillStyle = color;
          ctx.fillRect(cursor + col, y + row, 1, 1);
        }
      }
      cursor += 4;
    }
  }

  function drawVentanilla(ctx, world, format) {
    var sprite = ATREZO_SPRITES.ventanilla;
    paintSprite(ctx, "ventanilla", 0, PLACES.ventanilla.x, PLACES.ventanilla.y, false, format);
    if (world.cifra !== null) {
      var top = PLACES.ventanilla.y - sprite.ay;
      drawDigits(ctx, world.cifra, PLACES.ventanilla.x + 7, top + 2, PALETTE.W);
    }
  }

  function drawWheel(ctx, world, format) {
    if (world.wheel === null || world.safe === "abierta") return;
    paintSprite(ctx, "rueda", world.wheel, PLACES.rueda.x, PLACES.rueda.y, false, format);
  }

  function drawPilots(ctx, world, t, format) {
    paintSprite(ctx, world.pilots.general ? "piloto.encendido" : "piloto.apagado", 0,
      PLACES.piloto.x, PLACES.piloto.y, false, format);
    for (var i = 0; i < PLACES.carriles.length; i += 1) {
      var on = world.pilots.lanes[i];
      if (world.pilots.blink[i]) on = on && Math.floor(t / 250) % 2 === 0;
      paintSprite(ctx, on ? "piloto.carril.encendido" : "piloto.carril.apagado", 0,
        PLACES.carriles[i].x, PLACES.carriles[i].y, false, format);
    }
  }

  function drawSack(ctx, world, format) {
    if (!world.sackVisible) return;
    var name;
    if (world.lata) name = "lata." + world.sack;
    else if (world.sackOro && world.sack > 0) name = "saco.oro";
    else name = "saco." + world.sack;
    paintSprite(ctx, name, 0, PLACES.saco.x, PLACES.saco.y, false, format);
  }

  function drawPlano(ctx, world, format) {
    if (!world.plano) return;
    var long = world.plano === "largo";
    paintSprite(ctx, long ? "plano.largo" : "plano.abierto", 0,
      long ? PLAN_LARGO_X : PLAN_ABIERTO_X, FLOOR, false, format);
  }

  function drawMachines(ctx, world, format) {
    if (world.prensa) paintAtrezo(ctx, "prensa", 0, PRESS_X, FLOOR, false, format);
    if (world.moviola) paintAtrezo(ctx, "moviola", 0, MOVIOLA_X, FLOOR, false, format);
  }

  function drawZetas(ctx, t, thief, format) {
    for (var i = 0; i < 3; i += 1) {
      var lift = Math.floor((t / 400 + i) % 3);
      paintSprite(ctx, "zeta", 0, thief.x + 8 + i * 3, thief.y - 24 - i * 6 - lift, false, format);
    }
  }

  function drawEffects(ctx, world, t, thief, format) {
    if (world.disco) paintAtrezo(ctx, "vinilo.mano", 0, world.disco.x, world.disco.y, false, format);
    if (world.humo !== null) paintSprite(ctx, "humo", world.humo, PRESS_X + 3, FLOOR - 13, false, format);
    if (world.spark !== null) {
      var spark = world.moviola ? { x: MOVIOLA_X + 5, y: FLOOR - 13 } : PLACES.chispa;
      paintSprite(ctx, "chispa", world.spark, spark.x, spark.y, false, format);
    }
    if (world.chirrido !== null) paintSprite(ctx, "lineas_chirrido", world.chirrido, PLACES.chirrido.x, PLACES.chirrido.y, false, format);
    if (world.anicos) paintSprite(ctx, "anicos", world.anicos.frame, world.anicos.x, world.anicos.y, false, format);
    if (world.polilla) paintSprite(ctx, "polilla", world.polilla.frame, world.polilla.x, world.polilla.y, false, format);
    if (world.zetas) drawZetas(ctx, t, thief, format);
    if (world.notaMusical) {
      paintSprite(ctx, "nota_musical", 0, thief.x + 9, thief.y - 26, false, format);
      paintSprite(ctx, "nota_musical", 0, thief.x + 15, thief.y - 32, false, format);
    }
    if (world.interrogacion) paintSprite(ctx, "interrogacion", 0, thief.x + 9, thief.y - 22, false, format);
    if (world.estrella) paintSprite(ctx, "estrellita", frameIndex("estrellita", t, 300), thief.x + 8, thief.y - 28, false, format);
    if (world.sirena !== null) {
      if (world.sirena === "fija") paintSprite(ctx, "sirena.fija", 0, PLACES.sirena.x, PLACES.sirena.y, false, format);
      else paintSprite(ctx, "sirena", world.sirena, PLACES.sirena.x, PLACES.sirena.y, false, format);
    }
  }

  function drawCifra(ctx, thief, text) {
    if (text === null) return;
    var sprite = spriteAt(thief.sprite, thief.frame);
    if (!sprite || !sprite.cifra) return;
    var ax = thief.flip ? sprite.w - 1 - sprite.ax : sprite.ax;
    var left = Math.round(thief.x - ax);
    var top = Math.round(thief.y - sprite.ay);
    var localX = sprite.cifra[0];
    var screenX = left + (thief.flip ? sprite.w - 1 - localX - 2 : localX);
    drawDigits(ctx, text, screenX, top + sprite.cifra[1], PALETTE.W);
  }

  var lastThiefBox = null;

  function drawThief(ctx, world, format) {
    var thief = world.thief;
    /* `asomar` es solo la cabeza: el cuerpo va debajo, tapado por la puerta,
     * para que lo que asoma por el canto no flote. */
    if (thief.sprite === "asomar") paintSprite(ctx, "quieto", 0, thief.x, thief.y, thief.flip, format);
    lastThiefBox = paintSprite(ctx, thief.sprite, thief.frame, thief.x, thief.y, thief.flip, format);
    if (!lastThiefBox) lastThiefBox = { left: thief.x - 8, top: thief.y - 24, right: thief.x + 8, bottom: thief.y };
    if (world.cifra !== null) drawCifra(ctx, thief, world.cifra);
  }

  var decorCache = {};

  function decorFor(hour, notes, clavando) {
    var key = windowSprite(hour) + "|" + notes + "|" + (clavando ? 1 : 0);
    if (decorCache[key]) return decorCache[key];
    var canvas = document.createElement("canvas");
    canvas.width = WIDTH;
    canvas.height = HEIGHT;
    var decor = canvas.getContext("2d");
    drawFloor(decor);
    drawWindow(decor, hour, "flac");
    drawNotes(decor, { notas: notes, clavando: clavando }, "flac");
    decorCache[key] = canvas;
    return canvas;
  }

  function drawWorld(ctx, world, t, options, format) {
    ctx.drawImage(decorFor(options.hour, world.notas, world.clavando), 0, 0);
    drawLamp(ctx, world, options.lampTime, format);
    if (world.behindSafe) drawThief(ctx, world, format);
    drawSafe(ctx, world, format);
    if (world.interior) drawInterior(ctx, world, format);
    drawWheel(ctx, world, format);
    drawPilots(ctx, world, t, format);
    if (world.vigilante !== null) paintSprite(ctx, "vigilante_luz", 0, world.vigilante, FLOOR, false, format);
    drawSack(ctx, world, format);
    drawPlano(ctx, world, format);
    drawMachines(ctx, world, format);
    /* El gorro caído está en el suelo: el ladrón pasa por delante. */
    if (world.gorro) paintSprite(ctx, "gorro_suelo", 0, world.gorro.x, world.gorro.y, false, format);
    if (!world.behindSafe) drawThief(ctx, world, format);
    drawEffects(ctx, world, t, world.thief, format);
  }

  /* ---------- Gestos ---------- */

  var lastGesture = null;
  var gestureStart = 0;
  var lastDrawn = null;
  var lastSceneKey = null;
  var variationStart = null;
  var lastPlace = null;
  var standStart = null;
  var transition = null;
  var lastSafe = "cerrada";
  var lastBehind = false;
  var transitionScene = null;
  var transitionEnds = 0;
  var lastProps = { plano: null, prensa: false, moviola: false };

  function gestureThief(name, time, base) {
    var sprite = name;
    if (name === "saludo") sprite = "saludo_gorro";
    else if (name === "encoger") sprite = "encoger_hombros";
    var frame;
    if (name === "vinilo_roto" && time >= 500) {
      sprite = "tirar_hombro";
      frame = Math.min((countFrames(sprite) || 1) - 1, Math.floor((time - 500) / (1000 / FPS_WORK)));
    } else if (name === "vinilo_roto") {
      frame = Math.min((countFrames(sprite) || 1) - 1, Math.floor(time / (1000 / FPS_WORK)));
    } else if (name === "patada" && time >= 1200) {
      sprite = "cojear";
      frame = Math.floor((time - 1200) / (1000 / FPS_WORK)) % (countFrames(sprite) || 1);
    } else if (name === "patada") {
      frame = Math.min((countFrames(sprite) || 1) - 1, Math.floor(time / (1000 / FPS_WORK)));
    } else {
      frame = Math.floor(time / (1000 / FPS_WORK)) % (countFrames(sprite) || 1);
    }
    return { sprite: sprite, frame: frame, x: base.x, y: base.y, flip: base.flip };
  }

  /* ---------- Interfaz pública ---------- */

  function setupCanvas(ctx) {
    var canvas = ctx.canvas;
    var scale = Math.max(1, Math.ceil(window.devicePixelRatio || 1));
    if (canvas.width !== WIDTH * scale) canvas.width = WIDTH * scale;
    if (canvas.height !== HEIGHT * scale) canvas.height = HEIGHT * scale;
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    ctx.imageSmoothingEnabled = false;
    ctx.clearRect(0, 0, WIDTH, HEIGHT);
  }

  function draw(ctx, frame, now, options) {
    options = options || {};
    var reduced = !!options.reducedMotion;
    var scene = (frame && frame.scene) || "reposo";
    var variation = reduced ? "base" : ((frame && frame.variation) || "base");
    var gesture = reduced ? null : ((frame && frame.gesture) || null);
    var params = (frame && frame.params) || {};
    /* Sin movimiento no hay caída: se pinta la máquina trabajando. */
    if (reduced && params.drop) params = Object.assign({}, params, { drop: false });
    var format = VINYL[params.format] ? params.format : "flac";
    var since = frame && typeof frame.since === "number" ? frame.since : now;
    var hour = typeof options.hour === "number" ? options.hour : new Date().getHours();
    var time = reduced ? 0 : Math.max(0, now - since);

    var sceneKey = scene + ":" + variation;
    if (sceneKey !== lastSceneKey) {
      transition = null;
      transitionScene = null;
      variationStart = lastDrawn ? { x: lastDrawn.x, y: lastDrawn.y, flip: lastDrawn.flip } : null;
      if (lastDrawn && !reduced) {
        var plan = planTransition(scene, variation, params, {
          x: lastDrawn.x, y: lastDrawn.y, flip: lastDrawn.flip, sprite: lastDrawn.sprite,
          safe: lastSafe, props: lastProps, behind: lastBehind,
        });
        variationStart = plan.start;
        if (plan.ms > 0) {
          transition = plan;
          transitionScene = scene;
          transitionEnds = since + plan.ms;
        }
      }
      lastSceneKey = sceneKey;
    }

    var spec = specFor(scene, variation, params, variationStart);
    var prologue = transition !== null && time < transition.ms;
    var sceneTime = transition !== null ? Math.max(0, time - transition.ms) : time;
    var thief = prologue ? evaluate(transition.spec, time) : evaluate(spec, sceneTime);

    if (prologue) {
      lastPlace = null;
      standStart = null;
    } else if (!gesture && scene === "esperando_usuario" && params.place !== null && params.place !== undefined) {
      var queueSprite = "mirar_usuario_cola";
      thief = {
        sprite: queueSprite,
        frame: Math.floor(time / (1000 / FPS_WORK)) % (countFrames(queueSprite) || 1),
        x: WAIT_X, y: FLOOR, flip: false, elapsed: thief.elapsed,
      };
    }

    if (prologue) {
      /* El puesto de la cola se empieza a seguir al sentarse. */
    } else if (scene === "turno_soulseek") {
      /* El puesto se sigue también durante un gesto, que luego tapa al ladrón. */
      var place = params.place;
      if (typeof place === "number" && place >= 0 && typeof lastPlace === "number" && lastPlace >= 0 && place < lastPlace) {
        standStart = now;
      }
      lastPlace = typeof place === "number" ? place : null;
      if (params.alternativeTaken) {
        thief = {
          sprite: "soltar",
          frame: Math.floor(time / (1000 / FPS_WORK)) % (countFrames("soltar") || 1),
          x: thief.x, y: thief.y, flip: thief.flip, elapsed: thief.elapsed,
        };
      } else if (variation === "base" && standStart !== null && now - standStart < 900) {
        thief = {
          sprite: "levantarse_un_poco",
          frame: Math.min((countFrames("levantarse_un_poco") || 1) - 1, Math.floor((now - standStart) / (1000 / FPS_WORK))),
          x: thief.x, y: thief.y, flip: thief.flip, elapsed: thief.elapsed,
        };
      }
    } else {
      lastPlace = null;
      standStart = null;
    }

    lastDrawn = { x: thief.x, y: thief.y, flip: thief.flip, sprite: thief.sprite, frame: thief.frame };
    var propTime = spec.clamp ? Math.min(sceneTime, spec.loop) : ((sceneTime % spec.loop) + spec.loop) % spec.loop;
    var world = prologue ? prologueWorld(scene, variation, thief, time, params, transition)
      : worldFor(scene, variation, thief, propTime, params, spec);
    if (!prologue && spec.hat && thief.sprite === "correr_sin_gorro") world.gorro = spec.hat;
    lastSafe = world.safe;
    lastBehind = !!world.behindSafe;
    lastProps = { plano: world.plano, prensa: world.prensa, moviola: world.moviola };

    if (gesture !== lastGesture) {
      lastGesture = gesture;
      gestureStart = now;
    }
    if (gesture) {
      var gestureTime = Math.max(0, now - gestureStart);
      world.thief = gestureThief(gesture, gestureTime, thief);
      if (gesture === "estatua") world.sirena = frameIndex("sirena", gestureTime, 150);
      if (gesture === "pulgar") world.spark = frameIndex("chispa", gestureTime, 100);
      if (gesture === "vinilo_roto" && gestureTime > 900) {
        world.anicos = { x: Math.min(146, thief.x + 8), y: FLOOR, frame: frameIndex("anicos", gestureTime - 900, 120) };
      }
    }

    setupCanvas(ctx);
    drawWorld(ctx, world, prologue ? time : propTime, { hour: hour, lampTime: reduced ? 0 : now }, format);
  }

  /* Lo que le queda al prólogo de `scene` en `now` (0 si no está en él): el
   * director no empieza a contar el tiempo de una escena con plazo hasta que
   * su prólogo acaba. */
  function transitionLeft(scene, now) {
    if (transitionScene !== scene) return 0;
    return Math.max(0, transitionEnds - now);
  }

  function hitThief(x, y) {
    if (!lastThiefBox) return false;
    return x >= lastThiefBox.left && x <= lastThiefBox.right
      && y >= lastThiefBox.top && y <= lastThiefBox.bottom;
  }

  /* Último ladrón pintado (sin gesto encima): sprite y posición, para el
   * ambiente; y el estado de la caja y del atrezo, para las pruebas de
   * transición. */
  function pose() {
    if (!lastDrawn) return null;
    return {
      sprite: lastDrawn.sprite, frame: lastDrawn.frame, x: lastDrawn.x, y: lastDrawn.y, flip: lastDrawn.flip,
      safe: lastSafe, plano: lastProps.plano, prensa: lastProps.prensa, moviola: lastProps.moviola,
    };
  }

  var durations = {};
  Object.keys(CHOREO).forEach(function (key) {
    /* El caso más largo: a puntillas y desde el fondo de la caja. */
    durations[key] = CHOREO[key]({ speedBand: "lenta" }, DEEPEST_START).loop;
  });
  /* Con notas en la cola, llega clava la nota (el paseo hasta el clavo es su
   * prólogo, que el director no cuenta: `transitionLeft`). */
  durations["llega:notas"] = CHOREO["llega:base"]({ notes: 1 }).loop;
  durations["gesture:pulgar"] = 1000;
  durations["gesture:vinilo_roto"] = 1500;
  durations["gesture:encoger"] = 1000;
  durations["gesture:patada"] = 2500;
  durations["gesture:estatua"] = 1000;
  durations["gesture:saludo"] = 900;

  window.LadronEscena = {
    durations: durations,
    draw: draw,
    hitThief: hitThief,
    pose: pose,
    transitionLeft: transitionLeft,
  };
}());

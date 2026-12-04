/* Director de la escena del ladrón.
 *
 * Máquina de estados pura: sin DOM, sin Date.now y sin Math.random. Recibe
 * `now` en cada señal y una función `random` en `create`.
 */
(function () {
  "use strict";

  var LLEGA_MS = 2000;
  var ABRIENDO_MS = 3000;
  var TERMINADO_MS = 8000;
  var CANCELADO_MS = 5000; // cierre de la caja (hasta 2 s), coreografía (2,7 s); luego reposo
  var ERROR_MS = 10000; // alarma y escondido; luego reposo
  var DORMIDO_MS = 600000;
  var PATADA_WINDOW_MS = 20000;
  var VARIATION_MIN_MS = 6000;
  var VARIATION_MAX_MS = 15000;
  var CUT_MARGIN_MS = 1000;
  var DEFAULT_VARIATION_MS = 4000;
  var DEFAULT_GESTURE_MS = 1000;
  var LENTA_MAX = 200000;
  var NORMAL_MAX = 2000000;

  /* Variaciones de cada escena: nombres en castellano sin tildes, igual que los sprites. */
  var VARIATIONS = {
    reposo: {
      base: "limar",
      variations: [
        { name: "bostezar", weight: 2 },
        { name: "dormitar", weight: 1 },
        { name: "soplar_vinilo", weight: 2 },
        { name: "mirar_reloj", weight: 1 },
        { name: "silbar", weight: 2 },
        { name: "polilla", weight: 2 },
      ],
    },
    dormido: { base: "dormido", variations: [] },
    llega: { base: "despertar", variations: [] },
    leyendo: {
      base: "estudiar_plano",
      variations: [
        { name: "rascar_cabeza", weight: 2 },
        { name: "contar_dedos", weight: 2 },
        { name: "marcar_tiza", weight: 1 },
      ],
    },
    esperando_usuario: {
      base: "pie_impaciente",
      variations: [
        { name: "senalar", weight: 2 },
        { name: "encoger_hombros", weight: 1 },
        { name: "mirar_reloj", weight: 1 },
      ],
    },
    revisar: { base: "dos_vinilos", variations: [] },
    buscando: {
      base: "estetoscopio",
      variations: [
        { name: "ganzua", weight: 2 },
        { name: "chuleta", weight: 1 },
        { name: "oreja", weight: 2 },
        { name: "secar_sudor", weight: 1 },
      ],
    },
    abriendo: { base: "abriendo", variations: [] },
    bajando: {
      base: "cargar",
      variations: [
        { name: "mirar_portada", weight: 2 },
        { name: "resbalar_atrapar", weight: 1 },
        { name: "esconderse", weight: 1 },
      ],
    },
    turno_soulseek: {
      base: "taburete",
      variations: [
        { name: "periodico", weight: 2 },
        { name: "solitario", weight: 1 },
        { name: "mirar_techo", weight: 1 },
      ],
    },
    convirtiendo: { base: "prensa", variations: [] },
    etiquetando: { base: "pegatina", variations: [] },
    error: { base: "escondido_alarma", variations: [] },
    cancelado: { base: "sacudir_manos", variations: [] },
    terminado: { base: "cargar_saco", variations: [] },
  };

  function counters(signals) {
    return {
      done: signals.done || 0,
      failed: signals.failed || 0,
      sure: signals.sure || 0,
      warnings: signals.warnings || 0,
    };
  }

  function droppedCounters(current, previous) {
    return current.done < previous.done || current.failed < previous.failed
      || current.sure < previous.sure || current.warnings < previous.warnings;
  }

  function hasAlternative(signals) {
    return !!signals.alternative;
  }

  function anyLaneSearching(lanes) {
    if (!lanes) return false;
    return lanes.soulseek === "searching" || lanes.youtube === "searching"
      || lanes.soundcloud === "searching" || lanes.bandcamp === "searching";
  }

  function paramsFor(signals) {
    var total = signals.total || 0;
    var done = signals.done || 0;
    var speed = signals.speed || 0;
    var downloading = (signals.phases && signals.phases.bajando) || 0;
    var speedBand = speed < LENTA_MAX ? "lenta" : speed < NORMAL_MAX ? "normal" : "rapida";
    var lanes = {};
    var name;

    for (name in (signals.lanes || {})) {
      if (Object.prototype.hasOwnProperty.call(signals.lanes, name)) lanes[name] = signals.lanes[name];
    }

    return {
      sack: total > 0 ? Math.min(4, Math.floor((done / total) * 4)) : 0,
      notes: Math.min(signals.queueSize || 0, 5),
      place: signals.queuePlace,
      speedBand: speedBand,
      stack: Math.max(1, Math.min(3, downloading)),
      source: signals.downloadingSource,
      format: signals.format,
      kind: signals.kind,
      total: signals.total || 0,
      alternativeTaken: !!signals.alternativeTaken,
      lanes: lanes,
      flac: !!signals.allFlac,
      cheer: !!(signals.doneSound && signals.jobState === "finished"),
    };
  }

  function create(options) {
    options = options || {};
    var random = typeof options.random === "function" ? options.random : function () { return 0; };
    var durations = options.durations || {};
    /* `transitionLeft(scene, now)`: lo que le queda al prólogo de transición de
     * la escena (LadronEscena.transitionLeft). Sin él, 0. */
    var transitionLeft = typeof options.transitionLeft === "function"
      ? options.transitionLeft : function () { return 0; };

    var state = {
      started: false,
      scene: "reposo",
      variation: "base",
      gesture: null,
      params: null,
      since: null,
      previousJobState: null,
      finishedAt: null,
      endedAt: null,
      llegaUntil: null,
      reposeAt: null,
      abriendoUsed: false,
      tookItem: false, // ya sacó algo de la caja en este trabajo
      drop: false, // la escena de convertir empieza con el disco cayendo del cielo
      abriendoStartedAt: null,
      lastCounters: null,
      failures: [],
      gestureSince: null,
      gestureEndsAt: null,
      variationEndsAt: null,
      nextVariationAt: null,
      lastVariation: null,
      lastNow: null,
    };

    function durationFor(key, fallback) {
      var value = durations[key];
      if (typeof value !== "number" || value < 0) value = durations[key.split(":").pop()];
      return typeof value === "number" && value >= 0 ? value : fallback;
    }

    /* Con notas en la cola, llega dura además el paseo hasta el clavo. */
    function llegaMs(signals) {
      return (signals.queueSize || 0) > 0 ? durationFor("llega:notas", LLEGA_MS) : LLEGA_MS;
    }

    function nextVariationInterval() {
      return VARIATION_MIN_MS + random() * (VARIATION_MAX_MS - VARIATION_MIN_MS);
    }

    function scheduleVariation(now) {
      state.nextVariationAt = now + nextVariationInterval();
    }

    function clearGesture() {
      state.gesture = null;
      state.gestureSince = null;
      state.gestureEndsAt = null;
    }

    function startGesture(name, now) {
      state.gesture = name;
      state.gestureSince = now;
      state.gestureEndsAt = now + durationFor("gesture:" + name, DEFAULT_GESTURE_MS);
    }

    function expireGesture(now) {
      if (state.gesture !== null && state.gestureEndsAt !== null && now >= state.gestureEndsAt) {
        clearGesture();
      }
    }

    function expireVariation(now) {
      if (state.variation !== "base" && state.variationEndsAt !== null && now >= state.variationEndsAt) {
        state.variation = "base";
        state.variationEndsAt = null;
        state.since = now;
        scheduleVariation(now);
      }
    }

    /* Escenas con plazo: su reloj no corre mientras el ladrón llega a ellas
     * (prólogo de transición), para que se vea su coreografía entera. */
    function holdTimedScene(now) {
      var dt = state.lastNow === null ? 0 : now - state.lastNow;
      state.lastNow = now;
      if (dt <= 0 || transitionLeft(state.scene, now) <= 0) return;
      if (state.scene === "llega" && state.llegaUntil !== null) state.llegaUntil += dt;
      if (state.scene === "abriendo" && state.abriendoStartedAt !== null) state.abriendoStartedAt += dt;
      if (state.scene === "terminado" && state.finishedAt !== null) state.finishedAt += dt;
      if ((state.scene === "error" || state.scene === "cancelado") && state.endedAt !== null) state.endedAt += dt;
    }

    function idleScene(now) {
      var inReposo = state.scene === "reposo" || state.scene === "dormido";
      if (inReposo && state.reposeAt !== null && now - state.reposeAt >= DORMIDO_MS) return "dormido";
      return "reposo";
    }

    function workScene(signals) {
      var phases = signals.phases || {};
      var downloading = (phases.bajando || 0) > 0;

      if (downloading) {
        if (!state.abriendoUsed) return "abriendo";
        if (state.abriendoStartedAt !== null && signals.now - state.abriendoStartedAt < ABRIENDO_MS) return "abriendo";
        return "bajando";
      }

      var converting = (phases.convirtiendo || 0) > 0;
      var tagging = (phases.etiquetando || 0) > 0;
      /* Si la pista en cola acaba de irse a otra fuente, el turno sigue mientras
       * dura `alternativeTaken`, para que se vea cómo guarda el numerito. */
      var leavingTurn = !!signals.alternativeTaken && state.scene === "turno_soulseek";
      var queued = (phases["en-cola"] || 0) > 0 || (signals.queuePlace !== null && signals.queuePlace >= 0) || leavingTurn;
      var searching = (phases.buscando || 0) > 0 || anyLaneSearching(signals.lanes);

      /* Convertir o etiquetar solo manda si es lo único activo. */
      if ((converting || tagging) && !queued && !searching) return converting ? "convirtiendo" : "etiquetando";
      if (queued) return "turno_soulseek";
      if (searching) return "buscando";

      return "leyendo";
    }

    /* Tras error o cancelación, su escena dura un rato y luego manda lo de abajo. */
    function endedScene(jobState, now) {
      var since = state.endedAt === null ? 0 : now - state.endedAt;
      if (jobState === "failed" && since < ERROR_MS) return "error";
      if (jobState === "cancelled" && since < CANCELADO_MS) return "cancelado";
      return null;
    }

    function decideScene(signals, now) {
      var jobState = signals.jobState;
      var ended = endedScene(jobState, now);

      if (ended !== null) return ended;
      if (jobState === "running" && state.llegaUntil !== null && now < state.llegaUntil) return "llega";

      if (signals.dialog) return signals.dialog === "review" ? "revisar" : "esperando_usuario";

      if (jobState === "finished" && state.finishedAt !== null && now - state.finishedAt < TERMINADO_MS) {
        return "terminado";
      }

      /* Un reintento baja pistas sin trabajo principal: también es trabajo. */
      if (jobState === "running" || signals.retrying) return workScene(signals);
      return idleScene(now);
    }

    function candidateGesture(current, previous, signals, now) {
      var failedDelta = current.failed - previous.failed;

      if (failedDelta > 0) {
        var i;
        for (i = 0; i < failedDelta; i += 1) state.failures.push(now);
        state.failures = state.failures.filter(function (time) {
          return now - time <= PATADA_WINDOW_MS;
        });
      }

      if (failedDelta > 0 && state.failures.length >= 3) return "patada";
      if (failedDelta > 0) return hasAlternative(signals) ? "encoger" : "vinilo_roto";
      if (current.sure > previous.sure) return "pulgar";
      if (current.warnings > previous.warnings) return "estatua";
      return null;
    }

    function pickVariation(scene) {
      var spec = VARIATIONS[scene];
      if (!spec || !spec.variations.length) return null;

      var candidates = spec.variations.filter(function (variation) {
        return variation.name !== state.lastVariation;
      });
      if (!candidates.length) candidates = spec.variations.slice();

      var total = 0;
      var i;
      for (i = 0; i < candidates.length; i += 1) total += candidates[i].weight;

      var point = random() * total;
      for (i = 0; i < candidates.length; i += 1) {
        point -= candidates[i].weight;
        if (point < 0) return candidates[i].name;
      }
      return candidates[candidates.length - 1].name;
    }

    function chooseVariation(now) {
      var name = pickVariation(state.scene);
      if (name === null) {
        state.nextVariationAt = now + nextVariationInterval();
        return;
      }
      state.variation = name;
      state.lastVariation = name;
      state.variationEndsAt = now + durationFor(state.scene + ":" + name, DEFAULT_VARIATION_MS);
      state.since = now;
      state.nextVariationAt = null;
    }

    function applyScene(scene, now) {
      var previous = state.scene;
      state.scene = scene;
      state.since = now;
      clearGesture();
      state.variation = "base";
      state.variationEndsAt = null;

      if (scene === "abriendo") {
        state.abriendoUsed = true;
        if (state.abriendoStartedAt === null) state.abriendoStartedAt = now;
      }
      if (scene === "bajando") {
        state.abriendoStartedAt = null;
        state.tookItem = true;
      }
      /* Trabajo tan corto que se convierte sin haber sacado nada: le cae del cielo. */
      state.drop = scene === "convirtiendo" && !state.tookItem;
      if (state.drop) state.tookItem = true;

      if (scene === "reposo" || scene === "dormido") {
        if (previous !== "reposo" && previous !== "dormido") state.reposeAt = now;
      } else {
        state.reposeAt = null;
      }

      scheduleVariation(now);
    }

    function blockedByOverlay(now) {
      if (state.gesture !== null && state.gestureEndsAt !== null) {
        var gestureLeft = state.gestureEndsAt - now;
        if (gestureLeft > 0 && gestureLeft <= CUT_MARGIN_MS) return true;
      }
      if (state.variation !== "base" && state.variationEndsAt !== null) {
        var variationLeft = state.variationEndsAt - now;
        if (variationLeft > 0 && variationLeft <= CUT_MARGIN_MS) return true;
      }
      return false;
    }

    function frame() {
      return {
        scene: state.scene,
        variation: state.variation,
        gesture: state.gesture,
        params: state.params,
        since: state.since,
      };
    }

    function begin(signals, now, current) {
      state.started = true;
      state.since = now;
      state.lastNow = now;
      state.lastCounters = current;
      state.previousJobState = signals.jobState;

      if (signals.jobState === "finished") state.finishedAt = now;
      if (signals.jobState === "failed" || signals.jobState === "cancelled") state.endedAt = now;

      var scene = decideScene(signals, now);
      state.scene = scene;
      if (scene === "abriendo") {
        state.abriendoUsed = true;
        state.abriendoStartedAt = now;
      }
      if (scene === "reposo" || scene === "dormido") state.reposeAt = now;

      scheduleVariation(now);
      state.params = paramsFor(signals);
      state.params.drop = state.scene === "convirtiendo" && state.drop;
      return frame();
    }

    function update(signals) {
      var now = signals.now;
      var current = counters(signals);

      if (!state.started) return begin(signals, now, current);

      var previous = state.previousJobState;
      var newJob = false;

      if (signals.jobState === "running" && previous !== "running") newJob = true;
      if (state.lastCounters !== null && droppedCounters(current, state.lastCounters)) newJob = true;

      if (newJob) {
        state.abriendoUsed = false;
        state.abriendoStartedAt = null;
        state.tookItem = false;
        state.failures = [];
        state.lastCounters = current;
      }

      /* Cada trabajo que empieza llega, también el siguiente de la cola. */
      if (signals.jobState === "running" && previous !== "running") state.llegaUntil = now + llegaMs(signals);
      if (signals.jobState !== "running") state.llegaUntil = null;

      if (signals.jobState === "finished") {
        if (previous !== "finished") state.finishedAt = now;
      } else {
        state.finishedAt = null;
      }
      if (signals.jobState === "failed" || signals.jobState === "cancelled") {
        if (previous !== signals.jobState) state.endedAt = now;
      } else {
        state.endedAt = null;
      }

      holdTimedScene(now);
      expireVariation(now);
      expireGesture(now);

      var gesture = candidateGesture(current, state.lastCounters, signals, now);
      if (gesture !== null && state.gesture === null) startGesture(gesture, now);
      state.lastCounters = current;

      var proposed = decideScene(signals, now);
      if (proposed !== state.scene) {
        if (!blockedByOverlay(now)) applyScene(proposed, now);
      } else if (state.variation === "base" && state.nextVariationAt !== null && now >= state.nextVariationAt) {
        chooseVariation(now);
      }

      state.params = paramsFor(signals);
      state.params.drop = state.scene === "convirtiendo" && state.drop;
      state.previousJobState = signals.jobState;
      return frame();
    }

    function click(now) {
      expireGesture(now);
      if (state.gesture !== null) return;
      startGesture("saludo", now);
    }

    return {
      update: update,
      click: click,
    };
  }

  window.LadronDirector = {
    create: create,
    VARIATIONS: VARIATIONS,
  };
}());

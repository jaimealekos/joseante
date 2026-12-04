// Módulo slsk-puntuacion: convierte los resultados crudos de una búsqueda de
// Soulseek en fuentes (una por usuario y carpeta de disco) descritas, filtradas
// y ordenadas. Todo puro: sin red, sin disco, sin reloj. Porte de las reglas
// de vespers (crates/vespers-core/src/search/score.rs y mod.rs).
package puntuacion

import (
	"fmt"
	"hash/fnv"
	"math"
	"sort"

	"joseante/slskpuente/soulseek/protocolo"
)

// Constantes de puntuación y umbrales (las de vespers llevan su cita).
const (
	TopeFuentes       = 50          // fuentes devueltas como mucho
	MinBytesAudio     = 128 * 1024  // core/search/score.rs:89 (MIN_AUDIO_BYTES)
	KbpsSospecha16    = 450         // core/search/score.rs:82
	KbpsSospecha24    = 900         // core/search/score.rs:84
	KbpsSobremuestreo = 585         // core/search/score.rs:86 (450 × 1,3)
	BytesMuestraCorta = 1024 * 1024 // core/search/score.rs:422 (audio < 1 MiB)
	PorcientoMuestra  = 30          // core/search/score.rs:424 (> 30 % de audio corto)
	UmbralPuntos      = 30          // «recomendada»: puntos mínimos
	UmbralRango       = 2           // «recomendada»: rango de calidad mínimo
)

// Fórmula de puntos (regla 18, core/search/score.rs:200-226).
const (
	puntosLibre      = 40     // suma si el usuario tiene hueco libre
	puntosMaxVeloc   = 30     // tope de la aportación de la velocidad
	bytesPorPunto    = 100000 // B/s que valen un punto de velocidad
	puntosColaBase   = 20     // aportación máxima de la cola (cola 0)
	puntosHistorial  = 10     // aportación máxima del historial
	tasaSinHistorial = 0.5    // tasa de éxito supuesta sin historial
	puntosMaximos    = 100
)

// Avisos de una fuente (texto exacto del JSON; orden fijo de aparición).
const (
	AvisoTranscodificado = "transcodificado?"
	AvisoMuestra         = "muestra?"
	AvisoIncompleto      = "incompleto"
)

// PistaEsperada es una pista del tracklist de MusicBrainz (forma «Pista
// esperada»).
type PistaEsperada struct {
	Disco    int    `json:"disco"`
	Numero   int    `json:"numero"`
	Titulo   string `json:"titulo"`
	Duracion int    `json:"duracion"` // ms; no se usa para casar
}

// Historial es la tasa de éxito de un usuario de Soulseek
// (historial-usuarios.json).
type Historial struct {
	Ok     int `json:"ok"`
	Fallos int `json:"fallos"`
}

// Fichero de una fuente.
type Fichero struct {
	Nombre   string `json:"nombre"`             // protocolo.NombreDe(Ruta)
	Ruta     string `json:"ruta"`               // ruta de red completa, con '\'
	Tamano   int64  `json:"tamano"`             // -1 = desconocido
	Bitrate  int    `json:"bitrate,omitempty"`  // kbps
	Duracion int    `json:"duracion,omitempty"` // s
	Bits     int    `json:"bits,omitempty"`
	Muestreo int    `json:"muestreo,omitempty"` // Hz
	VBR      bool   `json:"-"`                  // no viaja; cuenta para la calidad
}

// Fuente es una carpeta de disco de un usuario. Las listas nunca son nil.
type Fuente struct {
	ID          string    `json:"id"` // 16 hex: FNV-1a 64 de usuario + "\x00" + carpeta
	Usuario     string    `json:"usuario"`
	Carpeta     string    `json:"carpeta"`  // ruta de red de la carpeta del disco
	Ficheros    []Fichero `json:"ficheros"` // ordenados por Ruta
	Formato     string    `json:"formato"`  // flac|mp3|mixto|otro
	Calidad     string    `json:"calidad"`
	Pistas      int       `json:"pistas"`    // ficheros de audio
	Esperadas   int       `json:"esperadas"` // len(Opciones.Esperadas)
	Faltan      []string  `json:"faltan"`    // títulos esperados sin fichero
	Sobran      int       `json:"sobran"`    // audio que no casó con ninguna esperada
	Tamano      int64     `json:"tamano"`    // suma de Tamano ≥ 0
	Velocidad   int       `json:"velocidad"`
	Cola        int       `json:"cola"`
	Libre       bool      `json:"libre"`
	Puntos      int       `json:"puntos"` // 0..100
	Avisos      []string  `json:"avisos"`
	Recomendada bool      `json:"recomendada"`
	Rango       int       `json:"-"` // rango de calidad 0..3 (no viaja)
}

// Opciones gobierna el filtro, el tracklist y el historial de Puntuar.
type Opciones struct {
	Esperadas []PistaEsperada      // nil o vacío = sin tracklist
	Calidad   string               // "flac" | "flacPreferido" | "cualquiera"; "" = "flacPreferido"
	Historial map[string]Historial // por usuario; nil = sin historial
	Tope      int                  // fuentes como mucho; 0 = TopeFuentes
}

// Lista es lo que se pinta en «Busqueda» (fuentes y ocultas).
type Lista struct {
	Fuentes []Fuente // filtradas, ordenadas, como mucho TopeFuentes; nunca nil
	Ocultas int      // fuentes quitadas por el filtro de calidad (no por el tope)
}

// grupo acumula los ficheros de un (usuario, carpeta) durante el agrupado.
type grupo struct {
	usuario   string
	carpeta   string
	ficheros  []Fichero
	libre     bool
	velocidad int
	cola      int
}

// fuenteInterna lleva una Fuente y los datos que solo usa el orden.
type fuenteInterna struct {
	Fuente
	incompleto bool // sin tracklist y con huecos en la numeración
}

// Puntuar agrupa, describe, filtra, ordena, recorta y marca la recomendada.
// No modifica resultados. Misma entrada → misma salida (determinista).
func Puntuar(resultados []protocolo.Resultado, o Opciones) Lista {
	orden := agrupar(resultados)

	var todas []fuenteInterna
	for _, g := range orden {
		if !tieneAudio(g.ficheros) {
			continue
		}
		todas = append(todas, describir(g, o))
	}

	visibles, ocultas := filtrar(todas, o.Calidad)
	ordenar(visibles)
	tope := o.Tope
	if tope <= 0 {
		tope = TopeFuentes
	}
	if len(visibles) > tope {
		visibles = visibles[:tope]
	}
	if len(visibles) > 0 {
		primera := &visibles[0]
		if len(primera.Avisos) == 0 && primera.Puntos >= UmbralPuntos &&
			primera.Rango >= UmbralRango {
			primera.Recomendada = true
		}
	}

	salida := make([]Fuente, len(visibles))
	for i := range visibles {
		salida[i] = visibles[i].Fuente
	}
	return Lista{Fuentes: salida, Ocultas: ocultas}
}

// agrupar reparte los ficheros por (usuario, carpeta de disco), descartando
// maliciosos y ocultos por defecto (reglas 1–3). Devuelve grupos y su orden de
// aparición.
func agrupar(resultados []protocolo.Resultado) []*grupo {
	grupos := map[string]*grupo{}
	var orden []*grupo
	vistos := map[string]bool{}
	for _, res := range resultados {
		for _, pf := range res.Ficheros {
			nombre := protocolo.NombreDe(pf.Ruta)
			ext := Extension(nombre)
			if EsMalicioso(ext) {
				continue
			}
			if EsAudio(ext) {
				if pf.Tamano >= 0 && pf.Tamano < MinBytesAudio {
					continue
				}
			} else if !EsAcompanante(ext) {
				continue
			}
			claveFichero := res.Usuario + "\x00" + pf.Ruta
			if vistos[claveFichero] {
				continue
			}
			vistos[claveFichero] = true

			carpeta := CarpetaDeDisco(protocolo.CarpetaDe(pf.Ruta))
			clave := res.Usuario + "\x00" + carpeta
			g := grupos[clave]
			if g == nil {
				g = &grupo{usuario: res.Usuario, carpeta: carpeta}
				grupos[clave] = g
				orden = append(orden, g)
			}
			g.ficheros = append(g.ficheros, Fichero{
				Nombre:   nombre,
				Ruta:     pf.Ruta,
				Tamano:   pf.Tamano,
				Bitrate:  pf.Atributos.Bitrate,
				Duracion: pf.Atributos.Duracion,
				Bits:     pf.Atributos.Bits,
				Muestreo: pf.Atributos.Muestreo,
				VBR:      pf.Atributos.VBR,
			})
			g.libre, g.velocidad, g.cola = res.SlotLibre, res.Velocidad, res.Cola
		}
	}
	return orden
}

// describir calcula todos los campos derivados de un grupo (reglas 5–18).
func describir(g *grupo, o Opciones) fuenteInterna {
	sort.SliceStable(g.ficheros, func(i, j int) bool {
		return g.ficheros[i].Ruta < g.ficheros[j].Ruta
	})
	formato := formatoDe(g.ficheros)
	faltan, sobran := casarTracklist(g.ficheros, g.carpeta, o.Esperadas)
	f := Fuente{
		ID:        fmt.Sprintf("%016x", fnv64a(g.usuario+"\x00"+g.carpeta)),
		Usuario:   g.usuario,
		Carpeta:   g.carpeta,
		Ficheros:  g.ficheros,
		Formato:   formato,
		Calidad:   calidadDe(formato, g.ficheros),
		Pistas:    contarAudio(g.ficheros),
		Esperadas: len(o.Esperadas),
		Faltan:    faltan,
		Sobran:    sobran,
		Tamano:    sumaTamano(g.ficheros),
		Velocidad: g.velocidad,
		Cola:      g.cola,
		Libre:     g.libre,
		Puntos:    calcularPuntos(g, o.Historial),
		Avisos:    avisosDe(g.ficheros, o.Esperadas, faltan),
		Rango:     rangoDeFuente(g.ficheros),
	}
	incompleto := len(o.Esperadas) == 0 && incompletoSinTracklist(g.ficheros)
	return fuenteInterna{Fuente: f, incompleto: incompleto}
}

// filtrar aplica soulseekCalidad (regla 19). Valor desconocido o vacío se
// trata como flacPreferido.
func filtrar(todas []fuenteInterna, calidad string) ([]fuenteInterna, int) {
	if calidad == "" {
		calidad = "flacPreferido"
	}
	visibles := make([]fuenteInterna, 0, len(todas))
	ocultas := 0
	switch calidad {
	case "cualquiera":
		visibles = append(visibles, todas...)
	case "flac":
		for _, f := range todas {
			if f.Formato == "flac" {
				visibles = append(visibles, f)
			} else {
				ocultas++
			}
		}
	default: // flacPreferido
		hayFlac := false
		for _, f := range todas {
			if f.Formato == "flac" {
				hayFlac = true
				break
			}
		}
		for _, f := range todas {
			if hayFlac && f.Formato != "flac" {
				ocultas++
				continue
			}
			visibles = append(visibles, f)
		}
	}
	return visibles, ocultas
}

// ordenar aplica las siete claves de la regla 20, de forma estable.
func ordenar(fuentes []fuenteInterna) {
	faltas := func(f fuenteInterna) int {
		n := len(f.Faltan)
		if f.incompleto {
			n++
		}
		return n
	}
	sort.SliceStable(fuentes, func(i, j int) bool {
		a, b := fuentes[i], fuentes[j]
		if ka, kb := faltas(a), faltas(b); ka != kb {
			return ka < kb
		}
		if a.Rango != b.Rango {
			return a.Rango > b.Rango
		}
		if len(a.Avisos) != len(b.Avisos) {
			return len(a.Avisos) < len(b.Avisos)
		}
		if a.Puntos != b.Puntos {
			return a.Puntos > b.Puntos
		}
		if a.Sobran != b.Sobran {
			return a.Sobran < b.Sobran
		}
		if len(a.Carpeta) != len(b.Carpeta) {
			return len(a.Carpeta) < len(b.Carpeta)
		}
		return a.ID < b.ID
	})
}

// Alternativas devuelve, en el orden de fuentes, las que pueden sustituir a
// actual (regla A). fuentes ya viene filtrada (sale de Puntuar).
func Alternativas(fuentes []Fuente, actual Fuente, descartadas []string) []Fuente {
	excluidas := make(map[string]bool, len(descartadas)+1)
	for _, id := range descartadas {
		excluidas[id] = true
	}
	excluidas[actual.ID] = true

	salida := []Fuente{}
	for _, f := range fuentes {
		if excluidas[f.ID] {
			continue
		}
		if actual.Esperadas > 0 {
			if f.Esperadas-len(f.Faltan) < actual.Esperadas-len(actual.Faltan) {
				continue
			}
		} else if f.Pistas < actual.Pistas {
			continue
		}
		salida = append(salida, f)
	}
	return salida
}

// avisosDe arma la lista de avisos en orden fijo (reglas 11–13).
func avisosDe(ficheros []Fichero, esperadas []PistaEsperada, faltan []string) []string {
	avisos := []string{}
	for _, f := range ficheros {
		if EsAudio(Extension(f.Nombre)) && tieneSospecha(f) {
			avisos = append(avisos, AvisoTranscodificado)
			break
		}
	}
	if tieneMuestra(ficheros) {
		avisos = append(avisos, AvisoMuestra)
	}
	incompleto := false
	if len(esperadas) > 0 {
		incompleto = len(faltan) > 0
	} else {
		incompleto = incompletoSinTracklist(ficheros)
	}
	if incompleto {
		avisos = append(avisos, AvisoIncompleto)
	}
	return avisos
}

// calcularPuntos aplica la fórmula normativa (regla 18).
func calcularPuntos(g *grupo, historial map[string]Historial) int {
	puntos := 0
	if g.libre {
		puntos += puntosLibre
	}
	velocidad := g.velocidad / bytesPorPunto
	if velocidad > puntosMaxVeloc {
		velocidad = puntosMaxVeloc
	}
	puntos += velocidad
	if cola := puntosColaBase - g.cola; cola > 0 {
		puntos += cola
	}
	tasa := tasaSinHistorial
	if h, ok := historial[g.usuario]; ok && h.Ok+h.Fallos > 0 {
		tasa = float64(h.Ok) / float64(h.Ok+h.Fallos)
	}
	puntos += int(math.Round(puntosHistorial * tasa))
	if puntos > puntosMaximos {
		puntos = puntosMaximos
	}
	return puntos
}

// tieneAudio dice si hay algún fichero de audio en la lista.
func tieneAudio(ficheros []Fichero) bool {
	for _, f := range ficheros {
		if EsAudio(Extension(f.Nombre)) {
			return true
		}
	}
	return false
}

// contarAudio cuenta los ficheros de audio.
func contarAudio(ficheros []Fichero) int {
	n := 0
	for _, f := range ficheros {
		if EsAudio(Extension(f.Nombre)) {
			n++
		}
	}
	return n
}

// sumaTamano suma los tamaños conocidos (≥ 0).
func sumaTamano(ficheros []Fichero) int64 {
	var total int64
	for _, f := range ficheros {
		if f.Tamano >= 0 {
			total += f.Tamano
		}
	}
	return total
}

// rangoDeFuente toma el rango mínimo de sus audios (regla 9).
func rangoDeFuente(ficheros []Fichero) int {
	rango := 3
	primero := true
	for _, f := range ficheros {
		if !EsAudio(Extension(f.Nombre)) {
			continue
		}
		r := rangoDe(f)
		if primero || r < rango {
			rango = r
			primero = false
		}
	}
	return rango
}

// fnv64a es el hash FNV-1a de 64 bits sobre una cadena.
func fnv64a(s string) uint64 {
	h := fnv.New64a()
	h.Write([]byte(s))
	return h.Sum64()
}

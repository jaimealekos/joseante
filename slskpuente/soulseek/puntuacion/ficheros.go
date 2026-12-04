// Ayudantes puros sobre nombres y extensiones de fichero: qué es audio, qué
// es una carpeta de disco y qué número de pista lleva un nombre. Porte de las
// reglas de vespers (crates/vespers-core/src/shares/mod.rs y search/score.rs).
package puntuacion

import (
	"strconv"
	"strings"

	"joseante/slskpuente/soulseek/busqueda"
	"joseante/slskpuente/soulseek/protocolo"
)

// extensionesAudio son las que cuentan como audio (F2).
var extensionesAudio = map[string]bool{
	"flac": true, "mp3": true, "m4a": true, "ape": true, "wv": true,
	"ogg": true, "oga": true, "opus": true, "aiff": true, "aif": true,
	"wav": true, "aac": true, "wma": true, "mpc": true, "shn": true,
	"dsf": true, "dff": true, "tta": true,
}

// extensionesSinPerdida son el subconjunto de audio sin compresión con pérdida.
var extensionesSinPerdida = map[string]bool{
	"flac": true, "ape": true, "wv": true, "aiff": true, "aif": true,
	"wav": true, "shn": true, "dsf": true, "dff": true, "tta": true,
}

// extensionesImagen son los formatos de imagen aceptados (F3).
var extensionesImagen = map[string]bool{
	"jpg": true, "jpeg": true, "png": true, "gif": true, "webp": true, "bmp": true,
}

// extensionesAcompanante son los ficheros que viajan con un disco sin ser
// audio (F3).
var extensionesAcompanante = map[string]bool{
	"jpg": true, "jpeg": true, "png": true, "gif": true, "pdf": true,
	"txt": true, "log": true, "cue": true, "nfo": true, "m3u": true,
	"m3u8": true, "sfv": true, "md5": true, "accurip": true, "webp": true,
}

// extensionesMaliciosas se descartan siempre (F3).
var extensionesMaliciosas = map[string]bool{
	"exe": true, "scr": true, "vbs": true, "bat": true, "cmd": true,
	"lnk": true, "msi": true, "js": true, "jar": true, "com": true, "pif": true,
}

// cabezasDisco son las palabras que encabezan una carpeta de disco (F4).
var cabezasDisco = map[string]bool{"cd": true, "disc": true, "disco": true, "d": true}

// Extension devuelve lo que va tras el último punto, en minúsculas (F1).
// Sin punto, vacío tras el punto o más de 8 caracteres dan "".
func Extension(nombre string) string {
	i := strings.LastIndexByte(nombre, '.')
	if i < 0 {
		return ""
	}
	ext := strings.ToLower(nombre[i+1:])
	if len(ext) == 0 || len(ext) > 8 {
		return ""
	}
	return ext
}

// EsAudio dice si la extensión es de audio (F2).
func EsAudio(ext string) bool { return extensionesAudio[ext] }

// EsSinPerdida dice si la extensión es de audio sin pérdida (F2).
func EsSinPerdida(ext string) bool { return extensionesSinPerdida[ext] }

// EsImagen dice si la extensión es de imagen (F3).
func EsImagen(ext string) bool { return extensionesImagen[ext] }

// EsAcompanante dice si la extensión acompaña a un disco (F3).
func EsAcompanante(ext string) bool { return extensionesAcompanante[ext] }

// EsMalicioso dice si la extensión es ejecutable o similar (F3).
func EsMalicioso(ext string) bool { return extensionesMaliciosas[ext] }

// EsCarpetaDeDisco dice si un nombre es «CD1», «cd 2», «Disc 10», «disco 3» o
// «d1» (F4). Cabeza conocida y cola de 1–2 dígitos con valor 1–99.
func EsCarpetaDeDisco(nombre string) bool {
	campos := strings.Fields(busqueda.Plegar(nombre))
	var cabeza, cola string
	switch len(campos) {
	case 1:
		i := primerDigito(campos[0])
		if i <= 0 {
			return false
		}
		cabeza, cola = campos[0][:i], campos[0][i:]
	case 2:
		cabeza, cola = campos[0], campos[1]
	default:
		return false
	}
	return cabezasDisco[cabeza] && esNumeroDisco(cola)
}

// primerDigito devuelve la posición del primer dígito ASCII, o -1.
func primerDigito(s string) int {
	for i := 0; i < len(s); i++ {
		if s[i] >= '0' && s[i] <= '9' {
			return i
		}
	}
	return -1
}

// esNumeroDisco dice si la cola es de 1–2 dígitos con valor entre 1 y 99.
func esNumeroDisco(cola string) bool {
	if len(cola) < 1 || len(cola) > 2 {
		return false
	}
	for i := 0; i < len(cola); i++ {
		if cola[i] < '0' || cola[i] > '9' {
			return false
		}
	}
	n, _ := strconv.Atoi(cola)
	return n >= 1 && n <= 99
}

// numeroDeCarpetaDeDisco devuelve el número si el nombre es carpeta de disco,
// o 0. Es la cola de EsCarpetaDeDisco.
func numeroDeCarpetaDeDisco(nombre string) int {
	if !EsCarpetaDeDisco(nombre) {
		return 0
	}
	campos := strings.Fields(busqueda.Plegar(nombre))
	var cola string
	if len(campos) == 1 {
		cola = campos[0][primerDigito(campos[0]):]
	} else {
		cola = campos[1]
	}
	n, _ := strconv.Atoi(cola)
	return n
}

// CarpetaDeDisco sube un nivel si la hoja es carpeta de disco y su padre tiene
// a su vez padre; si no, devuelve la carpeta tal cual (F5).
func CarpetaDeDisco(carpeta string) string {
	if !EsCarpetaDeDisco(protocolo.NombreDe(carpeta)) {
		return carpeta
	}
	padre := protocolo.CarpetaDe(carpeta)
	if padre == "" || protocolo.CarpetaDe(padre) == "" {
		return carpeta
	}
	return padre
}

// NumeroDePista lee 1–3 dígitos ASCII al principio, seguidos de fin de cadena
// o de uno de « . - _ )». Si no, 0 (F6).
func NumeroDePista(nombre string) int {
	i := 0
	for i < len(nombre) && i < 3 && nombre[i] >= '0' && nombre[i] <= '9' {
		i++
	}
	if i == 0 {
		return 0
	}
	if i < len(nombre) {
		switch nombre[i] {
		case ' ', '.', '-', '_', ')':
		default:
			return 0
		}
	}
	n, _ := strconv.Atoi(nombre[:i])
	return n
}

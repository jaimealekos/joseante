// Calidad legible de una fuente, rango por fichero y sospechas de audio
// transcodificado. Porte de core/search/score.rs y core/search/mod.rs de
// vespers.
package puntuacion

import (
	"fmt"
	"strings"

	"joseante/slskpuente/soulseek/busqueda"
)

// Umbrales de bitrate (kbps) de la regla 9 y de la calidad MP3 (regla 8).
const (
	bitrateAlto = 320 // MP3 CBR de máxima calidad
	bitrateVBR0 = 220 // VBR equivalente a V0
	bitrateBajo = 192 // por debajo, rango 0
)

// formatoDe clasifica el conjunto de extensiones de audio (regla 7).
func formatoDe(ficheros []Fichero) string {
	extensiones := map[string]bool{}
	for _, f := range ficheros {
		if ext := Extension(f.Nombre); EsAudio(ext) {
			extensiones[ext] = true
		}
	}
	switch len(extensiones) {
	case 0:
		return "otro"
	case 1:
		for ext := range extensiones {
			switch ext {
			case "flac":
				return "flac"
			case "mp3":
				return "mp3"
			default:
				return "otro"
			}
		}
	}
	return "mixto"
}

// calidadDe describe el formato legible de una fuente (regla 8).
func calidadDe(formato string, ficheros []Fichero) string {
	switch formato {
	case "flac":
		return calidadFlac(ficheros)
	case "mp3":
		return calidadMP3(ficheros)
	case "mixto":
		return "Mixto"
	default:
		return strings.ToUpper(extensionDeAudio(ficheros))
	}
}

// parBits es la pareja (bits, muestreo) de un FLAC.
type parBits struct {
	bits     int
	muestreo int
}

// calidadFlac elige la pareja (bits, muestreo) más repetida; a igualdad, más
// bits y luego más muestreo. Sin atributos, solo «FLAC».
func calidadFlac(ficheros []Fichero) string {
	conteo := map[parBits]int{}
	for _, f := range ficheros {
		if f.Bits > 0 && f.Muestreo > 0 {
			conteo[parBits{f.Bits, f.Muestreo}]++
		}
	}
	if len(conteo) == 0 {
		return "FLAC"
	}
	var mejor parBits
	mayor := -1
	for p, n := range conteo {
		if n > mayor || (n == mayor && (p.bits > mejor.bits ||
			(p.bits == mejor.bits && p.muestreo > mejor.muestreo))) {
			mejor, mayor = p, n
		}
	}
	return fmt.Sprintf("FLAC %d/%d", mejor.bits, mejor.muestreo/1000)
}

// calidadMP3 describe un conjunto de MP3 (regla 8): el bitrate mínimo
// conocido; V0 si todos son VBR y m ≥ 220.
func calidadMP3(ficheros []Fichero) string {
	minimo := 0
	todosVBR := true
	alguno := false
	for _, f := range ficheros {
		if f.Bitrate <= 0 {
			continue
		}
		alguno = true
		if minimo == 0 || f.Bitrate < minimo {
			minimo = f.Bitrate
		}
		if !f.VBR {
			todosVBR = false
		}
	}
	if !alguno {
		return "MP3"
	}
	if todosVBR {
		if minimo >= bitrateVBR0 {
			return "MP3 V0"
		}
		return "MP3 VBR"
	}
	return fmt.Sprintf("MP3 %d", minimo)
}

// extensionDeAudio devuelve la primera extensión de audio distinta, o "".
func extensionDeAudio(ficheros []Fichero) string {
	for _, f := range ficheros {
		if ext := Extension(f.Nombre); EsAudio(ext) {
			return ext
		}
	}
	return ""
}

// rangoDe da el rango de calidad de un fichero de audio (regla 9): sin
// pérdida 3 (0 si hay sospecha); con pérdida 2 para 320 o VBR 220+, 0 por
// debajo de 192, 1 en el resto.
func rangoDe(f Fichero) int {
	ext := Extension(f.Nombre)
	if EsSinPerdida(ext) {
		if tieneSospecha(f) {
			return 0
		}
		return 3
	}
	if f.Bitrate >= bitrateAlto {
		return 2
	}
	if f.VBR && f.Bitrate >= bitrateVBR0 {
		return 2
	}
	if f.Bitrate > 0 && f.Bitrate < bitrateBajo {
		return 0
	}
	return 1
}

// tieneSospecha dice si un fichero sin pérdida parece transcodificado (regla
// 10). Nunca se aplica a extensiones con pérdida.
func tieneSospecha(f Fichero) bool {
	if !EsSinPerdida(Extension(f.Nombre)) {
		return false
	}
	if f.Tamano <= 0 || f.Duracion <= 0 {
		return false
	}
	kbps := f.Tamano * 8 / int64(f.Duracion) / 1000
	suelo := int64(KbpsSospecha16)
	if f.Bits >= 24 {
		suelo = KbpsSospecha24
	}
	if kbps < suelo {
		return true
	}
	if (f.Bits >= 24 || f.Muestreo > 48000) && kbps < KbpsSobremuestreo {
		return true
	}
	return false
}

// tieneMuestra dice si una fuente parece una muestra (regla 12): algún audio
// con sample/snippet/preview en el nombre, o más del 30 % de audios cortos.
func tieneMuestra(ficheros []Fichero) bool {
	total := 0
	cortos := 0
	for _, f := range ficheros {
		if !EsAudio(Extension(f.Nombre)) {
			continue
		}
		total++
		plegado := busqueda.Plegar(f.Nombre)
		if strings.Contains(plegado, "sample") || strings.Contains(plegado, "snippet") ||
			strings.Contains(plegado, "preview") {
			return true
		}
		if f.Tamano >= 0 && f.Tamano < BytesMuestraCorta {
			cortos++
		}
	}
	return total > 0 && cortos*100/total > PorcientoMuestra
}

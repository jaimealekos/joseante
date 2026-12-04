// Casado de los ficheros de audio de una fuente con el tracklist esperado y
// completitud por numeración cuando no hay tracklist. Porte de
// core/search/score.rs y core/search/expand.rs de vespers.
package puntuacion

import (
	"strings"

	"joseante/slskpuente/soulseek/busqueda"
	"joseante/slskpuente/soulseek/protocolo"
)

// pistaFichero es un audio de la fuente con su disco y número ya resueltos.
type pistaFichero struct {
	disco  int
	numero int
	nombre string
}

// casarTracklist reparte las esperadas entre los audios con tres pasadas
// (regla 16) y devuelve los títulos que faltan y cuántos audios sobran.
func casarTracklist(ficheros []Fichero, carpeta string, esperadas []PistaEsperada) ([]string, int) {
	faltan := []string{}
	if len(esperadas) == 0 {
		return faltan, 0
	}

	multiDisco := discosDistintos(esperadas) > 1
	var pistas []pistaFichero
	for _, f := range ficheros {
		ext := Extension(f.Nombre)
		if !EsAudio(ext) {
			continue
		}
		pistas = append(pistas, analizarPista(f, carpeta, multiDisco))
	}

	usado := make([]bool, len(pistas))
	casada := make([]bool, len(esperadas))
	for _, pasada := range []int{1, 2, 3} {
		for j := range esperadas {
			if casada[j] {
				continue
			}
			for k := range pistas {
				if usado[k] || !pistaCumple(pistas[k], esperadas[j], pasada) {
					continue
				}
				usado[k] = true
				casada[j] = true
				break
			}
		}
	}

	for j, e := range esperadas {
		if !casada[j] {
			faltan = append(faltan, e.Titulo)
		}
	}
	sobran := 0
	for k := range pistas {
		if !usado[k] {
			sobran++
		}
	}
	return faltan, sobran
}

// discosDistintos cuenta los discos distintos del tracklist.
func discosDistintos(esperadas []PistaEsperada) int {
	vistos := map[int]bool{}
	for _, e := range esperadas {
		vistos[e.Disco] = true
	}
	return len(vistos)
}

// analizarPista resuelve disco y número de un audio (regla 14).
func analizarPista(f Fichero, carpeta string, multiDisco bool) pistaFichero {
	nombre := f.Nombre
	disco := 1
	dioDisco := false
	carpetaFichero := protocolo.CarpetaDe(f.Ruta)
	if carpetaFichero != carpeta {
		if n := numeroDeCarpetaDeDisco(protocolo.NombreDe(carpetaFichero)); n > 0 {
			disco = n
			dioDisco = true
		}
	}
	numero := NumeroDePista(nombre)
	if numero >= 100 && !dioDisco && multiDisco {
		disco = numero / 100
		numero = numero % 100
	}
	return pistaFichero{disco: disco, numero: numero, nombre: nombre}
}

// pistaCumple aplica la condición de una pasada (regla 16).
func pistaCumple(p pistaFichero, e PistaEsperada, pasada int) bool {
	mismoDiscoNumero := p.disco == e.Disco && p.numero == e.Numero
	casaTitulo := casaPorTitulo(p.nombre, e.Titulo)
	switch pasada {
	case 1:
		return mismoDiscoNumero && casaTitulo
	case 2:
		return casaTitulo
	default:
		return mismoDiscoNumero && p.numero > 0
	}
}

// casaPorTitulo dice si el título plegado de la esperada aparece como palabra
// dentro del nombre plegado sin extensión (regla 15).
func casaPorTitulo(nombre, titulo string) bool {
	p := busqueda.Plegar(titulo)
	if p == "" {
		return false
	}
	if i := strings.LastIndexByte(nombre, '.'); i >= 0 {
		nombre = nombre[:i]
	}
	t := " " + busqueda.Plegar(nombre) + " "
	return strings.Contains(t, " "+p+" ")
}

// incompletoSinTracklist dice si, sin tracklist, faltan números en la serie
// 1..max (regla 13). Con menos de 3 números distintos no se sabe.
func incompletoSinTracklist(ficheros []Fichero) bool {
	vistos := map[int]bool{}
	max := 0
	for _, f := range ficheros {
		if !EsAudio(Extension(f.Nombre)) {
			continue
		}
		n := NumeroDePista(f.Nombre)
		if n <= 0 {
			continue
		}
		vistos[n] = true
		if n > max {
			max = n
		}
	}
	if len(vistos) < 3 {
		return false
	}
	for i := 1; i <= max; i++ {
		if !vistos[i] {
			return true
		}
	}
	return false
}

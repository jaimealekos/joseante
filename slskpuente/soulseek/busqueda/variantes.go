// Funciones puras de la búsqueda: normalizar la consulta, sacar variantes y
// detectar el eco de los robots de spam. No tocan red, disco ni reloj.
//
// Porte de las reglas de `vespers` (crates/vespers-core/src/search/expand.rs y
// score.rs), sin los actores ni NFKD.
package busqueda

import (
	"strconv"
	"strings"
	"unicode"

	"joseante/slskpuente/soulseek/protocolo"
)

// tablaPlegado lleva cada letra con diacrítico a su base. Go no trae NFKD sin
// golang.org/x/text y no se añaden dependencias; se cubre el alfabeto latino
// que basta para nombres de discos.
var tablaPlegado = construirTablaPlegado()

// gruposPlegado son los caracteres que comparten base.
var gruposPlegado = []struct {
	base   string
	caract string
}{
	{"a", "àáâãäåāăą"},
	{"c", "çćĉċč"},
	{"d", "ďđð"},
	{"e", "èéêëēĕėęě"},
	{"g", "ĝğġģ"},
	{"h", "ĥħ"},
	{"i", "ìíîïĩīĭįı"},
	{"j", "ĵ"},
	{"k", "ķ"},
	{"l", "ĺļľŀł"},
	{"n", "ñńņňŉ"},
	{"o", "òóôõöøōŏő"},
	{"r", "ŕŗř"},
	{"s", "śŝşšſș"},
	{"t", "ţťŧț"},
	{"u", "ùúûüũūŭůűų"},
	{"w", "ŵ"},
	{"y", "ýÿŷ"},
	{"z", "źżž"},
	{"ae", "æ"},
	{"oe", "œ"},
	{"ss", "ß"},
	{"th", "þ"},
}

// construirTablaPlegado da la vuelta a gruposPlegado.
func construirTablaPlegado() map[rune]string {
	tabla := make(map[rune]string)
	for _, grupo := range gruposPlegado {
		for _, r := range grupo.caract {
			tabla[r] = grupo.base
		}
	}
	return tabla
}

// Plegar normaliza una consulta: minúsculas, sin diacríticos y con cada racha
// de separadores convertida en un espacio, sin espacios en los extremos. Se
// conservan letras, dígitos, '&' y '$'.
func Plegar(s string) string {
	var salida strings.Builder
	salida.Grow(len(s))
	ultimoSeparador := true // evita el espacio inicial
	for _, r := range strings.ToLower(s) {
		if r >= 0x0300 && r <= 0x036F { // marcas combinantes sueltas
			continue
		}
		if base, ok := tablaPlegado[r]; ok {
			salida.WriteString(base)
			ultimoSeparador = false
			continue
		}
		if unicode.IsLetter(r) || unicode.IsDigit(r) || r == '&' || r == '$' {
			salida.WriteRune(r)
			ultimoSeparador = false
			continue
		}
		if !ultimoSeparador {
			salida.WriteByte(' ')
			ultimoSeparador = true
		}
	}
	return strings.TrimRight(salida.String(), " ")
}

// palabrasFeat cierran la parte principal de una consulta.
var palabrasFeat = map[string]bool{"feat": true, "ft": true, "featuring": true, "with": true}

// palabrasEdicion se quitan de la consulta, junto con el año que las precede.
var palabrasEdicion = map[string]bool{
	"remaster": true, "remastered": true, "deluxe": true, "expanded": true,
	"anniversary": true, "edition": true, "reissue": true, "bonus": true,
	"mono": true, "stereo": true, "special": true, "limited": true,
	"collectors": true,
}

// articulos se quitan en la última variante si hay al menos cuatro tokens.
var articulos = map[string]bool{"the": true, "a": true, "le": true, "la": true, "los": true, "die": true, "der": true}

// palabrasSpam cierran los nombres de fichero que delatan a un robot.
var palabrasSpam = map[string]bool{
	"mp3": true, "flac": true, "download": true, "full": true, "album": true, "free": true,
}

// romanos cubre los valores i..xii, los que vespers reconoce.
var romanos = []string{"", "i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii"}

// Variantes devuelve las consultas alternativas, de V0 a V7, sin vacías ni
// repetidas. La primera es siempre Plegar(consulta) y V7 va al final.
func Variantes(consulta string) []string {
	p := Plegar(consulta)
	campos := strings.Fields(p)

	var salida []string
	visto := make(map[string]bool)
	añadir := func(v string) {
		if v == "" || visto[v] {
			return
		}
		visto[v] = true
		salida = append(salida, v)
	}

	añadir(p) // V0
	if v, ok := varianteFeat(campos); ok {
		añadir(v) // V1
	}
	if v, ok := varianteAmp(campos); ok {
		añadir(v) // V2
	}
	if v, ok := varianteEdicion(campos); ok {
		añadir(v) // V3
	}
	for _, v := range variantePtPart(campos) { // V4
		añadir(v)
	}
	for _, v := range varianteVol(campos) { // V5
		añadir(v)
	}
	if tieneDiacritico(consulta) { // V6
		añadir(strings.TrimSpace(consulta))
	}
	if v, ok := varianteArticulo(campos); ok && !visto[v] { // V7, siempre al final
		if len(salida) >= 8 {
			salida = salida[:7]
		}
		añadir(v)
	}
	if len(salida) > 8 {
		salida = salida[:8]
	}
	return salida
}

// varianteFeat (V1) corta la consulta en el primer feat/ft/featuring/with que
// aparezca en posición ≥ 2.
func varianteFeat(campos []string) (string, bool) {
	for i := 2; i < len(campos); i++ {
		if palabrasFeat[campos[i]] {
			return strings.Join(campos[:i], " "), true
		}
	}
	return "", false
}

// varianteAmp (V2) alterna entre '&' y 'and'.
func varianteAmp(campos []string) (string, bool) {
	unida := strings.Join(campos, " ")
	if strings.Contains(unida, "&") {
		return strings.ReplaceAll(unida, "&", "and"), true
	}
	cambio := false
	salida := make([]string, len(campos))
	for i, token := range campos {
		if token == "and" {
			salida[i], cambio = "&", true
			continue
		}
		salida[i] = token
	}
	if !cambio {
		return "", false
	}
	return strings.Join(salida, " "), true
}

// varianteEdicion (V3) quita las palabras de edición y el año que las precede.
func varianteEdicion(campos []string) (string, bool) {
	quitar := make([]bool, len(campos))
	cambio := false
	for i, token := range campos {
		if !palabrasEdicion[token] {
			continue
		}
		quitar[i], cambio = true, true
		if i > 0 && esAnio(campos[i-1]) {
			quitar[i-1] = true
		}
	}
	if !cambio {
		return "", false
	}
	resto := make([]string, 0, len(campos))
	for i, token := range campos {
		if !quitar[i] {
			resto = append(resto, token)
		}
	}
	return strings.Join(resto, " "), true
}

// esAnio dice si un token es un año de cuatro cifras que empieza por 1 o 2.
func esAnio(token string) bool {
	if len(token) != 4 || (token[0] != '1' && token[0] != '2') {
		return false
	}
	for i := 1; i < len(token); i++ {
		if token[i] < '0' || token[i] > '9' {
			return false
		}
	}
	return true
}

// variantePtPart (V4) reescribe pt/part con las otras grafías, en arábigo o
// romano, sin repetir la que ya está.
func variantePtPart(campos []string) []string {
	var salida []string
	for i := 0; i+1 < len(campos); i++ {
		if campos[i] != "pt" && campos[i] != "part" {
			continue
		}
		n, ok := numeroDe(campos[i+1])
		if !ok {
			continue
		}
		for _, base := range []string{"pt", "part"} {
			for _, forma := range []string{"a", "r"} {
				numero := strconv.Itoa(n)
				if forma == "r" {
					numero = romanos[n]
				}
				if base == campos[i] && numero == campos[i+1] {
					continue
				}
				nuevo := append([]string(nil), campos...)
				nuevo[i], nuevo[i+1] = base, numero
				salida = append(salida, strings.Join(nuevo, " "))
			}
		}
	}
	return salida
}

// varianteVol (V5) reescribe vol/volume, solo en arábigo.
func varianteVol(campos []string) []string {
	var salida []string
	for i := 0; i+1 < len(campos); i++ {
		if campos[i] != "vol" && campos[i] != "volume" {
			continue
		}
		if _, ok := numeroArabigo(campos[i+1]); !ok {
			continue
		}
		base := "volume"
		if campos[i] == "volume" {
			base = "vol"
		}
		nuevo := append([]string(nil), campos...)
		nuevo[i] = base
		salida = append(salida, strings.Join(nuevo, " "))
	}
	return salida
}

// numeroDe interpreta un número 1..12 en arábigo o romano.
func numeroDe(token string) (int, bool) {
	if n, ok := numeroArabigo(token); ok {
		return n, true
	}
	for n := 1; n < len(romanos); n++ {
		if romanos[n] == token {
			return n, true
		}
	}
	return 0, false
}

// numeroArabigo interpreta un número 1..12 escrito con dígitos.
func numeroArabigo(token string) (int, bool) {
	n, err := strconv.Atoi(token)
	if err != nil || n < 1 || n > 12 {
		return 0, false
	}
	return n, true
}

// tieneDiacritico dice si Plegar cambiaría algún carácter de s en su paso de
// diacríticos (el que distingue V6).
func tieneDiacritico(s string) bool {
	for _, r := range s {
		if unicode.ToLower(r) >= 0x0300 && unicode.ToLower(r) <= 0x036F {
			return true
		}
		if _, ok := tablaPlegado[unicode.ToLower(r)]; ok {
			return true
		}
	}
	return false
}

// varianteArticulo (V7) quita, con cuatro tokens o más, el artículo más largo
// (el primero si empatan) o, si no hay, el último token.
func varianteArticulo(campos []string) (string, bool) {
	if len(campos) < 4 {
		return "", false
	}
	indice := -1
	for i, token := range campos {
		if !articulos[token] {
			continue
		}
		if indice < 0 || len(token) > len(campos[indice]) {
			indice = i
		}
	}
	if indice < 0 {
		indice = len(campos) - 1
	}
	resto := append([]string(nil), campos[:indice]...)
	resto = append(resto, campos[indice+1:]...)
	return strings.Join(resto, " "), true
}

// EsEco detecta el eco de un robot de spam: la raíz del nombre del fichero,
// sin extensión y plegada, es igual a la consulta o la prolonga con una palabra
// de reclamo.
func EsEco(ruta, consultaPlegada string) bool {
	if consultaPlegada == "" {
		return false
	}
	nombre := protocolo.NombreDe(ruta)
	if i := strings.LastIndexByte(nombre, '.'); i >= 0 {
		nombre = nombre[:i]
	}
	raiz := Plegar(nombre)
	if raiz == consultaPlegada {
		return true
	}
	tokensRaiz := strings.Fields(raiz)
	tokensConsulta := strings.Fields(consultaPlegada)
	if len(tokensRaiz) != len(tokensConsulta)+1 {
		return false
	}
	for i, token := range tokensConsulta {
		if tokensRaiz[i] != token {
			return false
		}
	}
	return palabrasSpam[tokensRaiz[len(tokensRaiz)-1]]
}

package protocolo

import (
	"encoding/binary"
	"fmt"
	"unicode/utf8"
)

// lector es un cursor sobre la carga de un mensaje. Toda lectura comprueba
// cuántos bytes quedan antes de tomarlos, de modo que nunca reserva por encima
// de los límites ni entra en pánico.
type lector struct {
	datos  []byte
	pos    int
	codigo uint32
	campo  string // nombre del campo en curso, para los errores
}

// nuevoLector envuelve una carga y asocia el código para los errores.
func nuevoLector(datos []byte, codigo uint32) *lector {
	return &lector{datos: datos, codigo: codigo}
}

// nombreCampo es el campo en curso; "cuerpo" si no se ha fijado ninguno.
func (l *lector) nombreCampo() string {
	if l.campo == "" {
		return "cuerpo"
	}
	return l.campo
}

// quedan devuelve los bytes sin consumir.
func (l *lector) quedan() int { return len(l.datos) - l.pos }

// truncado construye el error de payload agotado, nombrando código y campo.
func (l *lector) truncado() error {
	return fmt.Errorf("%w: código %d, campo %s", ErrTruncado, l.codigo, l.nombreCampo())
}

// tomar devuelve n bytes sin copiarlos.
func (l *lector) tomar(n int) ([]byte, error) {
	if n < 0 || l.pos+n > len(l.datos) {
		return nil, l.truncado()
	}
	s := l.datos[l.pos : l.pos+n]
	l.pos += n
	return s, nil
}

func (l *lector) u8() (uint8, error) {
	b, err := l.tomar(1)
	if err != nil {
		return 0, err
	}
	return b[0], nil
}

func (l *lector) u16() (uint16, error) {
	b, err := l.tomar(2)
	if err != nil {
		return 0, err
	}
	return binary.LittleEndian.Uint16(b), nil
}

func (l *lector) u32() (uint32, error) {
	b, err := l.tomar(4)
	if err != nil {
		return 0, err
	}
	return binary.LittleEndian.Uint32(b), nil
}

func (l *lector) i32() (int32, error) {
	v, err := l.u32()
	return int32(v), err
}

func (l *lector) u64() (uint64, error) {
	b, err := l.tomar(8)
	if err != nil {
		return 0, err
	}
	return binary.LittleEndian.Uint64(b), nil
}

// booleano lee un byte: 0 es falso, cualquier otro verdadero.
func (l *lector) booleano() (bool, error) {
	b, err := l.u8()
	if err != nil {
		return false, err
	}
	return b != 0, nil
}

// cadena lee u32 longitud + bytes y los descodifica (UTF-8 o Windows-1252).
func (l *lector) cadena() (string, error) {
	n, err := l.u32()
	if err != nil {
		return "", err
	}
	if n > MaxCadena {
		return "", fmt.Errorf("%w: código %d, campo %s", ErrCadenaLarga, l.codigo, l.nombreCampo())
	}
	b, err := l.tomar(int(n))
	if err != nil {
		return "", err
	}
	return decodificarCadena(b), nil
}

// cadenaCorta rechaza una longitud que pase de tope antes de consumirla.
func (l *lector) cadenaCorta(tope uint32) ([]byte, error) {
	n, err := l.u32()
	if err != nil {
		return nil, err
	}
	if n > tope {
		return nil, fmt.Errorf("%w: código %d, campo %s", ErrCadenaLarga, l.codigo, l.nombreCampo())
	}
	return l.tomar(int(n))
}

// cuenta lee un contador de lista, rechazándolo antes de reservar.
func (l *lector) cuenta() (int, error) {
	n, err := l.u32()
	if err != nil {
		return 0, err
	}
	if n > MaxLista {
		return 0, fmt.Errorf("%w: código %d, campo %s", ErrListaLarga, l.codigo, l.nombreCampo())
	}
	return int(n), nil
}

// listaConPresupuesto lee un contador y sus elementos. Si presupuesto no es
// nil, descuenta cada elemento del presupuesto común (MaxElementos) antes de
// reservar; tamMin es el menor tamaño en el cable de un elemento, que limita
// la capacidad inicial a lo que cabe en los bytes restantes.
func listaConPresupuesto[T any](l *lector, presupuesto *int, tamMin int, item func(*lector) (T, error)) ([]T, error) {
	n, err := l.cuenta()
	if err != nil {
		return nil, err
	}
	if presupuesto != nil {
		*presupuesto -= n
		if *presupuesto < 0 {
			return nil, fmt.Errorf("%w: código %d, campo %s", ErrListaLarga, l.codigo, l.nombreCampo())
		}
	}
	if n == 0 {
		return nil, nil
	}
	if tamMin < 1 {
		tamMin = 1
	}
	capacidad := n
	if m := l.quedan() / tamMin; capacidad > m {
		capacidad = m
	}
	salida := make([]T, 0, capacidad)
	for i := 0; i < n; i++ {
		v, err := item(l)
		if err != nil {
			return nil, err
		}
		salida = append(salida, v)
	}
	return salida, nil
}

// lista es listaConPresupuesto sin presupuesto común.
func lista[T any](l *lector, tamMin int, item func(*lector) (T, error)) ([]T, error) {
	return listaConPresupuesto(l, nil, tamMin, item)
}

// cp1252Altos es la traducción de los bytes 0x80-0x9F de Windows-1252. Los
// cinco huecos (0x81 0x8D 0x8F 0x90 0x9D) van a su control C1, de modo que la
// traducción es total y nunca falla.
var cp1252Altos = [32]rune{
	0x20AC, 0x0081, 0x201A, 0x0192, 0x201E, 0x2026, 0x2020, 0x2021,
	0x02C6, 0x2030, 0x0160, 0x2039, 0x0152, 0x008D, 0x017D, 0x008F,
	0x0090, 0x2018, 0x2019, 0x201C, 0x201D, 0x2022, 0x2013, 0x2014,
	0x02DC, 0x2122, 0x0161, 0x203A, 0x0153, 0x009D, 0x017E, 0x0178,
}

// decodificarCadena devuelve UTF-8 válido tal cual; si no, traduce byte a byte
// por Windows-1252. Nunca falla.
func decodificarCadena(b []byte) string {
	if utf8.Valid(b) {
		return string(b)
	}
	salida := make([]byte, 0, len(b)*2)
	for _, x := range b {
		if x >= 0x80 && x <= 0x9F {
			salida = utf8.AppendRune(salida, cp1252Altos[x-0x80])
		} else {
			salida = utf8.AppendRune(salida, rune(x))
		}
	}
	return string(salida)
}

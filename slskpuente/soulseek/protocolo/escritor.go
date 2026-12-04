package protocolo

import (
	"bytes"
	"compress/zlib"
	"encoding/binary"
	"fmt"
	"io"
)

// escritor construye una trama o una carga suelta. Si cabecera >= 0, los
// cuatro primeros bytes son el hueco de la longitud, que finalizar parchea.
type escritor struct {
	buf      []byte
	cabecera int
}

// nuevoEscritor crea una carga suelta sin longitud ni código.
func nuevoEscritor() *escritor { return &escritor{cabecera: -1} }

// nuevoEscritorTrama reserva la longitud y escribe el código u32.
func nuevoEscritorTrama(codigo uint32) *escritor {
	e := &escritor{cabecera: 0, buf: make([]byte, 0, 64)}
	e.buf = append(e.buf, 0, 0, 0, 0)
	e.u32(codigo)
	return e
}

// nuevoEscritorTramaInit reserva la longitud y escribe el código u8.
func nuevoEscritorTramaInit(codigo uint8) *escritor {
	e := &escritor{cabecera: 0, buf: make([]byte, 0, 64)}
	e.buf = append(e.buf, 0, 0, 0, 0)
	e.u8(codigo)
	return e
}

func (e *escritor) u8(v uint8) { e.buf = append(e.buf, v) }

func (e *escritor) u16(v uint16) {
	var b [2]byte
	binary.LittleEndian.PutUint16(b[:], v)
	e.buf = append(e.buf, b[:]...)
}

func (e *escritor) u32(v uint32) {
	var b [4]byte
	binary.LittleEndian.PutUint32(b[:], v)
	e.buf = append(e.buf, b[:]...)
}

func (e *escritor) i32(v int32) { e.u32(uint32(v)) }

func (e *escritor) u64(v uint64) {
	var b [8]byte
	binary.LittleEndian.PutUint64(b[:], v)
	e.buf = append(e.buf, b[:]...)
}

// booleano escribe 1 (verdadero) o 0 (falso).
func (e *escritor) booleano(v bool) {
	if v {
		e.u8(1)
	} else {
		e.u8(0)
	}
}

// cadena escribe siempre en UTF-8.
func (e *escritor) cadena(s string) {
	e.u32(uint32(len(s)))
	e.buf = append(e.buf, s...)
}

// bruto añade bytes sin prefijo.
func (e *escritor) bruto(b []byte) { e.buf = append(e.buf, b...) }

// finalizar parchea la longitud (código + carga, nunca la propia longitud) y
// devuelve la trama.
func (e *escritor) finalizar() []byte {
	if e.cabecera >= 0 {
		binary.LittleEndian.PutUint32(e.buf[e.cabecera:], uint32(len(e.buf)-4))
	}
	return e.buf
}

// datos devuelve la carga suelta.
func (e *escritor) datos() []byte { return e.buf }

// comprimir envuelve la carga en zlib con el nivel por defecto.
func comprimir(datos []byte) []byte {
	var b bytes.Buffer
	w := zlib.NewWriter(&b)
	_, _ = w.Write(datos)
	_ = w.Close()
	return b.Bytes()
}

// descomprimir infla la carga con tope MaxInflado; cualquier fallo o exceso es
// ErrZlib, nombrando el código.
func descomprimir(datos []byte, codigo uint32) ([]byte, error) {
	r, err := zlib.NewReader(bytes.NewReader(datos))
	if err != nil {
		return nil, fmt.Errorf("%w: código %d: %v", ErrZlib, codigo, err)
	}
	defer r.Close()
	salida, err := io.ReadAll(io.LimitReader(r, MaxInflado+1))
	if err != nil {
		return nil, fmt.Errorf("%w: código %d: %v", ErrZlib, codigo, err)
	}
	if len(salida) > MaxInflado {
		return nil, fmt.Errorf("%w: código %d: salida mayor de %d bytes", ErrZlib, codigo, MaxInflado)
	}
	return salida, nil
}

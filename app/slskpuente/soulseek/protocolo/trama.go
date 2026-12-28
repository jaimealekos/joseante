// Codifica y decodifica los mensajes de Soulseek que joseante necesita
// (servidor, peer P, init de peer y conexión de fichero F), sin red, sin
// estado y sin pánico ante bytes malformados.
//
// Paquete puro: no toca disco, red ni reloj. Los dialectos con trama son
// servidor (u32 código, 8 MiB) y peer P (u32 código, 32 MiB); el init habla
// u8 código con tope de 4 KiB. Todo entero es little-endian.
package protocolo

import (
	"encoding/binary"
	"errors"
	"fmt"
	"io"
)

// Límites de longitud declarada admitidos en el cable.
const (
	MaxTramaServidor = 8 << 20   // longitud declarada máxima, servidor
	MaxTramaPeer     = 32 << 20  // peer P
	MaxTramaInit     = 4 << 10   // init
	MaxCadena        = 64 << 10  // bytes de una cadena
	MaxRutaFichero   = 4 << 10   // bytes de la ruta o la extensión de un fichero
	MaxLista         = 4_194_304 // un contador de lista
	MaxElementos     = 1_000_000 // carpetas + ficheros sumados en un mensaje
	MaxInflado       = 8 << 20   // zlib de FileSearchResponse y FolderContentsResponse
	VersionMayor     = 177       // rango experimental
	VersionMenor     = 1
)

// maxImagen es el tope de la imagen de UserInfoResponse (1 MiB); se descarta
// al leer.
const maxImagen = 1 << 20

// Errores; se envuelven con fmt.Errorf("%w: ...") añadiendo código y campo.
var (
	ErrTramaGrande = errors.New("trama más larga que el máximo permitido")
	ErrTramaCorta  = errors.New("trama sin código")
	ErrTruncado    = errors.New("mensaje truncado")
	ErrCadenaLarga = errors.New("cadena más larga que el máximo permitido")
	ErrListaLarga  = errors.New("lista con demasiados elementos")
	ErrZlib        = errors.New("zlib inválido o demasiado grande")
)

// Dialecto es el conjunto de reglas de trama de una conexión.
type Dialecto int

const (
	DialectoServidor Dialecto = iota // u32 código, MaxTramaServidor
	DialectoPeer                     // u32 código, MaxTramaPeer
	DialectoInit                     // u8 código, MaxTramaInit
)

// maxTrama devuelve el tope de longitud declarada del dialecto.
func (d Dialecto) maxTrama() uint32 {
	switch d {
	case DialectoServidor:
		return MaxTramaServidor
	case DialectoPeer:
		return MaxTramaPeer
	default:
		return MaxTramaInit
	}
}

// codigoEsU8 dice si el código del dialecto ocupa un byte (init).
func (d Dialecto) codigoEsU8() bool { return d == DialectoInit }

// Mensaje es cualquier mensaje con trama de los tres dialectos.
type Mensaje interface {
	Codigo() uint32
	Trama() []byte // trama completa lista para escribir (longitud incluida)
}

// LeerTrama lee una trama entera de r y devuelve su código y la carga (sin
// longitud ni código). io.EOF solo si r se acaba justo antes de una trama;
// io.ErrUnexpectedEOF si se corta a medias. La reserva crece en trozos de como
// mucho 64 KiB, nunca según la longitud declarada.
func LeerTrama(r io.Reader, d Dialecto) (codigo uint32, carga []byte, err error) {
	var cabecera [4]byte
	n, err := io.ReadFull(r, cabecera[:])
	if err != nil {
		// Justo antes de una trama: io.EOF. Cortada a medias (o un error de
		// lectura real: timeout, ErrClosed, reset): se devuelve tal cual salvo
		// el EOF parcial, que es ErrUnexpectedEOF.
		if err == io.EOF && n == 0 {
			return 0, nil, io.EOF
		}
		if err == io.ErrUnexpectedEOF || err == io.EOF {
			return 0, nil, io.ErrUnexpectedEOF
		}
		return 0, nil, err
	}
	longitud := binary.LittleEndian.Uint32(cabecera[:])
	if longitud > d.maxTrama() {
		return 0, nil, fmt.Errorf("%w: %d bytes (máximo %d)", ErrTramaGrande, longitud, d.maxTrama())
	}
	minimo := uint32(4)
	if d.codigoEsU8() {
		minimo = 1
	}
	if longitud < minimo {
		return 0, nil, fmt.Errorf("%w: longitud %d", ErrTramaCorta, longitud)
	}

	// La reserva inicial se limita a 64 KiB: la longitud declarada no se
	// reserva de golpe y el búfer crece solo según llegan los bytes.
	carga = make([]byte, 0, min(int(longitud), 64<<10))
	bloque := make([]byte, 64<<10)
	restante := int(longitud)
	for restante > 0 {
		trozo := restante
		if trozo > len(bloque) {
			trozo = len(bloque)
		}
		n, err := io.ReadFull(r, bloque[:trozo])
		carga = append(carga, bloque[:n]...)
		restante -= n
		if err != nil {
			if err == io.EOF {
				err = io.ErrUnexpectedEOF
			}
			return 0, nil, err
		}
	}
	if d.codigoEsU8() {
		return uint32(carga[0]), carga[1:], nil
	}
	return binary.LittleEndian.Uint32(carga[:4]), carga[4:], nil
}

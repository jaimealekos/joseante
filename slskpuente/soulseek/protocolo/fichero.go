package protocolo

import (
	"encoding/binary"
	"fmt"
	"io"
	"math"
)

// CodificarInicioFichero devuelve los 4 bytes del token de la conexión F (los
// manda quien sube).
func CodificarInicioFichero(token uint32) []byte {
	salida := make([]byte, 4)
	binary.LittleEndian.PutUint32(salida, token)
	return salida
}

// LeerInicioFichero lee los 4 bytes del token de la conexión F.
func LeerInicioFichero(r io.Reader) (uint32, error) {
	var b [4]byte
	if _, err := io.ReadFull(r, b[:]); err != nil {
		return 0, err
	}
	return binary.LittleEndian.Uint32(b[:]), nil
}

// CodificarDesplazamiento devuelve los 8 bytes del desplazamiento de reanudación
// (los manda quien baja).
func CodificarDesplazamiento(desde int64) []byte {
	salida := make([]byte, 8)
	binary.LittleEndian.PutUint64(salida, uint64(desde))
	return salida
}

// LeerDesplazamiento lee los 8 bytes del desplazamiento. El −1 de Soulseek NS
// (0xFFFFFFFFFFFFFFFF) se trata como 0 (reanudar desde el principio); otro
// valor por encima de math.MaxInt64 es ErrTruncado.
func LeerDesplazamiento(r io.Reader) (int64, error) {
	var b [8]byte
	if _, err := io.ReadFull(r, b[:]); err != nil {
		return 0, err
	}
	v := binary.LittleEndian.Uint64(b[:])
	if v == math.MaxUint64 {
		return 0, nil
	}
	if v > math.MaxInt64 {
		return 0, fmt.Errorf("%w: desplazamiento %d", ErrTruncado, v)
	}
	return int64(v), nil
}

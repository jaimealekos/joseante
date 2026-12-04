package protocolo

import (
	"crypto/rand"
	"encoding/binary"
	"strings"
	"sync/atomic"
)

// Resultado es lo que un usuario respondió a una búsqueda, crudo. Lo construye
// slsk-busqueda desde un FileSearchResponse y lo consume slsk-puntuacion.
type Resultado struct {
	Usuario   string
	Ficheros  []Fichero // Ruta = ruta de red completa
	SlotLibre bool
	Velocidad int // bytes/s
	Cola      int
}

// CarpetaDe devuelve todo lo anterior al último '\' ("" si no hay).
func CarpetaDe(ruta string) string {
	i := strings.LastIndexByte(ruta, '\\')
	if i < 0 {
		return ""
	}
	return ruta[:i]
}

// NombreDe devuelve lo posterior al último '\'.
func NombreDe(ruta string) string {
	i := strings.LastIndexByte(ruta, '\\')
	if i < 0 {
		return ruta
	}
	return ruta[i+1:]
}

// Motivos de rechazo literales del protocolo.
const (
	MotivoBanned           = "Banned"
	MotivoCancelled        = "Cancelled"
	MotivoComplete         = "Complete"
	MotivoFileNotShared    = "File not shared."
	MotivoFileReadError    = "File read error."
	MotivoPendingShutdown  = "Pending shutdown."
	MotivoQueued           = "Queued"
	MotivoTooManyFiles     = "Too many files"
	MotivoTooManyMegabytes = "Too many megabytes"
)

// contadorToken es el estado de NuevoToken; arranca en un valor aleatorio.
var contadorToken = semillaToken()

// semillaToken obtiene un entero aleatorio no nulo; si falla, usa 1.
func semillaToken() uint32 {
	var b [4]byte
	if _, err := rand.Read(b[:]); err == nil {
		if v := binary.LittleEndian.Uint32(b[:]); v != 0 {
			return v
		}
	}
	return 1
}

// NuevoToken devuelve un contador atómico de proceso que nunca repite mientras
// no dé la vuelta y nunca vale 0.
func NuevoToken() uint32 {
	for {
		actual := atomic.LoadUint32(&contadorToken)
		siguiente := actual + 1
		if siguiente == 0 {
			siguiente = 1
		}
		if atomic.CompareAndSwapUint32(&contadorToken, actual, siguiente) {
			return siguiente
		}
	}
}

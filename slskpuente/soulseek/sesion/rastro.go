package sesion

import (
	"fmt"
	"sort"
	"strings"
	"time"
)

// rastroTrasLogin es cuánto tiempo, tras entrar, se anotan los mensajes del
// servidor. Sirve para ver si el servidor avisa de algo (castigo a la cuenta,
// búsquedas bloqueadas) cuando las búsquedas vuelven sin respuestas.
const rastroTrasLogin = 60 * time.Second

// Códigos de servidor que traen texto para una persona. De un mensaje privado
// solo se anota la longitud: su texto es de otro usuario y no va al registro.
const (
	codigoMensajePrivado = 22  // MessageUser
	codigoAvisoAdmin     = 66  // AdminMessage
	codigoFrasesVetadas  = 160 // ExcludedSearchPhrases
)

// maxTextoRastro acota el texto anotado de un mensaje.
const maxTextoRastro = 400

// rastroLogin anota lo que dice el servidor en el primer minuto tras entrar:
// los mensajes para una persona, uno a uno, y del resto solo
// cuántos llegan de cada código, en una línea al final. Anotar cada mensaje
// suelto llenaba el registro del sistema: una búsqueda popular trae miles de
// ConnectToPeer (código 18) en segundos y borraba el resto del registro.
type rastroLogin struct {
	inicio  time.Time
	cuentas map[uint32]int
	cerrado bool
}

func nuevoRastroLogin(inicio time.Time) *rastroLogin {
	return &rastroLogin{inicio: inicio, cuentas: make(map[uint32]int)}
}

// anotar registra un mensaje recibido en el instante ahora. Pasado el minuto,
// deja el resumen una sola vez y no anota más.
func (r *rastroLogin) anotar(ahora time.Time, codigo uint32, carga []byte) {
	if r.cerrado {
		return
	}
	if ahora.Sub(r.inicio) >= rastroTrasLogin {
		r.cerrar()
		return
	}
	switch codigo {
	case codigoMensajePrivado:
		registrar("mensaje %d del servidor: %d bytes", codigo, len(carga))
	case codigoAvisoAdmin, codigoFrasesVetadas:
		registrar("mensaje %d del servidor: %q", codigo, textoLegible(carga))
	default:
		r.cuentas[codigo]++
	}
}

// cerrar deja el resumen de códigos contados, si no se dejó ya.
func (r *rastroLogin) cerrar() {
	if r.cerrado {
		return
	}
	r.cerrado = true
	registrar("mensajes del servidor tras entrar (código×cantidad): %s", r.resumen())
}

// resumen da las cuentas ordenadas por código, p. ej. "18×5787 102×1".
func (r *rastroLogin) resumen() string {
	codigos := make([]int, 0, len(r.cuentas))
	for c := range r.cuentas {
		codigos = append(codigos, int(c))
	}
	sort.Ints(codigos)
	partes := make([]string, len(codigos))
	for i, c := range codigos {
		partes[i] = fmt.Sprintf("%d×%d", c, r.cuentas[uint32(c)])
	}
	return strings.Join(partes, " ")
}

// textoLegible deja los caracteres imprimibles de la carga y cambia el resto
// por un punto, hasta maxTextoRastro.
func textoLegible(carga []byte) string {
	var b strings.Builder
	for _, c := range carga {
		if b.Len() >= maxTextoRastro {
			break
		}
		if c >= 0x20 && c < 0x7f || c >= 0x80 {
			b.WriteByte(c)
		} else {
			b.WriteByte('.')
		}
	}
	return b.String()
}

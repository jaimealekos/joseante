package red

import (
	"fmt"
	"log"
	"net"
	"sync"
	"time"
)

// espera es la espera de una conexión F de un usuario y un token. Llega como
// mucho una.
type espera struct {
	usuario string
	token   uint32
	ch      chan ConexionFichero

	temporizador *time.Timer

	mu        sync.Mutex
	cancelada bool
	entregada bool
	conn      net.Conn
}

// EsperarFichero registra la espera de la conexión F de ese usuario con ese
// token. Llega como mucho una; el canal tiene búfer 1. La función cancela la espera (si ya llegó
// y nadie la recogió, la cierra). Dos esperas del mismo token dan
// ErrEsperaRepetida en la segunda.
func (r *Red) EsperarFichero(usuario string, token uint32) (<-chan ConexionFichero, func(), error) {
	r.mu.Lock()
	if r.cerrada {
		r.mu.Unlock()
		return nil, nil, ErrCerrada
	}
	if _, ok := r.esperas[token]; ok {
		r.mu.Unlock()
		return nil, nil, fmt.Errorf(
			"%w: Ya hay una descarga esperando la conexión con el token %d", ErrEsperaRepetida, token)
	}
	e := &espera{usuario: usuario, token: token, ch: make(chan ConexionFichero, 1)}
	r.esperas[token] = e
	r.mu.Unlock()

	var una sync.Once
	cancelar := func() {
		una.Do(func() { r.cancelarEspera(e) })
	}
	temporizador := time.AfterFunc(r.o.EsperaFichero, cancelar)
	e.mu.Lock()
	e.temporizador = temporizador
	e.mu.Unlock()
	return e.ch, cancelar, nil
}

// entregarFichero casa una conexión F recién identificada con su espera. Sin
// espera, o si la conexión es de otro usuario, se cierra (nunca se confía en una
// F sin espera); la espera ajena sigue viva para que nadie la tumbe adivinando
// el token.
func (r *Red) entregarFichero(usuario string, token uint32, conn net.Conn) {
	r.mu.Lock()
	e := r.esperas[token]
	if e != nil && e.usuario != usuario {
		esperado := e.usuario
		r.mu.Unlock()
		log.Printf("[soulseek/red] %q mandó una conexión F con un token de %q: se cierra", usuario, esperado)
		conn.Close()
		return
	}
	if e != nil {
		delete(r.esperas, token)
	}
	r.mu.Unlock()

	if e == nil {
		conn.Close()
		return
	}
	e.entregar(ConexionFichero{Usuario: usuario, Token: token, Conn: conn})
}

// cancelarEspera borra la espera y, si ya había llegado una conexión y nadie la
// recogió, la cierra. Idempotente.
func (r *Red) cancelarEspera(e *espera) {
	e.mu.Lock()
	if e.cancelada {
		e.mu.Unlock()
		return
	}
	e.cancelada = true
	conn := e.conn
	temporizador := e.temporizador
	e.mu.Unlock()

	if temporizador != nil {
		temporizador.Stop()
	}

	r.mu.Lock()
	if r.esperas[e.token] == e {
		delete(r.esperas, e.token)
	}
	r.mu.Unlock()

	if conn != nil {
		select {
		case cf := <-e.ch:
			cf.Conn.Close()
		default:
		}
	}
}

// entregar pone la conexión en el canal o la cierra si la espera ya se canceló
// o superó su plazo.
func (e *espera) entregar(cf ConexionFichero) {
	e.mu.Lock()
	if e.cancelada || e.entregada {
		e.mu.Unlock()
		cf.Conn.Close()
		return
	}
	e.entregada = true
	e.conn = cf.Conn
	e.mu.Unlock()

	select {
	case e.ch <- cf:
	default:
		cf.Conn.Close()
		return
	}

	// Si la cancelación llegó entre la marca y el envío, nadie la recogerá.
	e.mu.Lock()
	cancelada := e.cancelada
	e.mu.Unlock()
	if cancelada {
		select {
		case sobrante := <-e.ch:
			sobrante.Conn.Close()
		default:
		}
	}
}

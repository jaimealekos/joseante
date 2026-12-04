// Mantiene la única conexión TCP con el servidor de Soulseek: login,
// secuencia de arranque, keepalive, reconexión y reparto de mensajes. Usa
// slsk-protocolo y no depende de nada externo a la biblioteca estándar.
//
// La sesión vive en una gorrutina (el bucle de conexión) y expone métodos
// seguros desde otras gorrutinas: Enviar, Suscribir, Estado, Reconectar y
// CambiarCuenta. AlCambiar se llama fuera de los cerrojos.
package sesion

import (
	"context"
	"errors"
	"fmt"
	"log"
	"math/rand/v2"
	"net"
	"os"
	"sync"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
)

// Conexion es el estado de la conexión con el servidor de Soulseek.
type Conexion string

const (
	Apagado      Conexion = "apagado"      // antes de Arrancar o tras Parar
	Conectando   Conexion = "conectando"   // marcando o esperando la respuesta al login
	Conectado    Conexion = "conectado"    // login aceptado y secuencia enviada
	Reintentando Conexion = "reintentando" // esperando para volver a marcar
	Expulsado    Conexion = "expulsado"    // Relogged: no reintenta hasta Reconectar
	Credenciales Conexion = "credenciales" // usuario/contraseña rechazados: no reintenta hasta CambiarCuenta o Reconectar
	Desconectado Conexion = "desconectado" // Desconectar: no reintenta hasta Reconectar o CambiarCuenta
	Caido        Conexion = "caido"        // IntentosCaido fallos seguidos: reintenta cada EsperaCaido
)

// Marcador abre la conexión TCP con el servidor. Inyectable en pruebas.
type Marcador func(ctx context.Context, direccion string) (net.Conn, error)

// Opciones configura una Sesion. Los tiempos a cero toman su valor por
// defecto de core/tuning.rs.
type Opciones struct {
	Usuario, Contrasena string
	Direccion           string                       // "" = "server.slsknet.org:2242"
	Marcar              Marcador                     // nil = net.Dialer con Timeout 10 s y KeepAlive
	PuertoEscucha       func() uint32                // puerto real de slsk-red, leído en cada login; obligatorio
	AlCambiar           func(c Conexion, err string) // opcional; se llama en cada cambio de estado
	EmpezarDesconectada bool                         // true = Arrancar deja Desconectado sin marcar hasta Reconectar

	TiempoLogin     time.Duration  // 30 s: marcar + respuesta al login
	EsperaBase      time.Duration  // 5 s
	FactorEspera    float64        // 1,8
	EsperaTope      time.Duration  // 300 s
	EsperaTopeLleno time.Duration  // 600 s, tras SVRFULL
	Variacion       float64        // 0,25 (± 25 %)
	Estable         time.Duration  // 60 s conectado seguido pone a cero los fallos
	IntentosCaido   int            // 10
	EsperaCaido     time.Duration  // 10 min
	SilencioPing    time.Duration  // 300 s sin recibir nada → un ServerPing
	SilencioMuerte  time.Duration  // 60 s más sin recibir nada → se da por muerta
	TiempoEscritura time.Duration  // 60 s de plazo por escritura
	Azar            func() float64 // nil = math/rand/v2; devuelve [0,1)
}

// ErrDesconectada se devuelve al intentar enviar sin sesión Conectado.
var ErrDesconectada = errors.New("no hay conexión con el servidor de Soulseek")

// direccionPorDefecto es el servidor público de Soulseek.
const direccionPorDefecto = "server.slsknet.org:2242"

// buferSuscriptor es el búfer de cada canal de Suscribir. Una búsqueda
// popular trae cientos de ConnectToPeer en el mismo segundo (medido el 30-10:
// «daft punk discovery», 596 descartados con 256); 4096 absorbe la ráfaga.
const buferSuscriptor = 4096

// TiempoLoginPorDefecto es el plazo de marcar y recibir respuesta al login
// cuando Opciones.TiempoLogin llega a cero.
const TiempoLoginPorDefecto = 30 * time.Second

// registro es el registrador del paquete (mensajes descartados, tramas rotas).
var registro = log.New(os.Stderr, "soulseek/sesion: ", log.LstdFlags)

// registrar anota un aviso del bucle de conexión.
func registrar(formato string, args ...any) {
	registro.Printf(formato, args...)
}

// Sesion es una conexión con el servidor de Soulseek y su estado.
type Sesion struct {
	o Opciones

	mu          sync.Mutex
	usuario     string
	contrasena  string
	conexion    Conexion
	ultimoError string
	conn        net.Conn
	arrancada   bool
	cancelar    context.CancelFunc
	terminado   chan struct{}
	fallos      int
	reiniciar   bool
	desconectar bool

	escritura sync.Mutex

	subs  map[uint32][]*suscriptor
	todos []*suscriptor
	senal chan struct{}
}

// suscriptor es la suscripción de un consumidor a ciertos códigos.
type suscriptor struct {
	ch      chan protocolo.Mensaje
	una     sync.Once
	todos   bool
	codigos []uint32
}

// Nueva construye una sesión sin arrancar, rellenando los valores por defecto.
func Nueva(o Opciones) *Sesion {
	if o.PuertoEscucha == nil {
		panic("sesion.Nueva: Opciones.PuertoEscucha es obligatorio")
	}
	if o.Direccion == "" {
		o.Direccion = direccionPorDefecto
	}
	if o.Marcar == nil {
		o.Marcar = marcadorPorDefecto
	}
	aplicarTiempos(&o)
	return &Sesion{
		o:          o,
		usuario:    o.Usuario,
		contrasena: o.Contrasena,
		conexion:   Apagado,
		subs:       map[uint32][]*suscriptor{},
		senal:      make(chan struct{}, 1),
	}
}

// aplicarTiempos completa con los valores por defecto los tiempos a cero.
func aplicarTiempos(o *Opciones) {
	if o.TiempoLogin <= 0 {
		o.TiempoLogin = TiempoLoginPorDefecto
	}
	if o.EsperaBase <= 0 {
		o.EsperaBase = 5 * time.Second
	}
	if o.FactorEspera <= 0 {
		o.FactorEspera = 1.8
	}
	if o.EsperaTope <= 0 {
		o.EsperaTope = 300 * time.Second
	}
	if o.EsperaTopeLleno <= 0 {
		o.EsperaTopeLleno = 600 * time.Second
	}
	if o.Variacion == 0 {
		o.Variacion = 0.25
	}
	if o.Estable <= 0 {
		o.Estable = 60 * time.Second
	}
	if o.IntentosCaido <= 0 {
		o.IntentosCaido = 10
	}
	if o.EsperaCaido <= 0 {
		o.EsperaCaido = 10 * time.Minute
	}
	if o.SilencioPing <= 0 {
		o.SilencioPing = 300 * time.Second
	}
	if o.SilencioMuerte <= 0 {
		o.SilencioMuerte = 60 * time.Second
	}
	if o.TiempoEscritura <= 0 {
		o.TiempoEscritura = 60 * time.Second
	}
	if o.Azar == nil {
		o.Azar = func() float64 { return rand.Float64() }
	}
}

// marcadorPorDefecto abre TCP con un plazo de 10 s y keepalive.
func marcadorPorDefecto(ctx context.Context, direccion string) (net.Conn, error) {
	d := net.Dialer{
		Timeout: 10 * time.Second,
		KeepAliveConfig: net.KeepAliveConfig{
			Enable:   true,
			Idle:     60 * time.Second,
			Interval: 10 * time.Second,
			Count:    6,
		},
	}
	return d.DialContext(ctx, "tcp", direccion)
}

// Usuario devuelve el usuario de la cuenta actual.
func (s *Sesion) Usuario() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.usuario
}

// clave devuelve la contraseña de la cuenta actual (nunca sale de aquí).
func (s *Sesion) clave() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.contrasena
}

// Estado devuelve el estado y el último error en castellano ("" si no hay).
func (s *Sesion) Estado() (Conexion, string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.conexion, s.ultimoError
}

// cambiarEstado fija el estado y el error; avisa a AlCambiar fuera del cerrojo
// y solo cuando el estado cambia. Devuelve true si hubo cambio. Deja rastro en
// el log de los cambios que importan (conectado, rechazo, expulsión,
// desconexión); el reintento lo anota el bucle con su espera.
func (s *Sesion) cambiarEstado(c Conexion, err string) bool {
	s.mu.Lock()
	cambio := s.conexion != c
	s.conexion = c
	s.ultimoError = err
	usuario := s.usuario
	cb := s.o.AlCambiar
	s.mu.Unlock()
	if cambio {
		switch c {
		case Conectado:
			log.Printf("[soulseek/sesion] conectado como %s", usuario)
		case Credenciales:
			log.Printf("[soulseek/sesion] login rechazado: %s", err)
		case Expulsado:
			log.Printf("[soulseek/sesion] expulsado porque la cuenta se abrió en otro sitio")
		case Desconectado:
			log.Printf("[soulseek/sesion] desconectado")
		}
		if cb != nil {
			cb(c, err)
		}
	}
	return cambio
}

// Enviar escribe la trama del mensaje si hay sesión Conectado; si no,
// ErrDesconectada. Seguro desde varias gorrutinas.
func (s *Sesion) Enviar(m protocolo.Mensaje) error {
	s.mu.Lock()
	if s.conexion != Conectado || s.conn == nil {
		s.mu.Unlock()
		return ErrDesconectada
	}
	conn := s.conn
	s.mu.Unlock()
	if err := s.escribir(conn, m); err != nil {
		conn.Close()
		return fmt.Errorf("no se pudo enviar al servidor de Soulseek: %w", err)
	}
	return nil
}

// escribir escribe una trama tomando el cerrojo de escritura y con el plazo
// TiempoEscritura.
func (s *Sesion) escribir(conn net.Conn, m protocolo.Mensaje) error {
	return s.escribirHasta(conn, m, time.Now().Add(s.o.TiempoEscritura))
}

// escribirHasta es escribir con un plazo explícito (el del login).
func (s *Sesion) escribirHasta(conn net.Conn, m protocolo.Mensaje, hasta time.Time) error {
	s.escritura.Lock()
	defer s.escritura.Unlock()
	if err := conn.SetWriteDeadline(hasta); err != nil {
		return err
	}
	return escribirTodo(conn, m.Trama())
}

// escribirTodo escribe todos los bytes, repitiendo si Write es parcial.
func escribirTodo(w net.Conn, b []byte) error {
	for len(b) > 0 {
		n, err := w.Write(b)
		if err != nil {
			return err
		}
		b = b[n:]
	}
	return nil
}

// Suscribir devuelve un canal que recibe los mensajes del servidor con esos
// códigos y una función de baja idempotente. Sin códigos: recibe todos los no
// Ignorado. El canal tiene búfer de buferSuscriptor y nunca bloquea al bucle de lectura:
// si se llena, el mensaje se descarta para ese suscriptor y se registra.
func (s *Sesion) Suscribir(codigos ...uint32) (<-chan protocolo.Mensaje, func()) {
	sub := &suscriptor{ch: make(chan protocolo.Mensaje, buferSuscriptor)}
	s.mu.Lock()
	if len(codigos) == 0 {
		sub.todos = true
		s.todos = append(s.todos, sub)
	} else {
		sub.codigos = append([]uint32(nil), codigos...)
		for _, c := range codigos {
			s.subs[c] = append(s.subs[c], sub)
		}
	}
	s.mu.Unlock()
	return sub.ch, func() { s.baja(sub) }
}

// baja quita un suscriptor y cierra su canal una sola vez.
func (s *Sesion) baja(sub *suscriptor) {
	sub.una.Do(func() {
		s.mu.Lock()
		defer s.mu.Unlock()
		if sub.todos {
			s.todos = quitarSuscriptor(s.todos, sub)
		} else {
			for _, c := range sub.codigos {
				s.subs[c] = quitarSuscriptor(s.subs[c], sub)
				if len(s.subs[c]) == 0 {
					delete(s.subs, c)
				}
			}
		}
		close(sub.ch)
	})
}

// quitarSuscriptor devuelve la lista sin el suscriptor dado.
func quitarSuscriptor(lista []*suscriptor, sub *suscriptor) []*suscriptor {
	for i, x := range lista {
		if x == sub {
			return append(lista[:i], lista[i+1:]...)
		}
	}
	return lista
}

// repartir entrega el mensaje a los suscriptores de su código sin bloquearse.
// Se hace con el cerrojo tomado para que la baja no cierre un canal en uso.
func (s *Sesion) repartir(m protocolo.Mensaje) {
	if _, ignorado := m.(protocolo.Ignorado); ignorado {
		return
	}
	cod := m.Codigo()
	s.mu.Lock()
	destinos := make([]*suscriptor, 0, len(s.todos)+len(s.subs[cod]))
	destinos = append(destinos, s.todos...)
	destinos = append(destinos, s.subs[cod]...)
	descartes := 0
	for _, sub := range destinos {
		select {
		case sub.ch <- m:
		default:
			descartes++
		}
	}
	s.mu.Unlock()
	if descartes > 0 {
		registrar("se descartaron %d mensajes de código %d por suscriptores lentos", descartes, cod)
	}
}

// despertar avisa al bucle de que reconecte ya (señal no bloqueante).
func (s *Sesion) despertar() {
	select {
	case s.senal <- struct{}{}:
	default:
	}
}

// Paquete red porta el puerto de escucha de Soulseek y las conexiones con
// otros usuarios: conexiones P (mensajes de peer) entrantes y salientes con
// carrera directa/indirecta, conexiones F entregadas por token y las
// respuestas que joseante da por su cuenta (no comparte nada). Una gorrutina por
// conexión, canales y context.Context.
package red

import (
	"context"
	"errors"
	"fmt"
	"log"
	"net"
	"sync"
	"sync/atomic"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
)

// Valores por defecto de Opciones (core/tuning.rs:88-123).
const (
	puertoPorDefecto              = 2234
	intentosPuertoPorDefecto      = 5
	tiempoMarcadoPorDefecto       = 10 * time.Second
	tiempoSaludoPorDefecto        = 5 * time.Second
	esperaIndirectaPorDefecto     = 20 * time.Second
	presupuestoPorDefecto         = 30 * time.Second
	inactividadPorDefecto         = 60 * time.Second
	enfriamientoPorDefecto        = 5 * time.Second
	tiempoEscrituraPorDefecto     = 60 * time.Second
	maxMensajesSegPorDefecto      = 32
	maxSaludosPorDefecto          = 256
	maxSaludosPorIPPorDefecto     = 8
	maxMarcadosPorDefecto         = 64
	maxConnectToPeerPorDefecto    = 1024
	maxIlegiblesPorDefecto        = 16
	esperaFicheroPorDefecto       = 60 * time.Second
	maxConexionesPPorDefecto      = 500
	maxConexionesPPorIPPorDefecto = 8
	buferSuscriptor               = 256
	canalEventosIntento           = 8
	divisionesRevisionInactivo    = 6

	// esperaAceptarInicial, esperaAceptarMaxima e intervaloAvisoAceptar gobiernan
	// el bucle de aceptar ante un error que no es el cierre del listener: espera
	// creciente desde la inicial hasta la máxima y, como mucho, un aviso de
	// registro por intervalo.
	esperaAceptarInicial  = 10 * time.Millisecond
	esperaAceptarMaxima   = time.Second
	intervaloAvisoAceptar = time.Minute
	// intervaloAvisoRechazo limita a una línea por minuto el aviso de P
	// rechazadas por tope, con el número acumulado.
	intervaloAvisoRechazo = time.Minute
	// intervaloDiagnostico es cada cuánto se resume en el registro el estado de
	// las conexiones.
	intervaloDiagnostico = 10 * time.Minute
)

// Servidor es lo que red necesita de la sesión (*sesion.Sesion lo cumple).
type Servidor interface {
	Usuario() string
	Enviar(m protocolo.Mensaje) error
	Suscribir(codigos ...uint32) (<-chan protocolo.Mensaje, func())
}

// Opciones configura la red. Los campos de tiempo e enteros a cero usan el
// valor por defecto documentado.
type Opciones struct {
	Servidor Servidor
	Puerto   int // preferido; se prueba Puerto..Puerto+IntentosPuerto
	// Escuchar, si no es nil, sustituye a net.Listen("tcp", ":<p>").
	Escuchar func(direccion string) (net.Listener, error)
	// Marcar, si no es nil, sustituye a net.Dialer{Timeout: TiempoMarcado}.
	Marcar func(ctx context.Context, direccion string) (net.Conn, error)

	IntentosPuerto  int           // 5 → hasta Puerto+5
	TiempoMarcado   time.Duration // 10 s
	TiempoSaludo    time.Duration // 5 s: init de entrada o FileTransferInit
	EsperaIndirecta time.Duration // 20 s
	Presupuesto     time.Duration // 30 s por intento de conexión
	Inactividad     time.Duration // 60 s sin tráfico → se cierra la P
	Enfriamiento    time.Duration // 5 s tras un fallo con un usuario
	TiempoEscritura time.Duration // 60 s
	MaxMensajesSeg  int           // 32 mensajes/s en una P → se cierra
	MaxSaludos      int           // 256 saludos de entrada a la vez
	MaxSaludosPorIP int           // 8
	MaxMarcados     int           // 64 marcados e intentos salientes a la vez
	// 1024 ConnectToPeer atendiéndose o en cola sobre los marcados; al pasarlo se
	// contesta CantConnectToPeer. Generoso: una búsqueda popular trae ráfagas.
	MaxConnectToPeer int
	MaxIlegibles     int           // 16 mensajes ilegibles en una P → se cierra
	EsperaFichero    time.Duration // 60 s: vida máxima de una espera de F
	// 500 conexiones P a la vez. Al llegar al tope se cierran primero las
	// inactivas más viejas; si no hay ninguna, se rechaza la nueva.
	MaxConexionesP int
	// 8 conexiones P vivas por IP remota. Al pasarlo se rechaza la nueva (la
	// que sustituye a la del mismo usuario no cuenta).
	MaxConexionesPPorIP int
}

// MensajeDePeer es un mensaje recibido por una conexión P.
type MensajeDePeer struct {
	Usuario string // el de la conexión (PeerInit o ConnectToPeer)
	Mensaje protocolo.Mensaje
}

// ConexionFichero es una conexión F ya identificada por su token. Quien la
// recibe es su dueño y la cierra.
type ConexionFichero struct {
	Usuario string
	Token   uint32
	Conn    net.Conn
}

var (
	ErrInalcanzable = errors.New("no se pudo conectar con el usuario")
	// ErrDesconectado acompaña a ErrInalcanzable cuando el servidor no tiene
	// dirección para el usuario porque no está conectado a Soulseek.
	ErrDesconectado   = errors.New("el usuario está desconectado de Soulseek")
	ErrCerrada        = errors.New("la red de Soulseek está cerrada")
	ErrEsperaRepetida = errors.New("ya hay alguien esperando ese token")
	// errDemasiadasConexiones rechaza una P nueva cuando se llegó al tope y no
	// hay ninguna inactiva que cerrar. No se exporta: solo lo ve la propia red.
	errDemasiadasConexiones = errors.New("demasiadas conexiones de pares")
)

// FaseConexion es el punto de un intento de conexión saliente con un usuario.
type FaseConexion string

const (
	FaseNinguna      FaseConexion = ""             // sin intento en curso
	FaseDirecta      FaseConexion = "directa"      // marcando al peer (o esperando su dirección)
	FaseIndirecta    FaseConexion = "indirecta"    // la directa falló; se espera que el peer nos marque
	FaseDesconectado FaseConexion = "desconectado" // el servidor dice que el usuario no está conectado
)

// Red reúne la escucha y todas las conexiones con peers.
type Red struct {
	o Opciones

	mu      sync.Mutex
	cerrada bool
	puerto  int
	escucha net.Listener
	hecho   chan struct{}
	wg      sync.WaitGroup

	ctx       context.Context
	cancelar  context.CancelFunc
	canalServ <-chan protocolo.Mensaje
	bajaServ  func()

	pConns     map[string]*conexion
	conexiones map[*conexion]struct{}
	entrantes  map[net.Conn]struct{}

	intentosPorToken   map[uint32]*intento
	intentosPorUsuario map[string]*intento
	intentosActivos    int
	fallos             map[string]time.Time
	desconectados      map[string]bool // el último fallo de ese usuario fue por estar desconectado

	esperas map[uint32]*espera

	suscriptores map[int]*suscriptor
	siguienteSub int

	saludosTotales int
	saludosPorIP   map[string]int
	marcados       chan struct{}
	cupoConnect    chan struct{} // gorrutinas de ConnectToPeer vivas

	// rechazosP y ultimoAvisoP agrupan los avisos de P rechazadas por tope.
	rechazosP    int
	ultimoAvisoP time.Time

	// aceptadas cuenta las conexiones que ha aceptado la escucha desde que se
	// creó la red (ver Entrantes).
	aceptadas atomic.Uint64
}

// Nueva crea la red, rellenando los valores por defecto de las opciones. No
// abre nada hasta Arrancar.
func Nueva(o Opciones) *Red {
	if o.Puerto <= 0 {
		o.Puerto = puertoPorDefecto
	}
	if o.IntentosPuerto <= 0 {
		o.IntentosPuerto = intentosPuertoPorDefecto
	}
	if o.TiempoMarcado <= 0 {
		o.TiempoMarcado = tiempoMarcadoPorDefecto
	}
	if o.TiempoSaludo <= 0 {
		o.TiempoSaludo = tiempoSaludoPorDefecto
	}
	if o.EsperaIndirecta <= 0 {
		o.EsperaIndirecta = esperaIndirectaPorDefecto
	}
	if o.Presupuesto <= 0 {
		o.Presupuesto = presupuestoPorDefecto
	}
	if o.Inactividad <= 0 {
		o.Inactividad = inactividadPorDefecto
	}
	if o.Enfriamiento <= 0 {
		o.Enfriamiento = enfriamientoPorDefecto
	}
	if o.TiempoEscritura <= 0 {
		o.TiempoEscritura = tiempoEscrituraPorDefecto
	}
	if o.MaxMensajesSeg <= 0 {
		o.MaxMensajesSeg = maxMensajesSegPorDefecto
	}
	if o.MaxSaludos <= 0 {
		o.MaxSaludos = maxSaludosPorDefecto
	}
	if o.MaxSaludosPorIP <= 0 {
		o.MaxSaludosPorIP = maxSaludosPorIPPorDefecto
	}
	if o.MaxMarcados <= 0 {
		o.MaxMarcados = maxMarcadosPorDefecto
	}
	if o.MaxConnectToPeer <= 0 {
		o.MaxConnectToPeer = maxConnectToPeerPorDefecto
	}
	if o.MaxIlegibles <= 0 {
		o.MaxIlegibles = maxIlegiblesPorDefecto
	}
	if o.EsperaFichero <= 0 {
		o.EsperaFichero = esperaFicheroPorDefecto
	}
	if o.MaxConexionesP <= 0 {
		o.MaxConexionesP = maxConexionesPPorDefecto
	}
	if o.MaxConexionesPPorIP <= 0 {
		o.MaxConexionesPPorIP = maxConexionesPPorIPPorDefecto
	}
	return &Red{
		o:                  o,
		hecho:              make(chan struct{}),
		pConns:             make(map[string]*conexion),
		conexiones:         make(map[*conexion]struct{}),
		entrantes:          make(map[net.Conn]struct{}),
		intentosPorToken:   make(map[uint32]*intento),
		intentosPorUsuario: make(map[string]*intento),
		fallos:             make(map[string]time.Time),
		desconectados:      make(map[string]bool),
		esperas:            make(map[uint32]*espera),
		suscriptores:       make(map[int]*suscriptor),
		saludosPorIP:       make(map[string]int),
		marcados:           make(chan struct{}, o.MaxMarcados),
		cupoConnect:        make(chan struct{}, o.MaxConnectToPeer),
	}
}

// Arrancar abre la escucha (primer puerto libre de Puerto..Puerto+IntentosPuerto),
// se suscribe a los mensajes de servidor que necesita y lanza sus gorrutinas.
// Devuelve el puerto real.
func (r *Red) Arrancar(ctx context.Context) (int, error) {
	r.mu.Lock()
	if r.cerrada {
		r.mu.Unlock()
		return 0, ErrCerrada
	}
	if r.escucha != nil {
		p := r.puerto
		r.mu.Unlock()
		return p, nil
	}
	r.mu.Unlock()

	escuchar := r.o.Escuchar
	if escuchar == nil {
		escuchar = func(direccion string) (net.Listener, error) {
			return net.Listen("tcp", direccion)
		}
	}

	var ln net.Listener
	for p := r.o.Puerto; p <= r.o.Puerto+r.o.IntentosPuerto; p++ {
		l, err := escuchar(fmt.Sprintf(":%d", p))
		if err == nil {
			ln = l
			r.mu.Lock()
			r.puerto = p
			r.escucha = l
			r.mu.Unlock()
			break
		}
	}
	if ln == nil {
		return 0, fmt.Errorf(
			"Los puertos %d a %d están ocupados: cambia el puerto de Soulseek en Configuración › Módulos",
			r.o.Puerto, r.o.Puerto+r.o.IntentosPuerto)
	}

	r.mu.Lock()
	if r.cerrada {
		r.mu.Unlock()
		ln.Close()
		return 0, ErrCerrada
	}
	r.ctx, r.cancelar = context.WithCancel(ctx)
	r.canalServ, r.bajaServ = r.o.Servidor.Suscribir(
		protocolo.SrvGetPeerAddress, protocolo.SrvConnectToPeer, protocolo.SrvCantConnectToPeer)
	puerto := r.puerto
	r.wg.Add(4)
	r.mu.Unlock()

	go r.aceptar()
	go r.despachar()
	go r.vigilarInactividad()
	go r.vigilarDiagnostico()

	return puerto, nil
}

// Puerto devuelve el puerto real de escucha; 0 antes de Arrancar.
func (r *Red) Puerto() int {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.puerto
}

// Entrantes devuelve cuántas conexiones ha aceptado la escucha desde que se
// creó la red. Es un contador monótono de diagnóstico: sirve para saber si una
// prueba de puerto desde fuera llegó a este proceso.
func (r *Red) Entrantes() uint64 {
	return r.aceptadas.Load()
}

// ConexionesP devuelve cuántas conexiones P de pares hay ahora mismo. Es un
// dato de diagnóstico; las F en curso no cuentan.
func (r *Red) ConexionesP() int {
	r.mu.Lock()
	defer r.mu.Unlock()
	return len(r.conexiones)
}

// CerrarConexionesPares cierra todas las conexiones P de pares. Se usa al
// desconectar la sesión: sin servidor de Soulseek las P ya no sirven. No toca
// las F en curso, que son de las descargas.
func (r *Red) CerrarConexionesPares() {
	r.mu.Lock()
	conexiones := make([]*conexion, 0, len(r.conexiones))
	for c := range r.conexiones {
		conexiones = append(conexiones, c)
	}
	r.mu.Unlock()
	for _, c := range conexiones {
		c.cerrar()
	}
}

// Suscribir devuelve un canal con los mensajes de peer de esos códigos que red
// no atiende por su cuenta. Búfer de 256; lleno, se descarta y se registra. La
// función devuelta da de baja (idempotente, cierra el canal).
func (r *Red) Suscribir(codigos ...uint32) (<-chan MensajeDePeer, func()) {
	s := &suscriptor{codigos: make(map[uint32]struct{}, len(codigos)), ch: make(chan MensajeDePeer, buferSuscriptor)}
	for _, c := range codigos {
		s.codigos[c] = struct{}{}
	}

	r.mu.Lock()
	if r.cerrada {
		r.mu.Unlock()
		s.cerrar()
		return s.ch, func() {}
	}
	id := r.siguienteSub
	r.siguienteSub++
	r.suscriptores[id] = s
	r.mu.Unlock()

	var una sync.Once
	baja := func() {
		una.Do(func() {
			r.mu.Lock()
			delete(r.suscriptores, id)
			r.mu.Unlock()
			s.cerrar()
		})
	}
	return s.ch, baja
}

// Cerrar cierra la escucha y todas las conexiones y espera a sus gorrutinas.
// Es idempotente.
func (r *Red) Cerrar() {
	r.mu.Lock()
	if r.cerrada {
		r.mu.Unlock()
		return
	}
	r.cerrada = true
	close(r.hecho)
	cancelar := r.cancelar
	ln := r.escucha
	baja := r.bajaServ
	conexiones := make([]*conexion, 0, len(r.conexiones))
	for c := range r.conexiones {
		conexiones = append(conexiones, c)
	}
	entrantes := make([]net.Conn, 0, len(r.entrantes))
	for c := range r.entrantes {
		entrantes = append(entrantes, c)
	}
	esperas := make([]*espera, 0, len(r.esperas))
	for _, e := range r.esperas {
		esperas = append(esperas, e)
	}
	intentos := make([]*intento, 0, len(r.intentosPorToken))
	for _, it := range r.intentosPorToken {
		intentos = append(intentos, it)
	}
	suscriptores := make([]*suscriptor, 0, len(r.suscriptores))
	for _, s := range r.suscriptores {
		suscriptores = append(suscriptores, s)
	}
	r.mu.Unlock()

	if cancelar != nil {
		cancelar()
	}
	if ln != nil {
		ln.Close()
	}
	if baja != nil {
		baja()
	}
	for _, c := range conexiones {
		c.cerrar()
	}
	for _, c := range entrantes {
		c.Close()
	}
	for _, e := range esperas {
		r.cancelarEspera(e)
	}
	for _, it := range intentos {
		it.terminar(ErrCerrada)
		r.limpiarIntento(it)
	}
	for _, s := range suscriptores {
		s.cerrar()
	}
	r.wg.Wait()
}

// repartir entrega un mensaje de peer a los suscriptores de su código. El
// envío no bloquea: con el búfer lleno se descarta y se registra. Se hace con
// el mutex tomado para que una baja concurrente no cierre el canal a media
// entrega.
func (r *Red) repartir(m MensajeDePeer) {
	codigo := m.Mensaje.Codigo()
	r.mu.Lock()
	defer r.mu.Unlock()
	for _, s := range r.suscriptores {
		if _, ok := s.codigos[codigo]; !ok {
			continue
		}
		select {
		case s.ch <- m:
		default:
			log.Printf("[soulseek/red] suscriptor de %d lleno: se descarta el mensaje", codigo)
		}
	}
}

// olvidar quita una conexión de los registros de la red.
func (r *Red) olvidar(c *conexion) {
	r.mu.Lock()
	delete(r.conexiones, c)
	if r.pConns[c.usuario] == c {
		delete(r.pConns, c.usuario)
	}
	r.mu.Unlock()
}

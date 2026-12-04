package red

import (
	"context"
	"errors"
	"fmt"
	"log"
	"net"
	"net/netip"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
)

// eventoIntento es un suceso de la carrera de un intento saliente.
type eventoIntento struct {
	tipo   tipoEvento
	ip     netip.Addr
	puerto uint32
	conn   net.Conn
	err    error
}

type tipoEvento int

const (
	evDireccion   tipoEvento = iota // GetPeerAddressRecibido
	evMarcado                       // resultado del marcado directo
	evPierce                        // PierceFireWall entrante
	evCantConnect                   // CantConnectToPeerRecibido
)

// intento es un intento saliente de conexión P con un usuario: la carrera
// directa (marcamos) contra la indirecta (nos marcan).
type intento struct {
	red     *Red
	usuario string
	token   uint32
	inicio  time.Time

	eventos chan eventoIntento
	listo   chan struct{}

	mu             sync.Mutex
	terminado      bool
	resultado      error
	directoFallido bool
	desconectado   bool
	fase           atomic.Value // FaseConexion: la lee FaseConexion desde otras gorrutinas
	cantConnect    bool
	conns          map[net.Conn]struct{}
}

// nuevoIntento crea el intento con su token ya reservado.
func nuevoIntento(r *Red, usuario string) *intento {
	it := &intento{
		red:     r,
		usuario: usuario,
		token:   protocolo.NuevoToken(),
		inicio:  time.Now(),
		eventos: make(chan eventoIntento, canalEventosIntento),
		listo:   make(chan struct{}),
		conns:   make(map[net.Conn]struct{}),
	}
	it.fase.Store(FaseDirecta)
	return it
}

// FaseConexion dice en qué punto va el intento de conexión saliente con
// usuario, o FaseNinguna si no hay ninguno en curso. Lo consultan las
// descargas para explicar por qué tardan en arrancar.
func (r *Red) FaseConexion(usuario string) FaseConexion {
	r.mu.Lock()
	it := r.intentosPorUsuario[usuario]
	r.mu.Unlock()
	if it == nil {
		return FaseNinguna
	}
	return it.fase.Load().(FaseConexion)
}

// enviar entrega un evento al bucle del intento; false si ya terminó. Nunca
// bloquea para no atascar a la escucha o al marcado.
func (it *intento) enviar(ev eventoIntento) bool {
	select {
	case <-it.listo:
		return false
	default:
	}
	select {
	case it.eventos <- ev:
		return true
	case <-it.listo:
		return false
	case <-it.red.hecho:
		return false
	}
}

// anotarConn registra una conexión a medias de la carrera para cerrarla si el
// intento termina sin usarla.
func (it *intento) anotarConn(conn net.Conn) {
	it.mu.Lock()
	if it.terminado {
		it.mu.Unlock()
		conn.Close()
		return
	}
	it.conns[conn] = struct{}{}
	it.mu.Unlock()
}

// liberarConn saca del registro la conexión que gana la carrera.
func (it *intento) liberarConn(conn net.Conn) {
	it.mu.Lock()
	delete(it.conns, conn)
	it.mu.Unlock()
}

// buscarMarcadoValido vacía los eventos pendientes buscando la conexión
// directa ya lista; si aparece gana sobre la indirecta. Las conexiones
// sobrantes que descarta las cierra.
func (it *intento) buscarMarcadoValido() net.Conn {
	for {
		select {
		case ev := <-it.eventos:
			if ev.tipo == evMarcado && ev.err == nil && ev.conn != nil {
				return ev.conn
			}
			if ev.conn != nil {
				ev.conn.Close()
			}
		default:
			return nil
		}
	}
}

// terminar fija el resultado, cierra las conexiones sobrantes y despierta a
// todos los que esperaban. Idempotente.
func (it *intento) terminar(err error) {
	it.mu.Lock()
	if it.terminado {
		it.mu.Unlock()
		return
	}
	it.terminado = true
	it.resultado = err
	sobrantes := make([]net.Conn, 0, len(it.conns))
	for c := range it.conns {
		sobrantes = append(sobrantes, c)
	}
	it.conns = nil
	it.mu.Unlock()

	for _, c := range sobrantes {
		c.Close()
	}
	close(it.listo)
}

// esperar bloquea hasta el resultado del intento o hasta que venza ctx.
func (it *intento) esperar(ctx context.Context) error {
	select {
	case <-it.listo:
		return it.resultado
	case <-ctx.Done():
		return ctx.Err()
	}
}

// Enviar consigue una conexión P con usuario (reutiliza la que haya o corre la
// carrera) y escribe m. Si la escritura en una conexión reutilizada falla, la
// descarta y corre la carrera una vez más.
func (r *Red) Enviar(ctx context.Context, usuario string, m protocolo.Mensaje) error {
	con, err := r.conseguirP(ctx, usuario)
	if err != nil {
		return err
	}
	if err := con.enviar(m); err == nil {
		return nil
	}
	con.cerrar()

	con, err = r.conseguirP(ctx, usuario)
	if err != nil {
		return err
	}
	if err := con.enviar(m); err != nil {
		con.cerrar()
		return fmt.Errorf("No se pudo enviar a %s: %w", usuario, err)
	}
	return nil
}

// conseguirP devuelve la conexión P con usuario, reutilizando la viva o
// esperando a la carrera en curso, o corriendo una nueva.
func (r *Red) conseguirP(ctx context.Context, usuario string) (*conexion, error) {
	r.mu.Lock()
	if r.cerrada {
		r.mu.Unlock()
		return nil, ErrCerrada
	}
	if c := r.pConns[usuario]; c != nil {
		r.mu.Unlock()
		return c, nil
	}
	if t, ok := r.fallos[usuario]; ok && time.Since(t) < r.o.Enfriamiento {
		desconectado := r.desconectados[usuario]
		r.mu.Unlock()
		if desconectado {
			return nil, errDesconectado{falloInalcanzable(usuario, "está desconectado (falló hace un momento)")}
		}
		return nil, falloInalcanzable(usuario, "falló hace un momento")
	}
	if it := r.intentosPorUsuario[usuario]; it != nil {
		r.mu.Unlock()
		return r.esperarConexion(ctx, it, usuario)
	}
	if r.intentosActivos >= r.o.MaxMarcados {
		r.mu.Unlock()
		return nil, errors.New("Demasiados intentos de conexión pendientes")
	}

	it := nuevoIntento(r, usuario)
	r.intentosPorToken[it.token] = it
	r.intentosPorUsuario[usuario] = it
	r.intentosActivos++
	r.wg.Add(1)
	r.mu.Unlock()

	go r.correrIntento(it)

	return r.esperarConexion(ctx, it, usuario)
}

// esperarConexion espera al intento y, si gana, devuelve la P registrada.
func (r *Red) esperarConexion(ctx context.Context, it *intento, usuario string) (*conexion, error) {
	if err := it.esperar(ctx); err != nil {
		return nil, err
	}
	r.mu.Lock()
	c := r.pConns[usuario]
	r.mu.Unlock()
	if c == nil {
		return nil, falloInalcanzable(usuario, "no contesta (directa e indirecta)")
	}
	return c, nil
}

// correrIntento lanza las dos peticiones al servidor y resuelve la carrera.
func (r *Red) correrIntento(it *intento) {
	defer r.wg.Done()

	errPeticion := r.pedirAlServidor(it)
	if errPeticion != nil {
		it.terminar(falloInalcanzable(it.usuario, "sin conexión con el servidor de Soulseek"))
		r.limpiarIntento(it)
		return
	}

	temporizador := time.NewTimer(r.o.Presupuesto)
	defer temporizador.Stop()

	for {
		select {
		case ev := <-it.eventos:
			if r.procesarEvento(it, ev, temporizador) {
				return
			}
		case <-temporizador.C:
			r.fallarIntento(it)
			return
		case <-it.listo:
			return
		case <-r.hecho:
			it.terminar(ErrCerrada)
			r.limpiarIntento(it)
			return
		}
	}
}

// pedirAlServidor envía a la vez ConnectToPeer y GetPeerAddress.
func (r *Red) pedirAlServidor(it *intento) error {
	errCon := make(chan error, 1)
	errDir := make(chan error, 1)
	go func() {
		errCon <- r.o.Servidor.Enviar(protocolo.ConnectToPeer{
			Token: it.token, Usuario: it.usuario, Tipo: protocolo.TipoPeer,
		})
	}()
	go func() {
		errDir <- r.o.Servidor.Enviar(protocolo.GetPeerAddress{Usuario: it.usuario})
	}()

	var err error
	if e := <-errCon; e != nil {
		err = e
	}
	if e := <-errDir; e != nil && err == nil {
		err = e
	}
	return err
}

// procesarEvento aplica un suceso de la carrera; devuelve true cuando el bucle
// debe terminar (ganador o fallo).
func (r *Red) procesarEvento(it *intento, ev eventoIntento, temporizador *time.Timer) bool {
	switch ev.tipo {
	case evDireccion:
		if it.directoFallido {
			return false
		}
		if !ev.ip.IsValid() || ev.ip.IsUnspecified() || ev.puerto == 0 {
			it.directoFallido = true
			it.desconectado = true
			it.fase.Store(FaseDesconectado)
			r.acortarALaIndirecta(it, temporizador)
			return false
		}
		r.lanzarMarcado(it, ev.ip, ev.puerto)
		return false
	case evMarcado:
		if it.directoFallido {
			return false
		}
		if ev.err != nil {
			it.directoFallido = true
			it.fase.CompareAndSwap(FaseDirecta, FaseIndirecta)
			r.acortarALaIndirecta(it, temporizador)
			if it.cantConnect {
				r.fallarIntento(it)
				return true
			}
			return false
		}
		r.ganar(it, ev.conn)
		return true
	case evPierce:
		// Si la directa ya está lista en el canal, gana ella; la indirecta se
		// queda como conexión sobrante y terminar la cierra.
		if conn := it.buscarMarcadoValido(); conn != nil {
			r.ganar(it, conn)
			return true
		}
		r.ganar(it, ev.conn)
		return true
	case evCantConnect:
		it.cantConnect = true
		if it.directoFallido {
			r.fallarIntento(it)
			return true
		}
		return false
	}
	return false
}

// acortarALaIndirecta, con la directa fallida, adelanta el plazo a EsperaIndirecta.
func (r *Red) acortarALaIndirecta(it *intento, temporizador *time.Timer) {
	limite := it.inicio.Add(r.o.Presupuesto)
	if alt := it.inicio.Add(r.o.EsperaIndirecta); alt.Before(limite) {
		limite = alt
	}
	restante := time.Until(limite)
	if restante < 0 {
		restante = 0
	}
	temporizador.Reset(restante)
}

// lanzarMarcado arranca el marcado directo bajo el WaitGroup y con el contexto
// de la red leídos con el cerrojo; no lanza nada si ya está cerrada.
func (r *Red) lanzarMarcado(it *intento, ip netip.Addr, puerto uint32) {
	r.mu.Lock()
	if r.cerrada {
		r.mu.Unlock()
		return
	}
	ctx := r.ctx
	r.wg.Add(1)
	r.mu.Unlock()

	go func() {
		defer r.wg.Done()
		r.marcarDirecto(ctx, it, ip, puerto)
	}()
}

// marcarDirecto marca al peer y escribe el PeerInit; luego reporta el resultado.
func (r *Red) marcarDirecto(ctx context.Context, it *intento, ip netip.Addr, puerto uint32) {
	direccion := net.JoinHostPort(ip.String(), strconv.Itoa(int(puerto)))
	conn, err := r.marcar(ctx, direccion)
	if err == nil {
		it.anotarConn(conn)
		conn.SetWriteDeadline(time.Now().Add(r.o.TiempoEscritura))
		init := protocolo.PeerInit{Usuario: r.o.Servidor.Usuario(), Tipo: protocolo.TipoPeer}
		if _, err = conn.Write(init.Trama()); err != nil {
			conn.Close()
			err = fmt.Errorf("no se pudo saludar al peer: %w", err)
		}
	}
	if !it.enviar(eventoIntento{tipo: evMarcado, conn: conn, err: err}) {
		if conn != nil {
			conn.Close()
		}
	}
}

// marcar abre una conexión saliente con el cupo de marcados y un plazo
// TiempoMarcado. Sin Opciones.Marcar usa un net.Dialer.
func (r *Red) marcar(ctx context.Context, direccion string) (net.Conn, error) {
	select {
	case r.marcados <- struct{}{}:
		defer func() { <-r.marcados }()
	case <-r.hecho:
		return nil, ErrCerrada
	case <-ctx.Done():
		return nil, ctx.Err()
	}
	ctx, cancelar := context.WithTimeout(ctx, r.o.TiempoMarcado)
	defer cancelar()
	if r.o.Marcar != nil {
		return r.o.Marcar(ctx, direccion)
	}
	d := net.Dialer{Timeout: r.o.TiempoMarcado}
	return d.DialContext(ctx, "tcp", direccion)
}

// ganar registra la conexión vencedora como P del usuario y cierra la carrera.
func (r *Red) ganar(it *intento, conn net.Conn) {
	if _, err := r.registrarP(it.usuario, conn); err != nil {
		it.terminar(err)
		r.limpiarIntento(it)
		return
	}
	it.liberarConn(conn)
	it.terminar(nil)
	r.limpiarIntento(it)
}

// fallarIntento apunta el fallo para el enfriamiento y falla a los que esperan.
func (r *Red) fallarIntento(it *intento) {
	err := falloInalcanzable(it.usuario, "no contesta (directa e indirecta)")
	if it.desconectado {
		err = errDesconectado{falloInalcanzable(it.usuario, "está desconectado")}
	}
	r.mu.Lock()
	r.fallos[it.usuario] = time.Now()
	r.desconectados[it.usuario] = it.desconectado
	r.mu.Unlock()
	it.terminar(err)
	r.limpiarIntento(it)
}

// purgarFallos olvida los fallos ya enfriados para que el mapa no crezca sin
// fin.
func (r *Red) purgarFallos() {
	limite := time.Now().Add(-r.o.Enfriamiento)
	r.mu.Lock()
	for usuario, cuando := range r.fallos {
		if cuando.Before(limite) {
			delete(r.fallos, usuario)
			delete(r.desconectados, usuario)
		}
	}
	r.mu.Unlock()
}

// limpiarIntento saca el intento de los registros y libera su cupo.
func (r *Red) limpiarIntento(it *intento) {
	r.mu.Lock()
	if r.intentosPorToken[it.token] == it {
		delete(r.intentosPorToken, it.token)
		r.intentosActivos--
	}
	if r.intentosPorUsuario[it.usuario] == it {
		delete(r.intentosPorUsuario, it.usuario)
	}
	r.mu.Unlock()
}

// errDesconectado es un ErrInalcanzable que, además, cumple
// errors.Is(err, ErrDesconectado): el servidor no da dirección para el usuario.
type errDesconectado struct{ error }

func (e errDesconectado) Is(destino error) bool { return destino == ErrDesconectado }
func (e errDesconectado) Unwrap() error         { return e.error }

// falloInalcanzable arma el error de la carrera con el texto del contrato.
func falloInalcanzable(usuario, motivo string) error {
	return fmt.Errorf("%w: No se pudo conectar con %s: %s", ErrInalcanzable, usuario, motivo)
}

// despachar atiende los mensajes del servidor a los que red está suscrita.
func (r *Red) despachar() {
	defer r.wg.Done()
	for {
		select {
		case m, ok := <-r.canalServ:
			if !ok {
				return
			}
			r.atenderServidor(m)
		case <-r.hecho:
			return
		}
	}
}

// atenderServidor enruta un mensaje del servidor a su intento o a la escucha.
func (r *Red) atenderServidor(m protocolo.Mensaje) {
	switch v := m.(type) {
	case protocolo.GetPeerAddressRecibido:
		r.mu.Lock()
		it := r.intentosPorUsuario[v.Usuario]
		r.mu.Unlock()
		if it != nil {
			it.enviar(eventoIntento{tipo: evDireccion, ip: v.IP, puerto: v.Puerto})
		}
	case protocolo.CantConnectToPeerRecibido:
		r.mu.Lock()
		it := r.intentosPorToken[v.Token]
		r.mu.Unlock()
		if it != nil {
			it.enviar(eventoIntento{tipo: evCantConnect})
		}
	case protocolo.ConnectToPeerRecibido:
		r.lanzarConnectToPeer(v)
	}
}

// lanzarConnectToPeer arranca la respuesta bajo el WaitGroup y con la red
// comprobada; no lanza nada si ya está cerrada. Sin cupo no espera: contesta
// CantConnectToPeer, porque el servidor manda estas peticiones sin freno.
func (r *Red) lanzarConnectToPeer(v protocolo.ConnectToPeerRecibido) {
	switch v.Tipo {
	case protocolo.TipoPeer, protocolo.TipoFichero:
	default:
		return // tipo D: joseante no está en la red distribuida
	}

	r.mu.Lock()
	if r.cerrada {
		r.mu.Unlock()
		return
	}
	select {
	case r.cupoConnect <- struct{}{}:
	default:
		r.mu.Unlock()
		r.avisarCantConnect(v)
		return
	}
	r.wg.Add(1)
	r.mu.Unlock()

	go func() {
		defer r.wg.Done()
		defer func() { <-r.cupoConnect }()
		r.atenderConnectToPeer(v)
	}()
}

// atenderConnectToPeer responde a la petición del servidor de que marquemos
// nosotros a un peer que no nos alcanza.
func (r *Red) atenderConnectToPeer(v protocolo.ConnectToPeerRecibido) {
	r.mu.Lock()
	if r.cerrada {
		r.mu.Unlock()
		return
	}
	ctx := r.ctx
	r.mu.Unlock()

	direccion := net.JoinHostPort(v.IP.String(), strconv.Itoa(int(v.Puerto)))
	conn, err := r.marcar(ctx, direccion)
	if err != nil {
		r.avisarCantConnect(v)
		return
	}
	if err := escribirPierce(conn, v.Token, r.o.TiempoEscritura); err != nil {
		conn.Close()
		r.avisarCantConnect(v)
		return
	}

	if v.Tipo == protocolo.TipoFichero {
		if !r.anotarEntrante(conn) {
			conn.Close()
			return
		}
		defer r.soltarEntrante(conn)
		conn.SetReadDeadline(time.Now().Add(r.o.TiempoSaludo))
		token, err := protocolo.LeerInicioFichero(conn)
		if err != nil {
			conn.Close()
			r.avisarCantConnect(v)
			return
		}
		conn.SetReadDeadline(time.Time{})
		r.entregarFichero(v.Usuario, token, conn)
		return
	}

	if _, err := r.registrarP(v.Usuario, conn); err != nil && !errors.Is(err, ErrCerrada) {
		r.avisarRechazoP(err)
	}
}

// escribirPierce manda el PierceFireWall con plazo de escritura.
func escribirPierce(conn net.Conn, token uint32, plazo time.Duration) error {
	conn.SetWriteDeadline(time.Now().Add(plazo))
	_, err := conn.Write(protocolo.PierceFireWall{Token: token}.Trama())
	return err
}

// avisarCantConnect notifica al servidor que no pudimos conectar.
func (r *Red) avisarCantConnect(v protocolo.ConnectToPeerRecibido) {
	if err := r.o.Servidor.Enviar(protocolo.CantConnectToPeer{Token: v.Token, Usuario: v.Usuario}); err != nil {
		log.Printf("[soulseek/red] no se pudo avisar CantConnectToPeer: %v", err)
	}
}

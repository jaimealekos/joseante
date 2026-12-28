package red_test

import (
	"context"
	"errors"
	"fmt"
	"math/rand"
	"net"
	"net/netip"
	"strings"
	"sync"
	"testing"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
	"joseante/slskpuente/soulseek/red"
)

// servidorFalso cumple red.Servidor: guarda lo enviado y deja inyectar
// mensajes por el canal de Suscribir.
type servidorFalso struct {
	usuario string

	mu       sync.Mutex
	enviados []protocolo.Mensaje
	canal    chan protocolo.Mensaje
}

func nuevoServidor(usuario string) *servidorFalso {
	return &servidorFalso{usuario: usuario}
}

func (s *servidorFalso) Usuario() string { return s.usuario }

func (s *servidorFalso) Enviar(m protocolo.Mensaje) error {
	s.mu.Lock()
	s.enviados = append(s.enviados, m)
	s.mu.Unlock()
	return nil
}

func (s *servidorFalso) Suscribir(codigos ...uint32) (<-chan protocolo.Mensaje, func()) {
	s.mu.Lock()
	s.canal = make(chan protocolo.Mensaje, 256)
	c := s.canal
	s.mu.Unlock()
	return c, func() {}
}

// inyectar hace llegar al usuario un mensaje como si lo hubiera mandado el
// servidor de Soulseek.
func (s *servidorFalso) inyectar(m protocolo.Mensaje) {
	s.mu.Lock()
	c := s.canal
	s.mu.Unlock()
	c <- m
}

// vistos devuelve una copia de los mensajes enviados.
func (s *servidorFalso) vistos() []protocolo.Mensaje {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]protocolo.Mensaje(nil), s.enviados...)
}

// contar cuenta los mensajes enviados que cumplen el predicado.
func (s *servidorFalso) contar(pred func(protocolo.Mensaje) bool) int {
	n := 0
	for _, m := range s.vistos() {
		if pred(m) {
			n++
		}
	}
	return n
}

// servidorEnvioPrueba comprueba si un mensaje del servidor es de un tipo.
func esDe[T protocolo.Mensaje](m protocolo.Mensaje) (T, bool) {
	v, ok := m.(T)
	return v, ok
}

// peerFalso es un socket de escucha local que representa a otro usuario.
type peerFalso struct {
	ln         net.Listener
	conexiones chan net.Conn
}

func nuevoPeerFalso(t *testing.T) *peerFalso {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("escucha del peer: %v", err)
	}
	p := &peerFalso{ln: ln, conexiones: make(chan net.Conn, 8)}
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			p.conexiones <- c
		}
	}()
	t.Cleanup(func() { ln.Close() })
	return p
}

func (p *peerFalso) puerto() uint32 {
	return uint32(p.ln.Addr().(*net.TCPAddr).Port)
}

// aceptar devuelve la siguiente conexión que recibe el peer.
func (p *peerFalso) aceptar(t *testing.T) net.Conn {
	t.Helper()
	select {
	case c := <-p.conexiones:
		return c
	case <-time.After(2 * time.Second):
		t.Fatal("el peer no recibió ninguna conexión")
		return nil
	}
}

// esperarConexion dice si el peer recibe una conexión en el plazo dado.
func (p *peerFalso) esperarConexion(d time.Duration) bool {
	select {
	case c := <-p.conexiones:
		c.Close()
		return true
	case <-time.After(d):
		return false
	}
}

// escucharLocal es el Escuchar de las pruebas: liga solo a la interfaz local.
func escucharLocal(direccion string) (net.Listener, error) {
	return net.Listen("tcp", "127.0.0.1"+direccion)
}

// Rango de bases para los bloques de puertos de prueba, fuera del efímero del
// sistema, y número de intentos para encontrar uno libre.
const (
	basePuertoMin  = 20000
	basePuertoMax  = 30000
	intentosBloque = 50
)

// bloqueLibre busca n puertos consecutivos libres fuera del rango efímero, para
// que otras pruebas en paralelo no se los lleven. Comprueba que se pueden abrir
// y cerrar en 127.0.0.1.
func bloqueLibre(t *testing.T, n int) int {
	t.Helper()
	for intento := 0; intento < intentosBloque; intento++ {
		base := basePuertoMin + rand.Intn(basePuertoMax-basePuertoMin-n)
		listeners := make([]net.Listener, 0, n)
		libre := true
		for i := 0; i < n; i++ {
			ln, err := net.Listen("tcp", fmt.Sprintf("127.0.0.1:%d", base+i))
			if err != nil {
				libre = false
				break
			}
			listeners = append(listeners, ln)
		}
		for _, ln := range listeners {
			ln.Close()
		}
		if libre {
			return base
		}
	}
	t.Fatalf("no se encontró un bloque de %d puertos libres en [%d, %d) tras %d intentos", n, basePuertoMin, basePuertoMax, intentosBloque)
	return 0
}

// puertoLibre reserva y libera un puerto local.
func puertoLibre(t *testing.T) int {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("puerto libre: %v", err)
	}
	p := ln.Addr().(*net.TCPAddr).Port
	ln.Close()
	return p
}

// opcionesPrueba son las opciones base, con tiempos de milisegundos.
func opcionesPrueba(t *testing.T, s red.Servidor) red.Opciones {
	t.Helper()
	return red.Opciones{
		Servidor:        s,
		Puerto:          puertoLibre(t),
		Escuchar:        escucharLocal,
		IntentosPuerto:  5,
		TiempoMarcado:   300 * time.Millisecond,
		TiempoSaludo:    250 * time.Millisecond,
		EsperaIndirecta: 300 * time.Millisecond,
		Presupuesto:     600 * time.Millisecond,
		Inactividad:     2 * time.Second,
		Enfriamiento:    200 * time.Millisecond,
		TiempoEscritura: 300 * time.Millisecond,
		MaxMensajesSeg:  32,
		MaxSaludos:      256,
		MaxSaludosPorIP: 8,
		MaxMarcados:     64,
		EsperaFichero:   500 * time.Millisecond,
	}
}

// ip4 arma un netip.Addr IPv4.
func ip4(a, b, c, d byte) netip.Addr {
	return netip.AddrFrom4([4]byte{a, b, c, d})
}

// dialEscucha conecta con la escucha de la red.
func dialEscucha(t *testing.T, r *red.Red) net.Conn {
	t.Helper()
	c, err := net.Dial("tcp", fmt.Sprintf("127.0.0.1:%d", r.Puerto()))
	if err != nil {
		t.Fatalf("dial a la escucha: %v", err)
	}
	return c
}

// leerInit lee un mensaje de init.
func leerInit(t *testing.T, c net.Conn) protocolo.Mensaje {
	t.Helper()
	c.SetReadDeadline(time.Now().Add(2 * time.Second))
	codigo, carga, err := protocolo.LeerTrama(c, protocolo.DialectoInit)
	if err != nil {
		t.Fatalf("leer init: %v", err)
	}
	m, err := protocolo.DecodificarInit(codigo, carga)
	if err != nil {
		t.Fatalf("decodificar init: %v", err)
	}
	return m
}

// leerPeer lee un mensaje de peer.
func leerPeer(t *testing.T, c net.Conn) protocolo.Mensaje {
	t.Helper()
	c.SetReadDeadline(time.Now().Add(2 * time.Second))
	codigo, carga, err := protocolo.LeerTrama(c, protocolo.DialectoPeer)
	if err != nil {
		t.Fatalf("leer peer: %v", err)
	}
	m, err := protocolo.DecodificarPeer(codigo, carga)
	if err != nil {
		t.Fatalf("decodificar peer: %v", err)
	}
	return m
}

// escribir manda un mensaje tal cual por la conexión.
func escribir(t *testing.T, c net.Conn, m protocolo.Mensaje) {
	t.Helper()
	c.SetWriteDeadline(time.Now().Add(2 * time.Second))
	if _, err := c.Write(m.Trama()); err != nil {
		t.Fatalf("escribir: %v", err)
	}
}

// esperarEnviado espera a que el servidor falso reciba algo que cumpla el
// predicado.
func esperarEnviado(t *testing.T, s *servidorFalso, desc string, pred func(protocolo.Mensaje) bool) protocolo.Mensaje {
	t.Helper()
	limite := time.Now().Add(2 * time.Second)
	for time.Now().Before(limite) {
		for _, m := range s.vistos() {
			if pred(m) {
				return m
			}
		}
		time.Sleep(5 * time.Millisecond)
	}
	t.Fatalf("no llegó %s al servidor falso", desc)
	return nil
}

// tokenDeConnect extrae el token del primer ConnectToPeer del usuario dado.
func tokenDeConnect(t *testing.T, s *servidorFalso, usuario string) uint32 {
	t.Helper()
	m := esperarEnviado(t, s, "ConnectToPeer", func(m protocolo.Mensaje) bool {
		v, ok := esDe[protocolo.ConnectToPeer](m)
		return ok && v.Usuario == usuario
	})
	return m.(protocolo.ConnectToPeer).Token
}

// TestArrancarPuertos cubre el criterio 1: primer puerto libre y todos
// ocupados.
func TestArrancarPuertos(t *testing.T) {
	srv := nuevoServidor("yo")
	p := bloqueLibre(t, 3)
	l1, err := escucharLocal(fmt.Sprintf(":%d", p))
	if err != nil {
		t.Fatalf("ocupar p: %v", err)
	}
	defer l1.Close()
	l2, err := escucharLocal(fmt.Sprintf(":%d", p+1))
	if err != nil {
		t.Fatalf("ocupar p+1: %v", err)
	}
	defer l2.Close()

	o := opcionesPrueba(t, srv)
	o.Puerto = p
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	puerto, err := rd.Arrancar(ctx)
	if err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	if puerto != p+2 || rd.Puerto() != p+2 {
		t.Fatalf("puerto = %d, Puerto() = %d; se esperaba %d", puerto, rd.Puerto(), p+2)
	}
	rd.Cerrar()

	// Los seis puertos ocupados.
	p2 := bloqueLibre(t, 6)
	var ocupados []net.Listener
	for i := 0; i <= 5; i++ {
		l, err := escucharLocal(fmt.Sprintf(":%d", p2+i))
		if err != nil {
			t.Fatalf("ocupar %d: %v", p2+i, err)
		}
		ocupados = append(ocupados, l)
	}
	defer func() {
		for _, l := range ocupados {
			l.Close()
		}
	}()
	o2 := opcionesPrueba(t, srv)
	o2.Puerto = p2
	rd2 := red.Nueva(o2)
	_, err = rd2.Arrancar(ctx)
	if err == nil {
		t.Fatal("se esperaba error con todos los puertos ocupados")
	}
	texto := fmt.Sprintf("Los puertos %d a %d están ocupados", p2, p2+5)
	if !strings.Contains(err.Error(), texto) {
		t.Fatalf("error = %q, se esperaba que contuviera %q", err.Error(), texto)
	}
}

// TestCerrar cubre el criterio 18 en lo esencial: tras Cerrar, Enviar falla.
func TestCerrar(t *testing.T) {
	srv := nuevoServidor("yo")
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	rd.Cerrar()
	rd.Cerrar() // idempotente

	err := rd.Enviar(ctx, "bob", protocolo.UserInfoRequest{})
	if !errors.Is(err, red.ErrCerrada) {
		t.Fatalf("Enviar tras Cerrar = %v, se esperaba ErrCerrada", err)
	}
}

// TestEntrantesCuentaLasConexionesAceptadas cubre la comprobación de puerto:
// el contador sube con cada conexión que acepta la escucha.
func TestEntrantesCuentaLasConexionesAceptadas(t *testing.T) {
	srv := nuevoServidor("yo")
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	const n = 3
	for i := 0; i < n; i++ {
		c := dialEscucha(t, rd)
		c.Close()
	}
	limite := time.Now().Add(2 * time.Second)
	for rd.Entrantes() < n && time.Now().Before(limite) {
		time.Sleep(5 * time.Millisecond)
	}
	if got := rd.Entrantes(); got != n {
		t.Fatalf("Entrantes() = %d, se esperaba %d", got, n)
	}
}

// TestSuscripcionReparto cubre el criterio 8: los mensajes de peer llegan al
// suscriptor de su código y solo a ese.
func TestSuscripcionReparto(t *testing.T) {
	srv := nuevoServidor("yo")
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	chBuscadas, bajaBuscadas := rd.Suscribir(protocolo.PeerFileSearchResponse)
	defer bajaBuscadas()
	chOtro, _ := rd.Suscribir(protocolo.PeerUserInfoResponse)

	conn := dialEscucha(t, rd)
	defer conn.Close()
	escribir(t, conn, protocolo.PeerInit{Usuario: "bob", Tipo: protocolo.TipoPeer})
	escribir(t, conn, protocolo.FileSearchResponse{
		Usuario: "bob", Token: 1,
		Ficheros: []protocolo.Fichero{{Ruta: "@@x\\a.flac", Tamano: 10}},
	})

	select {
	case got := <-chBuscadas:
		if got.Usuario != "bob" {
			t.Fatalf("Usuario = %q, se esperaba bob", got.Usuario)
		}
		resp, ok := got.Mensaje.(protocolo.FileSearchResponse)
		if !ok || len(resp.Ficheros) != 1 {
			t.Fatalf("mensaje = %#v, se esperaba FileSearchResponse con 1 fichero", got.Mensaje)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("el suscriptor no recibió la respuesta de búsqueda")
	}

	select {
	case got := <-chOtro:
		t.Fatalf("un suscriptor de otro código recibió %#v", got)
	case <-time.After(100 * time.Millisecond):
	}
}

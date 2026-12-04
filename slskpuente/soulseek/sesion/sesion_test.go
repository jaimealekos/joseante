package sesion

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
)

// opcionesPrueba devuelve unas opciones con tiempos de milisegundos.
func opcionesPrueba() Opciones {
	return Opciones{
		Usuario:         "alice",
		Contrasena:      "secreta",
		Direccion:       "falso",
		PuertoEscucha:   func() uint32 { return 2234 },
		TiempoLogin:     300 * time.Millisecond,
		EsperaBase:      10 * time.Millisecond,
		FactorEspera:    1.8,
		EsperaTope:      200 * time.Millisecond,
		EsperaTopeLleno: 400 * time.Millisecond,
		Variacion:       0.25,
		Estable:         200 * time.Millisecond,
		IntentosCaido:   3,
		EsperaCaido:     10 * time.Millisecond,
		SilencioPing:    200 * time.Millisecond,
		SilencioMuerte:  200 * time.Millisecond,
		TiempoEscritura: 300 * time.Millisecond,
		Azar:            func() float64 { return 0.5 },
	}
}

// secuenciaEsperada es la secuencia mínima que envía el bucle tras el login.
func secuenciaEsperada(usuario string, puerto uint32) []protocolo.Mensaje {
	return []protocolo.Mensaje{
		protocolo.SetWaitPort{Puerto: puerto},
		protocolo.SetStatus{Estado: 2},
		protocolo.SharedFoldersFiles{},
		protocolo.HaveNoParent{SinPadre: true},
		protocolo.BranchLevel{},
		protocolo.BranchRoot{Raiz: usuario},
		protocolo.AcceptChildren{Acepta: false},
	}
}

// fallo registra un error solo mientras el test sigue vivo: las gorrutinas
// del servidor falso pueden sobrevivir al final del test.
func fallo(t *testing.T, formato string, args ...any) {
	t.Helper()
	select {
	case <-t.Context().Done():
	default:
		t.Errorf(formato, args...)
	}
}

// esperarMensaje lee una trama y la compara con la esperada.
func esperarMensaje(t *testing.T, conn net.Conn, esperado protocolo.Mensaje) bool {
	t.Helper()
	conn.SetReadDeadline(time.Now().Add(3 * time.Second))
	codigo, carga, err := protocolo.LeerTrama(conn, protocolo.DialectoServidor)
	if err != nil {
		fallo(t, "leyendo trama: %v", err)
		return false
	}
	if codigo != esperado.Codigo() {
		fallo(t, "código = %d, se esperaba %d", codigo, esperado.Codigo())
		return false
	}
	tram := esperado.Trama()
	if !bytes.Equal(carga, tram[8:]) {
		fallo(t, "carga = %x, se esperaba %x", carga, tram[8:])
		return false
	}
	return true
}

// responder manda un mensaje del servidor falso.
func responder(t *testing.T, conn net.Conn, m protocolo.Mensaje) bool {
	t.Helper()
	conn.SetWriteDeadline(time.Now().Add(3 * time.Second))
	if _, err := conn.Write(m.Trama()); err != nil {
		fallo(t, "escribiendo trama: %v", err)
		return false
	}
	return true
}

// servirLogin atiende un login completo: lee Login, acepta y lee la secuencia.
func servirLogin(t *testing.T, conn net.Conn, usuario, contrasena string, puerto uint32) {
	if !esperarMensaje(t, conn, protocolo.Login{Usuario: usuario, Contrasena: contrasena}) {
		return
	}
	if !responder(t, conn, protocolo.LoginRecibido{Ok: true, Saludo: "hi"}) {
		return
	}
	for _, m := range secuenciaEsperada(usuario, puerto) {
		if !esperarMensaje(t, conn, m) {
			return
		}
	}
}

// fallosActuales devuelve el contador de fallos seguidos de la sesión.
func (s *Sesion) fallosActuales() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.fallos
}

// esperarEstado bloquea hasta que la sesión alcance el estado pedido.
func esperarEstado(t *testing.T, s *Sesion, quiero Conexion) {
	t.Helper()
	fin := time.Now().Add(3 * time.Second)
	for time.Now().Before(fin) {
		if c, _ := s.Estado(); c == quiero {
			return
		}
		time.Sleep(time.Millisecond)
	}
	c, e := s.Estado()
	t.Fatalf("estado = %q (%s), se esperaba %q", c, e, quiero)
}

// conectarFalso monta una sesión con una conexión falsa ya conectada y deja
// el extremo servidor en manos de la prueba.
func conectarFalso(t *testing.T, o Opciones) (*Sesion, net.Conn, context.CancelFunc) {
	t.Helper()
	cliente, servidor := net.Pipe()
	o.Marcar = func(ctx context.Context, _ string) (net.Conn, error) { return cliente, nil }
	puerto := o.PuertoEscucha()
	listo := make(chan net.Conn, 1)
	go func() {
		servirLogin(t, servidor, o.Usuario, o.Contrasena, puerto)
		listo <- servidor
	}()
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	s.Arrancar(ctx)
	esperarEstado(t, s, Conectado)
	return s, <-listo, cancelar
}

// --- criterio 1 y 2 ---

func TestLoginSecuenciaYEstados(t *testing.T) {
	o := opcionesPrueba()
	cliente, servidor := net.Pipe()
	o.Marcar = func(context.Context, string) (net.Conn, error) { return cliente, nil }
	var mu sync.Mutex
	var vistos []Conexion
	o.AlCambiar = func(c Conexion, _ string) {
		mu.Lock()
		vistos = append(vistos, c)
		mu.Unlock()
	}
	s := Nueva(o)
	hecho := make(chan struct{})
	go func() {
		defer close(hecho)
		if !esperarMensaje(t, servidor, protocolo.Login{Usuario: "alice", Contrasena: "secreta"}) {
			return
		}
		if !responder(t, servidor, protocolo.LoginRecibido{Ok: true, Saludo: "hi"}) {
			return
		}
		for _, m := range secuenciaEsperada("alice", 2234) {
			if !esperarMensaje(t, servidor, m) {
				return
			}
		}
	}()
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	<-hecho
	esperarEstado(t, s, Conectado)
	s.Parar()

	mu.Lock()
	defer mu.Unlock()
	huboConectando := false
	for _, c := range vistos {
		if c == Conectando {
			huboConectando = true
		}
	}
	if !huboConectando {
		t.Fatalf("AlCambiar no vio Conectando: %v", vistos)
	}
	if len(vistos) == 0 || vistos[len(vistos)-1] != Apagado {
		t.Fatalf("AlCambiar no terminó en Apagado: %v", vistos)
	}
}

func TestPuertoEscuchaUsadoEnSetWaitPort(t *testing.T) {
	o := opcionesPrueba()
	o.PuertoEscucha = func() uint32 { return 2236 }
	cliente, servidor := net.Pipe()
	o.Marcar = func(context.Context, string) (net.Conn, error) { return cliente, nil }
	s := Nueva(o)
	hecho := make(chan struct{})
	go func() {
		defer close(hecho)
		if !esperarMensaje(t, servidor, protocolo.Login{Usuario: "alice", Contrasena: "secreta"}) {
			return
		}
		if !responder(t, servidor, protocolo.LoginRecibido{Ok: true}) {
			return
		}
		for _, m := range secuenciaEsperada("alice", 2236) {
			if !esperarMensaje(t, servidor, m) {
				return
			}
		}
	}()
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	<-hecho
	s.Parar()
}

// --- criterio 3 ---

func TestCredencialesNoReintenta(t *testing.T) {
	o := opcionesPrueba()
	o.EsperaBase = 15 * time.Millisecond
	var llamadas atomic.Int32
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		llamadas.Add(1)
		cliente, servidor := net.Pipe()
		go func() {
			if !esperarMensaje(t, servidor, protocolo.Login{Usuario: "alice", Contrasena: "secreta"}) {
				return
			}
			responder(t, servidor, protocolo.LoginRecibido{Ok: false, Motivo: "INVALIDPASS"})
		}()
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Credenciales)
	if _, err := s.Estado(); !strings.Contains(err, "Contraseña incorrecta") {
		t.Fatalf("error = %q", err)
	}
	time.Sleep(10 * o.EsperaBase)
	if n := llamadas.Load(); n != 1 {
		t.Fatalf("Marcar llamado %d veces tras Credenciales", n)
	}
	s.Reconectar()
	fin := time.Now().Add(2 * time.Second)
	for llamadas.Load() < 2 && time.Now().Before(fin) {
		time.Sleep(time.Millisecond)
	}
	if llamadas.Load() < 2 {
		t.Fatalf("Reconectar no volvió a marcar")
	}
	s.Parar()
}

// --- criterio 4 ---

func TestServidorLleno(t *testing.T) {
	o := opcionesPrueba()
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		go func() {
			if !esperarMensaje(t, servidor, protocolo.Login{Usuario: "alice", Contrasena: "secreta"}) {
				return
			}
			responder(t, servidor, protocolo.LoginRecibido{Ok: false, Motivo: "SVRFULL"})
		}()
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Reintentando)
	if _, err := s.Estado(); !strings.Contains(err, "lleno") {
		t.Fatalf("error = %q", err)
	}
	s.Parar()
}

// --- criterio 5 ---

func TestCaidoTrasIntentos(t *testing.T) {
	o := opcionesPrueba()
	o.EsperaBase = 5 * time.Millisecond
	o.IntentosCaido = 3
	o.EsperaCaido = 10 * time.Millisecond
	var exito atomic.Bool
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		if exito.Load() {
			cliente, servidor := net.Pipe()
			go servirLogin(t, servidor, "alice", "secreta", 2234)
			return cliente, nil
		}
		return nil, errors.New("sin ruta")
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Caido)
	exito.Store(true)
	esperarEstado(t, s, Conectado)
	s.Parar()
}

// --- criterio 6 ---

func TestCalcularEspera(t *testing.T) {
	o := opcionesPrueba()
	o.EsperaBase = 10 * time.Millisecond
	o.FactorEspera = 1.8
	o.EsperaTope = 10 * time.Second

	o2 := o
	o2.Azar = func() float64 { return 0.5 }
	s2 := Nueva(o2)
	casos := []struct {
		fallos int
		quiero time.Duration
	}{
		{1, 18 * time.Millisecond},
		{2, 32400 * time.Microsecond},
		{3, 58320 * time.Microsecond},
	}
	for _, c := range casos {
		if got := s2.calcularEspera(c.fallos, false); got != c.quiero {
			t.Fatalf("espera(%d) = %v, se esperaba %v", c.fallos, got, c.quiero)
		}
	}

	o3 := o
	o3.EsperaTope = 15 * time.Millisecond
	o3.Azar = func() float64 { return 0.5 }
	if got := Nueva(o3).calcularEspera(3, false); got != 15*time.Millisecond {
		t.Fatalf("con tope = %v, se esperaba %v", got, 15*time.Millisecond)
	}

	o4 := o
	o4.Azar = func() float64 { return 0 }
	s4 := Nueva(o4)
	if got := s4.calcularEspera(1, false); got != 13500*time.Microsecond {
		t.Fatalf("azar=0 = %v, se esperaba %v", got, 13500*time.Microsecond)
	}
	o5 := o
	o5.Azar = func() float64 { return 1 }
	s5 := Nueva(o5)
	if got := s5.calcularEspera(1, false); got != 22500*time.Microsecond {
		t.Fatalf("azar=1 = %v, se esperaba %v", got, 22500*time.Microsecond)
	}
}

// --- criterio 7 ---

func TestEstablePoneFallosACero(t *testing.T) {
	o := opcionesPrueba()
	o.EsperaBase = 100 * time.Millisecond
	o.EsperaTope = 2 * time.Second
	o.Estable = 60 * time.Millisecond
	o.IntentosCaido = 3
	var llamadas atomic.Int32
	servidores := make(chan net.Conn, 1)
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		// Dos fallos previos; el tercer intento conecta; los siguientes fallan.
		if llamadas.Add(1) != 3 {
			return nil, errors.New("sin ruta")
		}
		cliente, servidor := net.Pipe()
		go func() {
			servirLogin(t, servidor, "alice", "secreta", 2234)
			servidores <- servidor
		}()
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Conectado)
	serv := <-servidores
	if s.fallosActuales() != 2 {
		t.Fatalf("fallos antes de conectar = %d, se esperaba 2", s.fallosActuales())
	}
	time.Sleep(100 * time.Millisecond)
	serv.Close()
	esperarEstado(t, s, Reintentando)
	// Sin el reinicio por Estable serían 3 fallos y la sesión estaría Caido.
	if f := s.fallosActuales(); f != 1 {
		t.Fatalf("fallos = %d tras Estable, se esperaba 1", f)
	}
	s.Parar()
}

// --- criterio 8 ---

func TestReloggedConectado(t *testing.T) {
	o := opcionesPrueba()
	o.EsperaBase = 15 * time.Millisecond
	var llamadas atomic.Int32
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		n := llamadas.Add(1)
		go func() {
			if n == 1 {
				servirLogin(t, servidor, "alice", "secreta", 2234)
				responder(t, servidor, protocolo.Relogged{})
				return
			}
			servirLogin(t, servidor, "alice", "secreta", 2234)
		}()
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Expulsado)
	if _, err := s.Estado(); !strings.Contains(err, "otro cliente") {
		t.Fatalf("error = %q", err)
	}
	time.Sleep(10 * o.EsperaBase)
	if n := llamadas.Load(); n != 1 {
		t.Fatalf("Marcar llamado %d veces en Expulsado", n)
	}
	s.Reconectar()
	fin := time.Now().Add(2 * time.Second)
	for llamadas.Load() < 2 && time.Now().Before(fin) {
		time.Sleep(time.Millisecond)
	}
	if llamadas.Load() < 2 {
		t.Fatalf("Reconectar no reconectó")
	}
	s.Parar()
}

// --- criterio 9 ---

func TestReloggedAntesDelLogin(t *testing.T) {
	o := opcionesPrueba()
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		go func() {
			if !esperarMensaje(t, servidor, protocolo.Login{Usuario: "alice", Contrasena: "secreta"}) {
				return
			}
			responder(t, servidor, protocolo.Relogged{})
		}()
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Expulsado)
	s.Parar()
}

// --- criterio 10 ---

func TestVigilanteDeSilencio(t *testing.T) {
	o := opcionesPrueba()
	o.SilencioPing = 60 * time.Millisecond
	o.SilencioMuerte = 60 * time.Millisecond
	var llamadas atomic.Int32
	var servidores sync.WaitGroup
	pingVisto := make(chan struct{}, 1)
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		n := llamadas.Add(1)
		servidores.Add(1)
		go func() {
			defer servidores.Done()
			if n != 1 {
				return // el reintento solo se cuenta: no hace falta atenderlo
			}
			servirLogin(t, servidor, "alice", "secreta", 2234)
			if esperarMensaje(t, servidor, protocolo.ServerPing{}) {
				pingVisto <- struct{}{}
			}
		}()
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Conectado)
	select {
	case <-pingVisto:
	case <-time.After(2 * time.Second):
		t.Fatalf("no llegó el ServerPing")
	}
	fin := time.Now().Add(2 * time.Second)
	for llamadas.Load() < 2 && time.Now().Before(fin) {
		time.Sleep(time.Millisecond)
	}
	if llamadas.Load() < 2 {
		t.Fatalf("el silencio no provocó reintento")
	}
	s.Parar()
	servidores.Wait() // ningún servidor falso sigue vivo al terminar la prueba
}

func TestTraficoTrasPingNoCierra(t *testing.T) {
	o := opcionesPrueba()
	o.SilencioPing = 60 * time.Millisecond
	o.SilencioMuerte = 60 * time.Millisecond
	var llamadas atomic.Int32
	pingVisto := make(chan struct{}, 1)
	pararTrafico := make(chan struct{})
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		n := llamadas.Add(1)
		go func() {
			servirLogin(t, servidor, "alice", "secreta", 2234)
			if n != 1 {
				return
			}
			if !esperarMensaje(t, servidor, protocolo.ServerPing{}) {
				return
			}
			pingVisto <- struct{}{}
			// Cualquier trama rearma el vigilante: no debe morir.
			for {
				select {
				case <-pararTrafico:
					return
				default:
				}
				if !responder(t, servidor, protocolo.Ignorado{Numero: 64, Carga: []byte{1}}) {
					return
				}
				time.Sleep(30 * time.Millisecond)
			}
		}()
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Conectado)
	<-pingVisto
	time.Sleep(4 * (o.SilencioPing + o.SilencioMuerte))
	if n := llamadas.Load(); n != 1 {
		t.Fatalf("Marcar llamado %d veces pese al tráfico", n)
	}
	close(pararTrafico)
	s.Parar()
}

// --- criterio 11 ---

func TestLoginSinRespuesta(t *testing.T) {
	o := opcionesPrueba()
	o.TiempoLogin = 60 * time.Millisecond
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		go func() {
			esperarMensaje(t, servidor, protocolo.Login{Usuario: "alice", Contrasena: "secreta"})
		}()
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Reintentando)
	if _, err := s.Estado(); !strings.Contains(err, "no contestó") {
		t.Fatalf("error = %q", err)
	}
	s.Parar()
}

// --- criterio 12 ---

func TestRepartoYSuscripciones(t *testing.T) {
	o := opcionesPrueba()
	s, serv, cancelar := conectarFalso(t, o)
	defer cancelar()
	defer s.Parar()

	chPeer, bajaPeer := s.Suscribir(protocolo.SrvConnectToPeer)
	chAddr, bajaAddr := s.Suscribir(protocolo.SrvGetPeerAddress)
	defer bajaAddr()

	responder(t, serv, protocolo.ConnectToPeerRecibido{Usuario: "bob", Tipo: "F", Token: 7})
	select {
	case m := <-chPeer:
		if _, ok := m.(protocolo.ConnectToPeerRecibido); !ok {
			t.Fatalf("mensaje = %T", m)
		}
	case <-time.After(time.Second):
		t.Fatalf("el suscriptor no recibió ConnectToPeer")
	}
	select {
	case m := <-chAddr:
		t.Fatalf("el suscriptor de GetPeerAddress recibió %T", m)
	default:
	}

	responder(t, serv, protocolo.Ignorado{Numero: 64, Carga: []byte{0xaa}})
	select {
	case m := <-chPeer:
		t.Fatalf("un mensaje desconocido llegó: %T", m)
	case <-time.After(50 * time.Millisecond):
	}

	bajaPeer()
	if _, abierto := <-chPeer; abierto {
		t.Fatalf("el canal del suscriptor no se cerró")
	}
}

// --- criterio 13 ---

func TestSuscriptorLentoNoBloquea(t *testing.T) {
	o := opcionesPrueba()
	s, serv, cancelar := conectarFalso(t, o)
	defer cancelar()
	defer s.Parar()

	_, bajaLento := s.Suscribir(protocolo.SrvConnectToPeer)
	defer bajaLento()
	chRapido, bajaRapido := s.Suscribir(protocolo.SrvConnectToPeer)
	defer bajaRapido()

	const total = 300
	var recibidos atomic.Int32
	fin := make(chan struct{})
	go func() {
		for i := 0; i < total; i++ {
			select {
			case <-chRapido:
				recibidos.Add(1)
			case <-time.After(3 * time.Second):
				close(fin)
				return
			}
		}
		close(fin)
	}()

	go func() {
		for i := 0; i < total; i++ {
			if !responder(t, serv, protocolo.ConnectToPeerRecibido{Usuario: "bob", Tipo: "F", Token: uint32(i)}) {
				return
			}
		}
	}()

	select {
	case <-fin:
	case <-time.After(5 * time.Second):
		t.Fatalf("el suscriptor rápido no recibió los %d mensajes", total)
	}
	if recibidos.Load() != total {
		t.Fatalf("recibidos = %d, se esperaban %d", recibidos.Load(), total)
	}
}

// --- criterio 14 ---

func TestTramaRotaSeSalta(t *testing.T) {
	o := opcionesPrueba()
	s, serv, cancelar := conectarFalso(t, o)
	defer cancelar()
	defer s.Parar()

	ch, baja := s.Suscribir(protocolo.SrvConnectToPeer)
	defer baja()

	// GetPeerAddress truncado: sin el campo puerto.
	cuerpo := make([]byte, 0, 16)
	usuario := []byte("bob")
	cuerpo = append(cuerpo, u32le(uint32(len(usuario)))...)
	cuerpo = append(cuerpo, usuario...)
	cuerpo = append(cuerpo, u32le(0)...)
	crudo := tramaCruda(protocolo.SrvGetPeerAddress, cuerpo)
	serv.SetWriteDeadline(time.Now().Add(time.Second))
	serv.Write(crudo)
	responder(t, serv, protocolo.ConnectToPeerRecibido{Usuario: "bob", Tipo: "F", Token: 7})

	select {
	case m := <-ch:
		if _, ok := m.(protocolo.ConnectToPeerRecibido); !ok {
			t.Fatalf("mensaje = %T", m)
		}
	case <-time.After(time.Second):
		t.Fatalf("el mensaje siguiente a la trama rota no llegó")
	}
}

func TestTramaDemasiadoGrandeReintenta(t *testing.T) {
	o := opcionesPrueba()
	var llamadas atomic.Int32
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		n := llamadas.Add(1)
		go func() {
			if !esperarMensaje(t, servidor, protocolo.Login{Usuario: "alice", Contrasena: "secreta"}) {
				return
			}
			if n == 1 {
				var cab [4]byte
				binary.LittleEndian.PutUint32(cab[:], 9<<20)
				servidor.SetWriteDeadline(time.Now().Add(time.Second))
				servidor.Write(cab[:])
				return
			}
			responder(t, servidor, protocolo.LoginRecibido{Ok: true})
			for _, m := range secuenciaEsperada("alice", 2234) {
				if !esperarMensaje(t, servidor, m) {
					return
				}
			}
		}()
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Conectado)
	s.Parar()
	if llamadas.Load() < 2 {
		t.Fatalf("no se reintentó tras la trama enorme")
	}
}

// --- criterio 15 ---

func TestEnvioConcurrente(t *testing.T) {
	o := opcionesPrueba()
	o.TiempoEscritura = 2 * time.Second
	s, serv, cancelar := conectarFalso(t, o)
	defer cancelar()
	defer s.Parar()

	const gorrutinas = 20
	const porGorrutina = 50
	esperados := map[string]bool{}
	for i := 0; i < gorrutinas*porGorrutina; i++ {
		token := uint32(i + 1)
		consulta := fmt.Sprintf("cancion-%d", token)
		esperados[string(protocolo.FileSearch{Token: token, Consulta: consulta}.Trama())] = true
	}

	errores := make(chan error, gorrutinas)
	var wg sync.WaitGroup
	for g := 0; g < gorrutinas; g++ {
		wg.Add(1)
		go func(g int) {
			defer wg.Done()
			for j := 0; j < porGorrutina; j++ {
				token := uint32(g*porGorrutina + j + 1)
				if err := s.Enviar(protocolo.FileSearch{Token: token, Consulta: fmt.Sprintf("cancion-%d", token)}); err != nil {
					errores <- err
					return
				}
			}
		}(g)
	}

	recibidos := 0
	for recibidos < gorrutinas*porGorrutina {
		serv.SetReadDeadline(time.Now().Add(5 * time.Second))
		codigo, carga, err := protocolo.LeerTrama(serv, protocolo.DialectoServidor)
		if err != nil {
			t.Fatalf("leyendo envío %d: %v", recibidos, err)
		}
		full := tramaCruda(codigo, carga)
		if !esperados[string(full)] {
			t.Fatalf("trama mezclada o inesperada: %x", full)
		}
		delete(esperados, string(full))
		recibidos++
	}
	wg.Wait()
	select {
	case err := <-errores:
		t.Fatalf("Enviar devolvió: %v", err)
	default:
	}
	if len(esperados) != 0 {
		t.Fatalf("faltaron %d tramas", len(esperados))
	}

	var suelta Sesion
	if err := suelta.Enviar(protocolo.FileSearch{Token: 1}); !errors.Is(err, ErrDesconectada) {
		t.Fatalf("Enviar sin conexión = %v", err)
	}
}

// --- criterio 16 ---

func TestCambiarCuentaConectada(t *testing.T) {
	o := opcionesPrueba()
	var llamadas atomic.Int32
	primera := make(chan net.Conn, 1)
	segunda := make(chan struct{}, 1)
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		n := llamadas.Add(1)
		if n == 1 {
			go func() {
				servirLogin(t, servidor, "alice", "secreta", 2234)
				primera <- servidor
			}()
		} else {
			go func() {
				if !esperarMensaje(t, servidor, protocolo.Login{Usuario: "bob", Contrasena: "nueva"}) {
					return
				}
				responder(t, servidor, protocolo.LoginRecibido{Ok: true})
				for _, m := range secuenciaEsperada("bob", 2234) {
					if !esperarMensaje(t, servidor, m) {
						return
					}
				}
				segunda <- struct{}{}
			}()
		}
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	<-primera
	esperarEstado(t, s, Conectado)
	s.CambiarCuenta("bob", "nueva")
	select {
	case <-segunda:
	case <-time.After(3 * time.Second):
		t.Fatalf("el servidor no vio el login con la cuenta nueva")
	}
	if s.Usuario() != "bob" {
		t.Fatalf("usuario = %q", s.Usuario())
	}
	s.Parar()
}

// --- criterio 17 ---

func TestProbarLoginAceptado(t *testing.T) {
	servidor := make(chan net.Conn, 1)
	marcar := func(context.Context, string) (net.Conn, error) {
		cliente, servidorPipe := net.Pipe()
		servidor <- servidorPipe
		return cliente, nil
	}
	go func() {
		conn := <-servidor
		esperarMensaje(t, conn, protocolo.Login{Usuario: "alice", Contrasena: "secreta"})
		responder(t, conn, protocolo.LoginRecibido{Ok: true})
	}()
	if err := ProbarLogin(context.Background(), "falso", marcar, "alice", "secreta"); err != nil {
		t.Fatalf("ProbarLogin = %v", err)
	}
}

func TestProbarLoginRechazado(t *testing.T) {
	marcar := func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		go func() {
			if !esperarMensaje(t, servidor, protocolo.Login{Usuario: "alice", Contrasena: "mala"}) {
				return
			}
			responder(t, servidor, protocolo.LoginRecibido{Ok: false, Motivo: "INVALIDPASS"})
		}()
		return cliente, nil
	}
	err := ProbarLogin(context.Background(), "falso", marcar, "alice", "mala")
	if err == nil || !strings.Contains(err.Error(), "Contraseña incorrecta") {
		t.Fatalf("ProbarLogin = %v", err)
	}
}

func TestProbarLoginMudoYCierra(t *testing.T) {
	servidor := make(chan net.Conn, 1)
	cierre := make(chan net.Conn, 1)
	marcar := func(context.Context, string) (net.Conn, error) {
		cliente, servidorPipe := net.Pipe()
		servidor <- servidorPipe
		return cliente, nil
	}
	go func() {
		conn := <-servidor
		cierre <- conn
		esperarMensaje(t, conn, protocolo.Login{Usuario: "alice", Contrasena: "secreta"})
		// Silencio: no responde.
	}()
	ctx, cancelar := context.WithTimeout(context.Background(), 80*time.Millisecond)
	defer cancelar()
	inicio := time.Now()
	err := ProbarLogin(ctx, "falso", marcar, "alice", "secreta")
	if err == nil {
		t.Fatalf("ProbarLogin mudo no falló")
	}
	if time.Since(inicio) > 10*time.Second {
		t.Fatalf("ProbarLogin mudo tardó demasiado")
	}

	// La conexión de prueba se cierra: el extremo servidor ve EOF.
	conn := <-cierre
	conn.SetReadDeadline(time.Now().Add(time.Second))
	if _, err := conn.Read(make([]byte, 1)); err != io.EOF {
		t.Fatalf("la conexión de prueba no se cerró: %v", err)
	}
}

// --- criterio 18 ---

func TestProbarMismaCuentaConectada(t *testing.T) {
	o := opcionesPrueba()
	var llamadas atomic.Int32
	s, _, cancelar := conectarFalsoContando(t, o, &llamadas)
	defer cancelar()
	defer s.Parar()
	antes := llamadas.Load()
	if err := s.Probar(context.Background(), "alice", "secreta"); err != nil {
		t.Fatalf("Probar = %v", err)
	}
	time.Sleep(50 * time.Millisecond)
	if llamadas.Load() != antes {
		t.Fatalf("Probar abrió una conexión nueva")
	}
}

// conectarFalsoContando es conectarFalso contando las llamadas a Marcar.
func conectarFalsoContando(t *testing.T, o Opciones, llamadas *atomic.Int32) (*Sesion, net.Conn, context.CancelFunc) {
	t.Helper()
	cliente, servidor := net.Pipe()
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		llamadas.Add(1)
		return cliente, nil
	}
	puerto := o.PuertoEscucha()
	listo := make(chan net.Conn, 1)
	go func() {
		servirLogin(t, servidor, o.Usuario, o.Contrasena, puerto)
		listo <- servidor
	}()
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	s.Arrancar(ctx)
	esperarEstado(t, s, Conectado)
	return s, <-listo, cancelar
}

// --- criterio 19 ---

func TestPararApagaYNoDejaGorrutinas(t *testing.T) {
	antes := runtime.NumGoroutine()
	o := opcionesPrueba()
	s, _, cancelar := conectarFalso(t, o)
	_ = cancelar
	esperarEstado(t, s, Conectado)
	s.Parar()
	if c, _ := s.Estado(); c != Apagado {
		t.Fatalf("estado tras Parar = %q", c)
	}
	fin := time.Now().Add(2 * time.Second)
	for time.Now().Before(fin) {
		if runtime.NumGoroutine() <= antes+2 {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("gorrutinas vivas: antes %d, ahora %d", antes, runtime.NumGoroutine())
}

// --- utilidades ---

func u32le(v uint32) []byte {
	b := make([]byte, 4)
	binary.LittleEndian.PutUint32(b, v)
	return b
}

// tramaCruda arma una trama de servidor con el código y el cuerpo dados.
func tramaCruda(codigo uint32, cuerpo []byte) []byte {
	b := make([]byte, 8+len(cuerpo))
	binary.LittleEndian.PutUint32(b[0:], uint32(4+len(cuerpo)))
	binary.LittleEndian.PutUint32(b[4:], codigo)
	copy(b[8:], cuerpo)
	return b
}

// --- órdenes rancias ---

func TestCambiarCuentaDesdeCredencialesNoDejaRestos(t *testing.T) {
	o := opcionesPrueba()
	var llamadas atomic.Int32
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		if llamadas.Add(1) == 1 {
			go func() {
				if esperarMensaje(t, servidor, protocolo.Login{Usuario: "alice", Contrasena: "secreta"}) {
					responder(t, servidor, protocolo.LoginRecibido{Ok: false, Motivo: "INVALIDPASS"})
				}
			}()
			return cliente, nil
		}
		go servirLogin(t, servidor, "bob", "nueva", 2234)
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Credenciales)
	s.CambiarCuenta("bob", "nueva")
	esperarEstado(t, s, Conectado)
	time.Sleep(10 * o.EsperaBase)

	if n := llamadas.Load(); n != 2 {
		t.Fatalf("Marcar llamado %d veces, se esperaban 2 (sin login extra)", n)
	}
	s.mu.Lock()
	reiniciar := s.reiniciar
	s.mu.Unlock()
	if reiniciar || len(s.senal) != 0 {
		t.Fatalf("órdenes rancias: reiniciar=%v, señales=%d", reiniciar, len(s.senal))
	}
	s.Parar()
}

func TestNuevaSinPuertoEscuchaPanica(t *testing.T) {
	defer func() {
		if recover() == nil {
			t.Fatalf("Nueva sin PuertoEscucha debería hacer panic")
		}
	}()
	o := opcionesPrueba()
	o.PuertoEscucha = nil
	Nueva(o)
}

// registroSeguro es un buffer de log protegido para leerlo sin carreras.
type registroSeguro struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (r *registroSeguro) Write(p []byte) (int, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.b.Write(p)
}

func (r *registroSeguro) contiene(texto string) bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	return strings.Contains(r.b.String(), texto)
}

// --- criterio 20 ---

func TestRegistroDeCambiosDeEstado(t *testing.T) {
	var buf registroSeguro
	anterior := log.Writer()
	log.SetOutput(&buf)
	defer log.SetOutput(anterior)

	o := opcionesPrueba()
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		go servirLogin(t, servidor, "alice", "secreta", 2234)
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Conectado)
	if !buf.contiene("[soulseek/sesion] conectado como alice") {
		t.Errorf("no se registró la conexión")
	}
	s.Desconectar()
	esperarEstado(t, s, Desconectado)
	if !buf.contiene("[soulseek/sesion] desconectado") {
		t.Errorf("no se registró la desconexión")
	}
	s.Parar()
}

func TestTramaRotaRearmaVigilante(t *testing.T) {
	o := opcionesPrueba()
	o.SilencioPing = 100 * time.Millisecond
	o.SilencioMuerte = 100 * time.Millisecond
	s, serv, cancelar := conectarFalso(t, o)
	defer cancelar()
	// Una trama GetPeerAddress con cuerpo truncado cada 40 ms durante 500 ms:
	// no decodifica, pero cuenta como actividad y la sesión no se cierra.
	rota := tramaCruda(protocolo.SrvGetPeerAddress, append(u32le(3), "bob"...))
	fin := time.Now().Add(500 * time.Millisecond)
	go io.Copy(io.Discard, serv)
	for time.Now().Before(fin) {
		serv.SetWriteDeadline(time.Now().Add(time.Second))
		if _, err := serv.Write(rota); err != nil {
			t.Fatalf("escribiendo trama rota: %v", err)
		}
		time.Sleep(40 * time.Millisecond)
	}
	if c, e := s.Estado(); c != Conectado {
		t.Fatalf("estado = %q (%s), el silencio no debía dispararse", c, e)
	}
	s.Parar()
}

// --- Desconectar ---

// marcarQueSirveLogin devuelve un Marcador que atiende cada intento con la
// cuenta dada y cuenta las llamadas.
func marcarQueSirveLogin(t *testing.T, llamadas *atomic.Int32, usuario, contrasena string) Marcador {
	return func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		llamadas.Add(1)
		go servirLogin(t, servidor, usuario, contrasena, 2234)
		return cliente, nil
	}
}

// TestDesconectarNoReintenta: tras Desconectar, el bucle no vuelve a marcar. Si
// se quitara `|| estado == Desconectado` de la espera del bucle, reconectaría
// y `Marcar` se llamaría una segunda vez.
func TestDesconectarNoReintenta(t *testing.T) {
	o := opcionesPrueba()
	o.EsperaBase = 15 * time.Millisecond
	var llamadas atomic.Int32
	o.Marcar = marcarQueSirveLogin(t, &llamadas, "alice", "secreta")
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Conectado)
	s.Desconectar()
	esperarEstado(t, s, Desconectado)
	time.Sleep(10 * o.EsperaBase)
	if n := llamadas.Load(); n != 1 {
		t.Fatalf("Marcar llamado %d veces tras Desconectar", n)
	}
	s.Parar()
}

func TestReconectarDesdeDesconectado(t *testing.T) {
	o := opcionesPrueba()
	o.EsperaBase = 15 * time.Millisecond
	var llamadas atomic.Int32
	o.Marcar = marcarQueSirveLogin(t, &llamadas, "alice", "secreta")
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Conectado)
	s.Desconectar()
	esperarEstado(t, s, Desconectado)
	s.Reconectar()
	esperarEstado(t, s, Conectado)
	if n := llamadas.Load(); n != 2 {
		t.Fatalf("Marcar llamado %d veces, se esperaban 2 tras Reconectar", n)
	}
	s.Parar()
}

func TestEmpezarDesconectada(t *testing.T) {
	o := opcionesPrueba()
	o.EsperaBase = 15 * time.Millisecond
	o.EmpezarDesconectada = true
	var llamadas atomic.Int32
	o.Marcar = marcarQueSirveLogin(t, &llamadas, "alice", "secreta")
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	// El bucle no marca: se queda en Desconectado hasta Reconectar.
	time.Sleep(10 * o.EsperaBase)
	if n := llamadas.Load(); n != 0 {
		t.Fatalf("Marcar llamado %d veces con EmpezarDesconectada", n)
	}
	if c, _ := s.Estado(); c != Desconectado {
		t.Fatalf("estado = %q, se esperaba desconectado", c)
	}
	s.Reconectar()
	esperarEstado(t, s, Conectado)
	if n := llamadas.Load(); n != 1 {
		t.Fatalf("Marcar llamado %d veces, se esperaba 1 tras Reconectar", n)
	}
	s.Parar()
}

func TestCambiarCuentaDesdeDesconectado(t *testing.T) {
	o := opcionesPrueba()
	o.EsperaBase = 15 * time.Millisecond
	var llamadas atomic.Int32
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		n := llamadas.Add(1)
		if n == 1 {
			go servirLogin(t, servidor, "alice", "secreta", 2234)
		} else {
			go servirLogin(t, servidor, "bob", "nueva", 2234)
		}
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Conectado)
	s.Desconectar()
	esperarEstado(t, s, Desconectado)
	s.CambiarCuenta("bob", "nueva")
	esperarEstado(t, s, Conectado)
	if s.Usuario() != "bob" {
		t.Fatalf("usuario = %q, se esperaba bob", s.Usuario())
	}
	s.Parar()
}

func TestDesconectarDesdeReintentando(t *testing.T) {
	o := opcionesPrueba()
	o.EsperaBase = 15 * time.Millisecond
	o.IntentosCaido = 100 // no debe llegar a Caido
	var llamadas atomic.Int32
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		llamadas.Add(1)
		return nil, errors.New("sin ruta")
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Reintentando)
	s.Desconectar()
	esperarEstado(t, s, Desconectado)
	n := llamadas.Load()
	time.Sleep(10 * o.EsperaBase)
	if llamadas.Load() != n {
		t.Fatalf("Marcar se llamó estando desconectado")
	}
	s.Parar()
}

func TestDesconectarDesdeCaido(t *testing.T) {
	o := opcionesPrueba()
	o.IntentosCaido = 1
	o.EsperaCaido = 15 * time.Millisecond
	var llamadas atomic.Int32
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		llamadas.Add(1)
		return nil, errors.New("sin ruta")
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Caido)
	s.Desconectar()
	esperarEstado(t, s, Desconectado)
	n := llamadas.Load()
	time.Sleep(10 * o.EsperaCaido)
	if llamadas.Load() != n {
		t.Fatalf("Marcar se llamó estando desconectado")
	}
	s.Parar()
}

func TestDesconectarDesdeConectando(t *testing.T) {
	o := opcionesPrueba()
	o.EsperaBase = 15 * time.Millisecond
	var llamadas atomic.Int32
	responder := make(chan struct{})
	loginLeido := make(chan struct{}, 1)
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		cliente, servidor := net.Pipe()
		llamadas.Add(1)
		go func() {
			if !esperarMensaje(t, servidor, protocolo.Login{Usuario: "alice", Contrasena: "secreta"}) {
				return
			}
			loginLeido <- struct{}{}
			<-responder
			// La conexión puede estar ya cerrada por Desconectar: el error no
			// importa y no debe hacer fallar la prueba.
			servidor.SetWriteDeadline(time.Now().Add(time.Second))
			servidor.Write(protocolo.LoginRecibido{Ok: true}.Trama())
		}()
		return cliente, nil
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Conectando)
	// Sin esperar al login, Desconectar puede cerrar antes de que el doble lo lea.
	<-loginLeido
	s.Desconectar()
	esperarEstado(t, s, Desconectado)
	close(responder)
	time.Sleep(10 * o.EsperaBase)
	if n := llamadas.Load(); n != 1 {
		t.Fatalf("Marcar llamado %d veces tras Desconectar", n)
	}
	s.Parar()
}

func TestDesconectarMientrasSeMarca(t *testing.T) {
	o := opcionesPrueba()
	o.EsperaBase = 15 * time.Millisecond
	marcando := make(chan struct{})
	liberar := make(chan struct{})
	var una sync.Once
	var llamadas atomic.Int32
	o.Marcar = func(context.Context, string) (net.Conn, error) {
		llamadas.Add(1)
		una.Do(func() { close(marcando) })
		<-liberar
		return nil, errors.New("tarde")
	}
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	<-marcando
	s.Desconectar()
	esperarEstado(t, s, Desconectado)
	close(liberar)
	time.Sleep(10 * o.EsperaBase)
	if n := llamadas.Load(); n != 1 {
		t.Fatalf("Marcar llamado %d veces tras desconectar mientras marcaba", n)
	}
	s.Parar()
}

func TestPararTrasDesconectar(t *testing.T) {
	o := opcionesPrueba()
	o.EsperaBase = 15 * time.Millisecond
	var llamadas atomic.Int32
	o.Marcar = marcarQueSirveLogin(t, &llamadas, "alice", "secreta")
	s := Nueva(o)
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	s.Arrancar(ctx)
	esperarEstado(t, s, Conectado)
	s.Desconectar()
	esperarEstado(t, s, Desconectado)
	s.Parar()
	if c, _ := s.Estado(); c != Apagado {
		t.Fatalf("estado tras Parar = %q, se esperaba apagado", c)
	}
}

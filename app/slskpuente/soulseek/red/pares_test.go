package red_test

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"log"
	"net"
	"os"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
	"joseante/slskpuente/soulseek/red"
)

// conectarP abre una conexión con la escucha, manda el PeerInit de usuario y
// devuelve el socket ya dado de alta como P.
func conectarP(t *testing.T, rd *red.Red, usuario string) net.Conn {
	t.Helper()
	conn := dialEscucha(t, rd)
	escribir(t, conn, protocolo.PeerInit{Usuario: usuario, Tipo: protocolo.TipoPeer})
	return conn
}

// esperarConexionesP bloquea hasta que la red tenga ese número de conexiones P
// o venza el plazo de la prueba.
func esperarConexionesP(t *testing.T, rd *red.Red, n int) {
	t.Helper()
	limite := time.Now().Add(2 * time.Second)
	for time.Now().Before(limite) {
		if rd.ConexionesP() == n {
			return
		}
		time.Sleep(5 * time.Millisecond)
	}
	t.Fatalf("conexiones P = %d, se esperaban %d", rd.ConexionesP(), n)
}

// estaCerrada dice si el otro extremo de conn ya no está: recibe EOF o un
// error de red, pero no un vencimiento de plazo (que significaría que sigue
// abierta y callada).
func estaCerrada(t *testing.T, conn net.Conn) bool {
	t.Helper()
	conn.SetReadDeadline(time.Now().Add(2 * time.Second))
	buf := make([]byte, 1)
	_, err := conn.Read(buf)
	if err == nil {
		return false
	}
	var vencido net.Error
	if errors.As(err, &vencido) && vencido.Timeout() {
		return false
	}
	return true
}

// TestInactividadCierraP cubre el arreglo 1: una P que conecta y calla se
// cierra al vencer el plazo de inactividad.
func TestInactividadCierraP(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.Inactividad = 300 * time.Millisecond
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	conn := conectarP(t, rd, "bob")
	defer conn.Close()
	esperarConexionesP(t, rd, 1)

	if !estaCerrada(t, conn) {
		t.Fatal("la P sin tráfico seguía abierta pasado el plazo de inactividad")
	}
	esperarConexionesP(t, rd, 0)
}

// TestSustituirCierraLaVieja cubre el arreglo 2: al sustituir la P de un
// usuario por una nueva, la vieja se cierra.
func TestSustituirCierraLaVieja(t *testing.T) {
	srv := nuevoServidor("yo")
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	vieja := conectarP(t, rd, "bob")
	defer vieja.Close()
	esperarConexionesP(t, rd, 1)

	nueva := conectarP(t, rd, "bob")
	defer nueva.Close()

	if !estaCerrada(t, vieja) {
		t.Fatal("la conexión vieja de bob seguía abierta tras sustituirla")
	}
	esperarConexionesP(t, rd, 1)
}

// bombear escribe m cada intervalo hasta el plazo, ignorando los fallos de la
// conexión: puede haberse cerrado por inactividad a mitad de camino.
func bombear(conn net.Conn, m protocolo.Mensaje, intervalo, plazo time.Duration) {
	fin := time.Now().Add(plazo)
	for time.Now().Before(fin) {
		conn.SetWriteDeadline(time.Now().Add(time.Second))
		if _, err := conn.Write(m.Trama()); err != nil {
			return
		}
		time.Sleep(intervalo)
	}
}

// TestInactividadIgnoraPeticiones cubre el arreglo 2: una P a la que el par
// solo le manda peticiones que red contesta sola (UserInfoRequest) se cierra al
// vencer Inactividad aunque el par pregunte cada poco.
func TestInactividadIgnoraPeticiones(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.Inactividad = 400 * time.Millisecond
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	conn := conectarP(t, rd, "bob")
	defer conn.Close()
	esperarConexionesP(t, rd, 1)

	bombear(conn, protocolo.UserInfoRequest{}, 80*time.Millisecond, 700*time.Millisecond)

	if !estaCerrada(t, conn) {
		t.Fatal("una P cuyo par solo pregunta seguía abierta pasado Inactividad")
	}
	esperarConexionesP(t, rd, 0)
}

// TestInactividadRenuevaConRespuesta cubre el arreglo 2 por el otro lado: una
// P cuyo par nos responde a una búsqueda cada poco no caduca.
func TestInactividadRenuevaConRespuesta(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.Inactividad = 400 * time.Millisecond
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	conn := conectarP(t, rd, "bob")
	defer conn.Close()
	esperarConexionesP(t, rd, 1)

	respuesta := protocolo.FileSearchResponse{
		Usuario: "bob", Token: 1,
		Ficheros: []protocolo.Fichero{{Ruta: "@@x\\a.flac", Tamano: 10}},
	}
	// El bombeo dura más que Inactividad: sin renovación, la P ya se habría
	// cerrado a mitad de camino.
	bombear(conn, respuesta, 80*time.Millisecond, 700*time.Millisecond)

	if n := rd.ConexionesP(); n != 1 {
		t.Fatalf("conexiones P = %d: una P que responde a una búsqueda caducó por inactividad", n)
	}
}

// TestTopeConexionesPPorIP cubre el arreglo 3: al pasar el tope de P por IP, la
// nueva se rechaza.
func TestTopeConexionesPPorIP(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.MaxConexionesP = 100
	o.MaxConexionesPPorIP = 3
	o.Inactividad = 5 * time.Second // que el revisor de inactividad no intervenga
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	var vivas []net.Conn
	for i := 0; i < 3; i++ {
		c := conectarP(t, rd, fmt.Sprintf("u%d", i))
		defer c.Close()
		vivas = append(vivas, c)
		esperarConexionesP(t, rd, i+1)
	}

	cuarta := conectarP(t, rd, "u9")
	defer cuarta.Close()
	if !estaCerrada(t, cuarta) {
		t.Fatal("la cuarta P de la misma IP no se rechazó")
	}
	if n := rd.ConexionesP(); n != 3 {
		t.Fatalf("conexiones P = %d, se esperaba 3 (tope por IP)", n)
	}
}

// TestSustituirConTopeLleno cubre el arreglo 4: al sustituir la P del mismo
// usuario con el tope global lleno, la vieja libera su sitio y la nueva se
// acepta en vez de rechazarse.
func TestSustituirConTopeLleno(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.MaxConexionesP = 2
	o.Inactividad = 5 * time.Second // que el revisor de inactividad no intervenga
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	viejaU1 := conectarP(t, rd, "u1")
	defer viejaU1.Close()
	esperarConexionesP(t, rd, 1)
	u2 := conectarP(t, rd, "u2")
	defer u2.Close()
	esperarConexionesP(t, rd, 2)

	nuevaU1 := conectarP(t, rd, "u1")
	defer nuevaU1.Close()
	if estaCerrada(t, nuevaU1) {
		t.Fatal("con el tope lleno no se aceptó la reconexión del mismo usuario")
	}
	esperarConexionesP(t, rd, 2)
	if !estaCerrada(t, viejaU1) {
		t.Fatal("la P vieja de u1 no se cerró al sustituirla")
	}
}

// contadorRechazos cuenta las líneas de registro del aviso de P rechazadas por
// tope.
type contadorRechazos struct {
	n atomic.Int64
}

func (c *contadorRechazos) Write(p []byte) (int, error) {
	if bytes.Contains(p, []byte("rechazadas por el tope")) {
		c.n.Add(1)
	}
	return len(p), nil
}

// TestRechazoPTopeAvisaUnaVez cubre el arreglo 5: varias P rechazadas por tope
// seguidas dejan, como mucho, una línea de registro.
func TestRechazoPTopeAvisaUnaVez(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.MaxConexionesP = 1
	o.Inactividad = 5 * time.Second
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	avisos := &contadorRechazos{}
	log.SetOutput(avisos)
	defer log.SetOutput(os.Stderr)

	una := conectarP(t, rd, "u1")
	defer una.Close()
	esperarConexionesP(t, rd, 1)

	for i := 0; i < 3; i++ {
		c := conectarP(t, rd, fmt.Sprintf("x%d", i))
		if !estaCerrada(t, c) {
			t.Fatal("con el tope lleno, la P nueva no se rechazó")
		}
		c.Close()
	}
	if n := avisos.n.Load(); n != 1 {
		t.Fatalf("avisos de rechazo = %d, se esperaba 1 (uno por minuto)", n)
	}
}

// TestTopeConexionesP cubre el arreglo 3: con el tope lleno y sin inactivas,
// la nueva se rechaza y el número no crece.
func TestTopeConexionesP(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.MaxConexionesP = 2
	o.Inactividad = 5 * time.Second // que el revisor de inactividad no intervenga
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	una := conectarP(t, rd, "u1")
	defer una.Close()
	esperarConexionesP(t, rd, 1)
	dos := conectarP(t, rd, "u2")
	defer dos.Close()
	esperarConexionesP(t, rd, 2)

	tres := conectarP(t, rd, "u3")
	defer tres.Close()
	if !estaCerrada(t, tres) {
		t.Fatal("con el tope lleno, la conexión nueva no se rechazó")
	}
	if n := rd.ConexionesP(); n != 2 {
		t.Fatalf("conexiones P = %d, se esperaba 2 (no crece con el tope lleno)", n)
	}
}

// TestCerrarConexionesPares cubre el arreglo 4: cerrar los pares deja a cero
// las conexiones P y el otro extremo lo nota.
func TestCerrarConexionesPares(t *testing.T) {
	srv := nuevoServidor("yo")
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	una := conectarP(t, rd, "u1")
	defer una.Close()
	esperarConexionesP(t, rd, 1)
	dos := conectarP(t, rd, "u2")
	defer dos.Close()
	esperarConexionesP(t, rd, 2)

	rd.CerrarConexionesPares()

	esperarConexionesP(t, rd, 0)
	if !estaCerrada(t, una) || !estaCerrada(t, dos) {
		t.Fatal("alguna conexión de par seguía abierta tras CerrarConexionesPares")
	}
}

// escuchaRota es un net.Listener cuyo Accept siempre falla con un error que no
// es el cierre: sirve para ver la espera creciente del bucle de aceptar.
type escuchaRota struct {
	llamadas atomic.Int64
	cerrada  chan struct{}
	una      sync.Once
}

func (e *escuchaRota) Accept() (net.Conn, error) {
	select {
	case <-e.cerrada:
		return nil, net.ErrClosed
	default:
	}
	e.llamadas.Add(1)
	return nil, errors.New("fallo simulado de Accept")
}

func (e *escuchaRota) Close() error {
	e.una.Do(func() { close(e.cerrada) })
	return nil
}

func (e *escuchaRota) Addr() net.Addr { return &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)} }

// contadorAvisos cuenta las líneas de registro del bucle de aceptar.
type contadorAvisos struct {
	n atomic.Int64
}

func (c *contadorAvisos) Write(p []byte) (int, error) {
	if bytes.Contains(p, []byte("error aceptando conexión")) {
		c.n.Add(1)
	}
	return len(p), nil
}

// TestAceptarEsperaCreciente cubre el arreglo 5: ante un error que no es el
// cierre, el bucle no gira en caliente (espera creciente) y avisa una sola vez
// por minuto.
func TestAceptarEsperaCreciente(t *testing.T) {
	srv := nuevoServidor("yo")
	rota := &escuchaRota{cerrada: make(chan struct{})}
	o := opcionesPrueba(t, srv)
	o.Escuchar = func(string) (net.Listener, error) { return rota, nil }
	rd := red.Nueva(o)

	avisos := &contadorAvisos{}
	log.SetOutput(avisos)
	defer log.SetOutput(os.Stderr)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	time.Sleep(500 * time.Millisecond)
	if n := rota.llamadas.Load(); n < 3 || n > 20 {
		t.Fatalf("el bucle de aceptar hizo %d llamadas en 500 ms; se esperaba una espera creciente", n)
	}
	if n := avisos.n.Load(); n != 1 {
		t.Fatalf("avisos de aceptar = %d en 500 ms, se esperaba 1 (uno por minuto)", n)
	}
}

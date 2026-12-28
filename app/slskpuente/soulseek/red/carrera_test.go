package red_test

import (
	"context"
	"encoding/binary"
	"errors"
	"io"
	"net"
	"reflect"
	"testing"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
	"joseante/slskpuente/soulseek/red"
)

// TestDirecta cubre el criterio 2: la mitad directa marca al peer, manda
// PeerInit y luego el mensaje de Enviar.
func TestDirecta(t *testing.T) {
	srv := nuevoServidor("yo")
	peer := nuevoPeerFalso(t)
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	mensaje := protocolo.TransferRequest{Direccion: protocolo.DireccionSubida, Token: 3, Fichero: "@@x\\a.flac", Tamano: 10}
	errCh := make(chan error, 1)
	go func() { errCh <- rd.Enviar(ctx, "bob", mensaje) }()

	esperarEnviado(t, srv, "ConnectToPeer", func(m protocolo.Mensaje) bool {
		v, ok := esDe[protocolo.ConnectToPeer](m)
		return ok && v.Usuario == "bob" && v.Tipo == protocolo.TipoPeer
	})
	esperarEnviado(t, srv, "GetPeerAddress", func(m protocolo.Mensaje) bool {
		v, ok := esDe[protocolo.GetPeerAddress](m)
		return ok && v.Usuario == "bob"
	})
	srv.inyectar(protocolo.GetPeerAddressRecibido{Usuario: "bob", IP: ip4(127, 0, 0, 1), Puerto: peer.puerto()})

	conn := peer.aceptar(t)
	defer conn.Close()
	init := leerInit(t, conn).(protocolo.PeerInit)
	if init.Usuario != "yo" || init.Tipo != protocolo.TipoPeer {
		t.Fatalf("PeerInit = %#v, se esperaba yo/P", init)
	}
	if got := leerPeer(t, conn); !reflect.DeepEqual(got, mensaje) {
		t.Fatalf("mensaje = %#v, se esperaba %#v", got, mensaje)
	}
	if err := <-errCh; err != nil {
		t.Fatalf("Enviar: %v", err)
	}
}

// TestIndirecta cubre el criterio 3: sin dirección directa, el peer nos marca
// con PierceFireWall y por ahí va el mensaje.
func TestIndirecta(t *testing.T) {
	srv := nuevoServidor("yo")
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	mensaje := protocolo.QueueUpload{Fichero: "@@x\\a.flac"}
	errCh := make(chan error, 1)
	go func() { errCh <- rd.Enviar(ctx, "bob", mensaje) }()

	token := tokenDeConnect(t, srv, "bob")
	srv.inyectar(protocolo.GetPeerAddressRecibido{Usuario: "bob"})

	conn := dialEscucha(t, rd)
	defer conn.Close()
	escribir(t, conn, protocolo.PierceFireWall{Token: token})
	if got := leerPeer(t, conn); !reflect.DeepEqual(got, mensaje) {
		t.Fatalf("mensaje = %#v, se esperaba %#v", got, mensaje)
	}
	if err := <-errCh; err != nil {
		t.Fatalf("Enviar: %v", err)
	}
}

// TestAmbasMitades cubre el criterio 4: si llegan las dos, solo una queda en
// uso y el segundo Enviar la reutiliza sin correr otra carrera.
func TestAmbasMitades(t *testing.T) {
	srv := nuevoServidor("yo")
	peer := nuevoPeerFalso(t)
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	primero := protocolo.QueueUpload{Fichero: "uno"}
	errCh := make(chan error, 1)
	go func() { errCh <- rd.Enviar(ctx, "bob", primero) }()

	token := tokenDeConnect(t, srv, "bob")
	srv.inyectar(protocolo.GetPeerAddressRecibido{Usuario: "bob", IP: ip4(127, 0, 0, 1), Puerto: peer.puerto()})

	conn := peer.aceptar(t)
	defer conn.Close()
	leerInit(t, conn)
	if got := leerPeer(t, conn); !reflect.DeepEqual(got, primero) {
		t.Fatalf("primer mensaje = %#v", got)
	}
	if err := <-errCh; err != nil {
		t.Fatalf("primer Enviar: %v", err)
	}

	// La indirecta llega después: como ya hay P, se cierra.
	otra := dialEscucha(t, rd)
	escribir(t, otra, protocolo.PierceFireWall{Token: token})
	otra.SetReadDeadline(time.Now().Add(time.Second))
	if _, err := otra.Read(make([]byte, 1)); err == nil {
		t.Fatal("la conexión indirecta sobrante no se cerró")
	}
	otra.Close()

	// El segundo Enviar reutiliza la que quedó, sin otro ConnectToPeer.
	segundo := protocolo.QueueUpload{Fichero: "dos"}
	if err := rd.Enviar(ctx, "bob", segundo); err != nil {
		t.Fatalf("segundo Enviar: %v", err)
	}
	if got := leerPeer(t, conn); !reflect.DeepEqual(got, segundo) {
		t.Fatalf("segundo mensaje = %#v", got)
	}
	if n := srv.contar(func(m protocolo.Mensaje) bool {
		v, ok := esDe[protocolo.ConnectToPeer](m)
		return ok && v.Usuario == "bob"
	}); n != 1 {
		t.Fatalf("ConnectToPeer = %d, se esperaba 1", n)
	}
}

// TestFallaDirectaEsperaIndirecta cubre el criterio 5: con la directa fallida
// (usuario desconectado), el intento falla a EsperaIndirecta.
func TestFallaDirectaEsperaIndirecta(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.EsperaIndirecta = 200 * time.Millisecond
	o.Presupuesto = 800 * time.Millisecond
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	errCh := make(chan error, 1)
	inicio := time.Now()
	go func() { errCh <- rd.Enviar(ctx, "bob", protocolo.QueueUpload{}) }()
	tokenDeConnect(t, srv, "bob")
	srv.inyectar(protocolo.GetPeerAddressRecibido{Usuario: "bob"})

	select {
	case err := <-errCh:
		if !errors.Is(err, red.ErrInalcanzable) {
			t.Fatalf("err = %v, se esperaba ErrInalcanzable", err)
		}
		if d := time.Since(inicio); d < 150*time.Millisecond || d > 600*time.Millisecond {
			t.Fatalf("falló a los %s, se esperaba cerca de EsperaIndirecta", d)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("Enviar no falló")
	}
}

// TestUsuarioDesconectado: si el servidor no da dirección, la fase pasa a
// desconectado mientras dura el intento y el error cumple ErrDesconectado.
func TestUsuarioDesconectado(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.EsperaIndirecta = 400 * time.Millisecond
	o.Presupuesto = 800 * time.Millisecond
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	if fase := rd.FaseConexion("bob"); fase != red.FaseNinguna {
		t.Fatalf("fase sin intento = %q, se esperaba vacía", fase)
	}
	errCh := make(chan error, 1)
	go func() { errCh <- rd.Enviar(ctx, "bob", protocolo.QueueUpload{}) }()
	tokenDeConnect(t, srv, "bob")
	if fase := rd.FaseConexion("bob"); fase != red.FaseDirecta {
		t.Fatalf("fase al empezar = %q, se esperaba %q", fase, red.FaseDirecta)
	}
	srv.inyectar(protocolo.GetPeerAddressRecibido{Usuario: "bob"})
	esperarFase(t, rd, "bob", red.FaseDesconectado)

	select {
	case err := <-errCh:
		if !errors.Is(err, red.ErrInalcanzable) || !errors.Is(err, red.ErrDesconectado) {
			t.Fatalf("err = %v, se esperaba ErrInalcanzable y ErrDesconectado", err)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("Enviar no falló")
	}
}

// TestFaseIndirectaTrasFallarLaDirecta: con la dirección conocida pero el
// marcado rechazado, la fase pasa de directa a indirecta.
func TestFaseIndirectaTrasFallarLaDirecta(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.EsperaIndirecta = 600 * time.Millisecond
	o.Presupuesto = 900 * time.Millisecond
	o.Marcar = func(context.Context, string) (net.Conn, error) { return nil, errors.New("conexión rechazada") }
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	errCh := make(chan error, 1)
	go func() { errCh <- rd.Enviar(ctx, "bob", protocolo.QueueUpload{}) }()
	tokenDeConnect(t, srv, "bob")
	if fase := rd.FaseConexion("bob"); fase != red.FaseDirecta {
		t.Fatalf("fase al empezar = %q, se esperaba %q", fase, red.FaseDirecta)
	}
	srv.inyectar(protocolo.GetPeerAddressRecibido{Usuario: "bob", IP: ip4(127, 0, 0, 1), Puerto: 1})
	esperarFase(t, rd, "bob", red.FaseIndirecta)
	if err := <-errCh; !errors.Is(err, red.ErrInalcanzable) || errors.Is(err, red.ErrDesconectado) {
		t.Fatalf("err = %v, se esperaba ErrInalcanzable sin ErrDesconectado", err)
	}
}

// TestEnfriamientoConservaDesconectado: el segundo Enviar, dentro del
// enfriamiento, sigue diciendo que el usuario está desconectado.
func TestEnfriamientoConservaDesconectado(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.EsperaIndirecta = 100 * time.Millisecond
	o.Enfriamiento = 5 * time.Second
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	errCh := make(chan error, 1)
	go func() { errCh <- rd.Enviar(ctx, "bob", protocolo.QueueUpload{}) }()
	tokenDeConnect(t, srv, "bob")
	srv.inyectar(protocolo.GetPeerAddressRecibido{Usuario: "bob"})
	if err := <-errCh; !errors.Is(err, red.ErrDesconectado) {
		t.Fatalf("primer Enviar = %v, se esperaba ErrDesconectado", err)
	}
	if err := rd.Enviar(ctx, "bob", protocolo.QueueUpload{}); !errors.Is(err, red.ErrDesconectado) || !errors.Is(err, red.ErrInalcanzable) {
		t.Fatalf("segundo Enviar = %v, se esperaba ErrDesconectado e ErrInalcanzable", err)
	}
}

// esperarFase repite la consulta hasta que la fase es la esperada.
func esperarFase(t *testing.T, rd *red.Red, usuario string, esperada red.FaseConexion) {
	t.Helper()
	limite := time.Now().Add(2 * time.Second)
	for rd.FaseConexion(usuario) != esperada {
		if time.Now().After(limite) {
			t.Fatalf("la fase nunca llegó a %q (es %q)", esperada, rd.FaseConexion(usuario))
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// TestNadaRespondeYEnfriamiento cubre el criterio 5: sin respuesta falla a
// Presupuesto, el siguiente intento falla al momento y tras enfriar se reintenta.
func TestNadaRespondeYEnfriamiento(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.Presupuesto = 250 * time.Millisecond
	o.Enfriamiento = 250 * time.Millisecond
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	if err := rd.Enviar(ctx, "bob", protocolo.QueueUpload{}); !errors.Is(err, red.ErrInalcanzable) {
		t.Fatalf("primer Enviar = %v, se esperaba ErrInalcanzable", err)
	}
	n1 := srv.contar(func(m protocolo.Mensaje) bool {
		v, ok := esDe[protocolo.ConnectToPeer](m)
		return ok && v.Usuario == "bob"
	})

	if err := rd.Enviar(ctx, "bob", protocolo.QueueUpload{}); !errors.Is(err, red.ErrInalcanzable) {
		t.Fatalf("Enviar en enfriamiento = %v, se esperaba ErrInalcanzable", err)
	}
	if n2 := srv.contar(func(m protocolo.Mensaje) bool {
		v, ok := esDe[protocolo.ConnectToPeer](m)
		return ok && v.Usuario == "bob"
	}); n2 != n1 {
		t.Fatalf("en enfriamiento se envió otro ConnectToPeer (%d → %d)", n1, n2)
	}

	time.Sleep(o.Enfriamiento + 100*time.Millisecond)
	fin := make(chan struct{})
	go func() {
		_ = rd.Enviar(ctx, "bob", protocolo.QueueUpload{})
		close(fin)
	}()
	esperarEnviado(t, srv, "nuevo ConnectToPeer", func(m protocolo.Mensaje) bool {
		v, ok := esDe[protocolo.ConnectToPeer](m)
		return ok && v.Usuario == "bob"
	})
	cancel()
	<-fin
}

// TestCantConnectConDirectaFallida cubre el criterio 6: el aviso del servidor
// adelanta el fallo.
func TestCantConnectConDirectaFallida(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.EsperaIndirecta = 600 * time.Millisecond
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	errCh := make(chan error, 1)
	inicio := time.Now()
	go func() { errCh <- rd.Enviar(ctx, "bob", protocolo.QueueUpload{}) }()
	token := tokenDeConnect(t, srv, "bob")
	srv.inyectar(protocolo.GetPeerAddressRecibido{Usuario: "bob"})
	srv.inyectar(protocolo.CantConnectToPeerRecibido{Token: token})

	select {
	case err := <-errCh:
		if !errors.Is(err, red.ErrInalcanzable) {
			t.Fatalf("err = %v, se esperaba ErrInalcanzable", err)
		}
		if d := time.Since(inicio); d > 400*time.Millisecond {
			t.Fatalf("falló a los %s, se esperaba antes de EsperaIndirecta", d)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("Enviar no falló")
	}
}

// TestUnSoloConnectToPeer cubre el criterio 7: dos Enviar simultáneos corren
// una sola carrera.
func TestUnSoloConnectToPeer(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.Presupuesto = 250 * time.Millisecond
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	errCh := make(chan error, 2)
	go func() { errCh <- rd.Enviar(ctx, "bob", protocolo.QueueUpload{Fichero: "a"}) }()
	go func() { errCh <- rd.Enviar(ctx, "bob", protocolo.QueueUpload{Fichero: "b"}) }()
	for i := 0; i < 2; i++ {
		if err := <-errCh; !errors.Is(err, red.ErrInalcanzable) {
			t.Fatalf("Enviar = %v, se esperaba ErrInalcanzable", err)
		}
	}
	if n := srv.contar(func(m protocolo.Mensaje) bool {
		v, ok := esDe[protocolo.ConnectToPeer](m)
		return ok && v.Usuario == "bob"
	}); n != 1 {
		t.Fatalf("ConnectToPeer = %d, se esperaba 1", n)
	}
}

// TestConnectToPeerTipoPYD cubre el criterio 12.
func TestConnectToPeerTipoPYD(t *testing.T) {
	srv := nuevoServidor("yo")
	peer := nuevoPeerFalso(t)
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	ch, baja := rd.Suscribir(protocolo.PeerUploadFailed)
	defer baja()

	srv.inyectar(protocolo.ConnectToPeerRecibido{
		Usuario: "bob", Tipo: protocolo.TipoPeer, IP: ip4(127, 0, 0, 1), Puerto: peer.puerto(), Token: 8,
	})
	conn := peer.aceptar(t)
	defer conn.Close()
	pierce := leerInit(t, conn).(protocolo.PierceFireWall)
	if pierce.Token != 8 {
		t.Fatalf("PierceFireWall = %d, se esperaba 8", pierce.Token)
	}
	escribir(t, conn, protocolo.UploadFailed{Fichero: "z"})
	select {
	case got := <-ch:
		if got.Usuario != "bob" {
			t.Fatalf("Usuario = %q, se esperaba bob", got.Usuario)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("no llegó el mensaje del peer P")
	}

	// Tipo D: no se marca.
	srv.inyectar(protocolo.ConnectToPeerRecibido{
		Usuario: "carol", Tipo: protocolo.TipoDistribuida, IP: ip4(127, 0, 0, 1), Puerto: peer.puerto(), Token: 9,
	})
	if peer.esperarConexion(200 * time.Millisecond) {
		t.Fatal("con tipo D no se debía marcar")
	}
}

// TestPropias cubre el criterio 13.
func TestPropias(t *testing.T) {
	srv := nuevoServidor("yo")
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	chSubida, bajaSubida := rd.Suscribir(protocolo.PeerTransferRequest)
	defer bajaSubida()
	chQueue, _ := rd.Suscribir(protocolo.PeerQueueUpload)

	conn := dialEscucha(t, rd)
	defer conn.Close()
	escribir(t, conn, protocolo.PeerInit{Usuario: "bob", Tipo: protocolo.TipoPeer})

	escribir(t, conn, protocolo.QueueUpload{Fichero: "@@x\\a.flac"})
	if got := leerPeer(t, conn); !reflect.DeepEqual(got, protocolo.UploadDenied{
		Fichero: "@@x\\a.flac", Motivo: protocolo.MotivoFileNotShared,
	}) {
		t.Fatalf("QueueUpload → %#v", got)
	}

	escribir(t, conn, protocolo.UserInfoRequest{})
	if got := leerPeer(t, conn); !reflect.DeepEqual(got, protocolo.UserInfoResponse{}) {
		t.Fatalf("UserInfoRequest → %#v", got)
	}

	escribir(t, conn, protocolo.TransferRequest{Direccion: protocolo.DireccionBajada, Token: 5, Fichero: "@@x\\a.flac"})
	if got := leerPeer(t, conn); !reflect.DeepEqual(got, protocolo.TransferResponse{
		Token: 5, Permitido: false, Tamano: -1, Motivo: protocolo.MotivoFileNotShared,
	}) {
		t.Fatalf("TransferRequest de bajada → %#v", got)
	}

	subida := protocolo.TransferRequest{Direccion: protocolo.DireccionSubida, Token: 6, Fichero: "@@x\\a.flac", Tamano: 20}
	escribir(t, conn, subida)
	select {
	case got := <-chSubida:
		if !reflect.DeepEqual(got.Mensaje, subida) {
			t.Fatalf("subida repartida = %#v, se esperaba %#v", got.Mensaje, subida)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("una TransferRequest de subida no se repartió")
	}

	select {
	case got := <-chQueue:
		t.Fatalf("QueueUpload llegó a los suscriptores: %#v", got)
	case <-time.After(100 * time.Millisecond):
	}
}

// TestSaludoLimites cubre el criterio 14.
func TestSaludoLimites(t *testing.T) {
	t.Run("silencio", func(t *testing.T) {
		srv := nuevoServidor("yo")
		rd := red.Nueva(opcionesPrueba(t, srv))
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		if _, err := rd.Arrancar(ctx); err != nil {
			t.Fatalf("Arrancar: %v", err)
		}
		defer rd.Cerrar()

		conn := dialEscucha(t, rd)
		defer conn.Close()
		conn.SetReadDeadline(time.Now().Add(2 * time.Second))
		if _, err := conn.Read(make([]byte, 1)); err == nil {
			t.Fatal("la conexión sin init no se cerró")
		}
	})

	t.Run("initGrande", func(t *testing.T) {
		srv := nuevoServidor("yo")
		rd := red.Nueva(opcionesPrueba(t, srv))
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		if _, err := rd.Arrancar(ctx); err != nil {
			t.Fatalf("Arrancar: %v", err)
		}
		defer rd.Cerrar()

		conn := dialEscucha(t, rd)
		defer conn.Close()
		cabecera := make([]byte, 4)
		binary.LittleEndian.PutUint32(cabecera, 5000)
		conn.SetWriteDeadline(time.Now().Add(time.Second))
		conn.Write(append(cabecera, make([]byte, 5000)...))
		conn.SetReadDeadline(time.Now().Add(2 * time.Second))
		if _, err := conn.Read(make([]byte, 1)); err == nil {
			t.Fatal("un init de más de 4 KiB no se cerró")
		}
	})

	t.Run("porIP", func(t *testing.T) {
		srv := nuevoServidor("yo")
		o := opcionesPrueba(t, srv)
		o.MaxSaludosPorIP = 2
		o.TiempoSaludo = time.Second
		newaPorIP(t, srv, o)
	})
}

// newaPorIP monta la red con la configuración dada y prueba el cupo por IP.
func newaPorIP(t *testing.T, srv *servidorFalso, o red.Opciones) {
	t.Helper()
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	t.Cleanup(rd.Cerrar)

	c1 := dialEscucha(t, rd)
	c2 := dialEscucha(t, rd)
	defer c1.Close()
	defer c2.Close()
	c3 := dialEscucha(t, rd)
	defer c3.Close()
	c3.SetReadDeadline(time.Now().Add(500 * time.Millisecond))
	if _, err := c3.Read(make([]byte, 1)); err == nil {
		t.Fatal("el tercer saludo de la misma IP no se cerró")
	}
}

// TestInundacion cubre el criterio 15.
func TestInundacion(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.MaxMensajesSeg = 4
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	conn := dialEscucha(t, rd)
	defer conn.Close()
	escribir(t, conn, protocolo.PeerInit{Usuario: "bob", Tipo: protocolo.TipoPeer})

	conn.SetWriteDeadline(time.Now().Add(time.Second))
	for i := 0; i < 10; i++ {
		conn.Write(protocolo.PlaceInQueueRequest{Fichero: "x"}.Trama())
	}
	conn.SetReadDeadline(time.Now().Add(2 * time.Second))
	if _, err := conn.Read(make([]byte, 1)); err == nil {
		t.Fatal("la conexión que inunda no se cerró")
	}
}

// TestInactividad cubre el criterio 16.
func TestInactividad(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.Inactividad = 300 * time.Millisecond
	o.Presupuesto = 200 * time.Millisecond
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	conn := dialEscucha(t, rd)
	defer conn.Close()
	escribir(t, conn, protocolo.PeerInit{Usuario: "bob", Tipo: protocolo.TipoPeer})

	conn.SetReadDeadline(time.Now().Add(2 * time.Second))
	if _, err := conn.Read(make([]byte, 1)); err == nil {
		t.Fatal("la P inactiva no se cerró")
	}

	fin := make(chan struct{})
	go func() {
		_ = rd.Enviar(ctx, "bob", protocolo.QueueUpload{})
		close(fin)
	}()
	esperarEnviado(t, srv, "nueva carrera tras inactividad", func(m protocolo.Mensaje) bool {
		v, ok := esDe[protocolo.ConnectToPeer](m)
		return ok && v.Usuario == "bob"
	})
	cancel()
	<-fin
}

// TestZlibRoto cubre el criterio 17: una trama ilegible se salta y la
// siguiente llega.
func TestZlibRoto(t *testing.T) {
	srv := nuevoServidor("yo")
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	ch, baja := rd.Suscribir(protocolo.PeerUploadFailed)
	defer baja()

	conn := dialEscucha(t, rd)
	defer conn.Close()
	escribir(t, conn, protocolo.PeerInit{Usuario: "bob", Tipo: protocolo.TipoPeer})

	// FileSearchResponse (9) con carga que no es zlib.
	basura := []byte{0xde, 0xad, 0xbe, 0xef}
	trama := make([]byte, 8, 8+len(basura))
	binary.LittleEndian.PutUint32(trama, uint32(4+len(basura)))
	binary.LittleEndian.PutUint32(trama[4:], protocolo.PeerFileSearchResponse)
	trama = append(trama, basura...)
	conn.SetWriteDeadline(time.Now().Add(time.Second))
	conn.Write(trama)

	escribir(t, conn, protocolo.UploadFailed{Fichero: "siguiente"})
	select {
	case got := <-ch:
		if v, ok := got.Mensaje.(protocolo.UploadFailed); !ok || v.Fichero != "siguiente" {
			t.Fatalf("mensaje posterior = %#v", got.Mensaje)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("el mensaje posterior a la trama rota no llegó")
	}
}

// TestIndirectaViveTrasSaludo cubre el bloqueante: la conexión que llega por
// PierceFireWall no conserva el plazo de saludo y sigue viva después.
func TestIndirectaViveTrasSaludo(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.TiempoSaludo = 100 * time.Millisecond
	o.Presupuesto = 500 * time.Millisecond
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	primero := protocolo.QueueUpload{Fichero: "uno"}
	errCh := make(chan error, 1)
	go func() { errCh <- rd.Enviar(ctx, "bob", primero) }()
	token := tokenDeConnect(t, srv, "bob")
	srv.inyectar(protocolo.GetPeerAddressRecibido{Usuario: "bob"})

	conn := dialEscucha(t, rd)
	defer conn.Close()
	escribir(t, conn, protocolo.PierceFireWall{Token: token})
	if got := leerPeer(t, conn); !reflect.DeepEqual(got, primero) {
		t.Fatalf("primer mensaje = %#v", got)
	}
	if err := <-errCh; err != nil {
		t.Fatalf("Enviar: %v", err)
	}

	// Muy por encima de TiempoSaludo, la P indirecta tiene que seguir viva.
	time.Sleep(3 * o.TiempoSaludo)
	segundo := protocolo.QueueUpload{Fichero: "dos"}
	if err := rd.Enviar(ctx, "bob", segundo); err != nil {
		t.Fatalf("Enviar tras TiempoSaludo: %v", err)
	}
	if got := leerPeer(t, conn); !reflect.DeepEqual(got, segundo) {
		t.Fatalf("segundo mensaje = %#v, se esperaba reutilizar la P", got)
	}
	if n := srv.contar(func(m protocolo.Mensaje) bool {
		v, ok := esDe[protocolo.ConnectToPeer](m)
		return ok && v.Usuario == "bob"
	}); n != 1 {
		t.Fatalf("ConnectToPeer = %d, se esperaba 1", n)
	}
}

// TestIndirectaGanaConDirectaAMedias deja la mitad directa bloqueada en el
// saludo al peer; gana la indirecta y terminar cierra la conexión perdedora.
// Si se quita el cierre de las sobrantes en terminar, la lectura de la tubería
// no da EOF y la prueba falla.
func TestIndirectaGanaConDirectaAMedias(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.Presupuesto = 800 * time.Millisecond
	a, b := net.Pipe()
	defer b.Close()
	marcarLlamado := make(chan struct{}, 1)
	o.Marcar = func(_ context.Context, _ string) (net.Conn, error) {
		select {
		case marcarLlamado <- struct{}{}:
		default:
		}
		return a, nil
	}
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	primero := protocolo.QueueUpload{Fichero: "uno"}
	errCh := make(chan error, 1)
	go func() { errCh <- rd.Enviar(ctx, "bob", primero) }()
	token := tokenDeConnect(t, srv, "bob")
	srv.inyectar(protocolo.GetPeerAddressRecibido{Usuario: "bob", IP: ip4(127, 0, 0, 1), Puerto: 2234})
	select {
	case <-marcarLlamado:
	case <-time.After(2 * time.Second):
		t.Fatal("no se intentó el marcado directo")
	}
	time.Sleep(50 * time.Millisecond) // la directa se queda bloqueada en el PeerInit

	conn := dialEscucha(t, rd)
	defer conn.Close()
	escribir(t, conn, protocolo.PierceFireWall{Token: token})
	if got := leerPeer(t, conn); !reflect.DeepEqual(got, primero) {
		t.Fatalf("mensaje = %#v", got)
	}
	if err := <-errCh; err != nil {
		t.Fatalf("Enviar: %v", err)
	}

	b.SetReadDeadline(time.Now().Add(time.Second))
	if _, err := b.Read(make([]byte, 1)); !errors.Is(err, io.EOF) {
		t.Fatalf("la directa perdedora no se cerró: %v", err)
	}
}

// TestDirectaGanaYPerdedoraSeCierra: cuando gana la directa, la indirecta
// sobrante se cierra y la P directa se reutiliza.
func TestDirectaGanaYPerdedoraSeCierra(t *testing.T) {
	srv := nuevoServidor("yo")
	peer := nuevoPeerFalso(t)
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	primero := protocolo.QueueUpload{Fichero: "uno"}
	errCh := make(chan error, 1)
	go func() { errCh <- rd.Enviar(ctx, "bob", primero) }()
	token := tokenDeConnect(t, srv, "bob")
	srv.inyectar(protocolo.GetPeerAddressRecibido{Usuario: "bob", IP: ip4(127, 0, 0, 1), Puerto: peer.puerto()})

	conn := peer.aceptar(t)
	defer conn.Close()
	leerInit(t, conn)
	if got := leerPeer(t, conn); !reflect.DeepEqual(got, primero) {
		t.Fatalf("mensaje = %#v", got)
	}
	if err := <-errCh; err != nil {
		t.Fatalf("Enviar: %v", err)
	}

	perdedora := dialEscucha(t, rd)
	defer perdedora.Close()
	escribir(t, perdedora, protocolo.PierceFireWall{Token: token})
	perdedora.SetReadDeadline(time.Now().Add(time.Second))
	if _, err := perdedora.Read(make([]byte, 1)); err == nil {
		t.Fatal("la indirecta perdedora no se cerró")
	}

	segundo := protocolo.QueueUpload{Fichero: "dos"}
	if err := rd.Enviar(ctx, "bob", segundo); err != nil {
		t.Fatalf("segundo Enviar: %v", err)
	}
	if got := leerPeer(t, conn); !reflect.DeepEqual(got, segundo) {
		t.Fatalf("segundo mensaje = %#v", got)
	}
}

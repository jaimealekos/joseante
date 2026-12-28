package red_test

import (
	"context"
	"errors"
	"io"
	"testing"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
	"joseante/slskpuente/soulseek/red"
)

// TestFicheroEntrante cubre el criterio 9: una F por la escucha llega a su
// espera con los bytes pegados al token por delante; sin espera, se cierra.
func TestFicheroEntrante(t *testing.T) {
	srv := nuevoServidor("yo")
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	ch, baja, err := rd.EsperarFichero("bob", 5)
	if err != nil {
		t.Fatalf("EsperarFichero: %v", err)
	}
	defer baja()

	conn := dialEscucha(t, rd)
	defer conn.Close()
	escribir(t, conn, protocolo.PeerInit{Usuario: "bob", Tipo: protocolo.TipoFichero})
	conn.SetWriteDeadline(time.Now().Add(time.Second))
	conn.Write(protocolo.CodificarInicioFichero(5))
	conn.Write([]byte{0xaa, 0xbb})

	select {
	case cf := <-ch:
		if cf.Usuario != "bob" || cf.Token != 5 {
			t.Fatalf("ConexionFichero = %#v", cf)
		}
		leido := make([]byte, 2)
		if _, err := io.ReadFull(cf.Conn, leido); err != nil {
			t.Fatalf("leer bytes sobrantes: %v", err)
		}
		if leido[0] != 0xaa || leido[1] != 0xbb {
			t.Fatalf("bytes = % x, se esperaba aa bb", leido)
		}
		cf.Conn.Close()
	case <-time.After(2 * time.Second):
		t.Fatal("no llegó la conexión de fichero")
	}

	// Sin espera para el token, la F se cierra.
	conn2 := dialEscucha(t, rd)
	defer conn2.Close()
	escribir(t, conn2, protocolo.PeerInit{Usuario: "bob", Tipo: protocolo.TipoFichero})
	conn2.Write(protocolo.CodificarInicioFichero(6))
	conn2.SetReadDeadline(time.Now().Add(time.Second))
	if _, err := conn2.Read(make([]byte, 1)); err == nil {
		t.Fatal("una F sin espera no se cerró")
	}
}

// TestEsperaFicheroLimites cubre el criterio 10: repetida, caducada y
// cancelada.
func TestEsperaFicheroLimites(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.EsperaFichero = 150 * time.Millisecond
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	if _, _, err := rd.EsperarFichero("bob", 5); err != nil {
		t.Fatalf("primera espera: %v", err)
	}
	if _, _, err := rd.EsperarFichero("bob", 5); !errors.Is(err, red.ErrEsperaRepetida) {
		t.Fatalf("segunda espera = %v, se esperaba ErrEsperaRepetida", err)
	}

	// Caducada: la F con ese token se cierra y el canal no recibe nada.
	chCad, _, _ := rd.EsperarFichero("bob", 7)
	time.Sleep(250 * time.Millisecond)
	conn := dialEscucha(t, rd)
	defer conn.Close()
	escribir(t, conn, protocolo.PeerInit{Usuario: "bob", Tipo: protocolo.TipoFichero})
	conn.Write(protocolo.CodificarInicioFichero(7))
	conn.SetReadDeadline(time.Now().Add(time.Second))
	if _, err := conn.Read(make([]byte, 1)); err == nil {
		t.Fatal("la F de una espera caducada no se cerró")
	}
	select {
	case cf := <-chCad:
		cf.Conn.Close()
		t.Fatal("una espera caducada recibió conexión")
	default:
	}

	// Cancelada: igualmente se cierra.
	chCan, cancelar, _ := rd.EsperarFichero("bob", 8)
	cancelar()
	conn2 := dialEscucha(t, rd)
	defer conn2.Close()
	escribir(t, conn2, protocolo.PeerInit{Usuario: "bob", Tipo: protocolo.TipoFichero})
	conn2.Write(protocolo.CodificarInicioFichero(8))
	conn2.SetReadDeadline(time.Now().Add(time.Second))
	if _, err := conn2.Read(make([]byte, 1)); err == nil {
		t.Fatal("la F de una espera cancelada no se cerró")
	}
	select {
	case cf := <-chCan:
		cf.Conn.Close()
		t.Fatal("una espera cancelada recibió conexión")
	default:
	}
}

// TestConnectToPeerFichero cubre el criterio 11.
func TestConnectToPeerFichero(t *testing.T) {
	srv := nuevoServidor("yo")
	peer := nuevoPeerFalso(t)
	rd := red.Nueva(opcionesPrueba(t, srv))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	ch, baja, err := rd.EsperarFichero("bob", 9)
	if err != nil {
		t.Fatalf("EsperarFichero: %v", err)
	}
	defer baja()

	srv.inyectar(protocolo.ConnectToPeerRecibido{
		Usuario: "bob", Tipo: protocolo.TipoFichero, IP: ip4(127, 0, 0, 1), Puerto: peer.puerto(), Token: 7,
	})
	conn := peer.aceptar(t)
	defer conn.Close()
	pierce := leerInit(t, conn).(protocolo.PierceFireWall)
	if pierce.Token != 7 {
		t.Fatalf("PierceFireWall = %d, se esperaba 7", pierce.Token)
	}
	conn.SetWriteDeadline(time.Now().Add(time.Second))
	conn.Write(protocolo.CodificarInicioFichero(9))
	conn.Write([]byte{1, 2, 3})

	select {
	case cf := <-ch:
		if cf.Token != 9 {
			t.Fatalf("Token = %d, se esperaba 9", cf.Token)
		}
		leido := make([]byte, 3)
		if _, err := io.ReadFull(cf.Conn, leido); err != nil {
			t.Fatalf("leer carga: %v", err)
		}
		cf.Conn.Close()
	case <-time.After(2 * time.Second):
		t.Fatal("no llegó la conexión F por ConnectToPeer")
	}

	// Puerto cerrado: el servidor recibe CantConnectToPeer.
	cerrado := puertoLibre(t)
	srv.inyectar(protocolo.ConnectToPeerRecibido{
		Usuario: "bob", Tipo: protocolo.TipoFichero, IP: ip4(127, 0, 0, 1), Puerto: uint32(cerrado), Token: 11,
	})
	m := esperarEnviado(t, srv, "CantConnectToPeer", func(m protocolo.Mensaje) bool {
		v, ok := esDe[protocolo.CantConnectToPeer](m)
		return ok && v.Token == 11
	})
	if v := m.(protocolo.CantConnectToPeer); v.Usuario != "bob" {
		t.Fatalf("CantConnectToPeer.Usuario = %q", v.Usuario)
	}
}

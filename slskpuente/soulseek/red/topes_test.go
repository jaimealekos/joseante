package red_test

import (
	"context"
	"encoding/binary"
	"errors"
	"net"
	"sync/atomic"
	"testing"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
	"joseante/slskpuente/soulseek/red"
)

// TestConnectToPeerSaturado: sin cupo se contesta CantConnectToPeer al momento,
// sin cola, y el cupo se recupera al acabar la que lo ocupaba.
func TestConnectToPeerSaturado(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.MaxConnectToPeer = 1
	liberar := make(chan struct{})
	var marcados atomic.Int32
	o.Marcar = func(ctx context.Context, _ string) (net.Conn, error) {
		marcados.Add(1)
		select {
		case <-liberar:
		case <-ctx.Done():
		}
		return nil, errors.New("conexión rechazada")
	}
	o.TiempoMarcado = 10 * time.Second
	rd := red.Nueva(o)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if _, err := rd.Arrancar(ctx); err != nil {
		t.Fatalf("Arrancar: %v", err)
	}
	defer rd.Cerrar()

	peticion := func(token uint32) protocolo.ConnectToPeerRecibido {
		return protocolo.ConnectToPeerRecibido{Usuario: "bob", Tipo: protocolo.TipoPeer, IP: ip4(127, 0, 0, 1), Puerto: 1, Token: token}
	}
	srv.inyectar(peticion(1))
	esperarCondicion(t, "el primer marcado", func() bool { return marcados.Load() == 1 })

	srv.inyectar(peticion(2))
	esperarEnviado(t, srv, "CantConnectToPeer del token 2", func(m protocolo.Mensaje) bool {
		v, ok := esDe[protocolo.CantConnectToPeer](m)
		return ok && v.Token == 2
	})
	if n := marcados.Load(); n != 1 {
		t.Fatalf("marcados = %d, la segunda no debía marcar", n)
	}

	close(liberar)
	esperarCondicion(t, "se recupera el cupo", func() bool {
		srv.inyectar(peticion(3))
		time.Sleep(10 * time.Millisecond)
		return marcados.Load() >= 2
	})
}

// TestIlegiblesCierranLaConexion: pasado MaxIlegibles se cierra, muy por debajo
// de la inundación por segundo.
func TestIlegiblesCierranLaConexion(t *testing.T) {
	srv := nuevoServidor("yo")
	o := opcionesPrueba(t, srv)
	o.MaxIlegibles = 3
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
	basura := []byte{0xde, 0xad, 0xbe, 0xef}
	trama := make([]byte, 8, 8+len(basura))
	binary.LittleEndian.PutUint32(trama, uint32(4+len(basura)))
	binary.LittleEndian.PutUint32(trama[4:], protocolo.PeerFileSearchResponse)
	trama = append(trama, basura...)
	conn.SetWriteDeadline(time.Now().Add(time.Second))
	for range o.MaxIlegibles + 1 {
		if _, err := conn.Write(trama); err != nil {
			t.Fatalf("Write: %v", err)
		}
	}
	conn.SetReadDeadline(time.Now().Add(time.Second))
	if _, err := conn.Read(make([]byte, 1)); err == nil || esVencimiento(err) {
		t.Fatalf("la conexión sigue abierta: %v", err)
	}
}

// TestFicheroDeOtroUsuario: una F con un token ajeno se cierra y la espera del
// dueño sigue viva.
func TestFicheroDeOtroUsuario(t *testing.T) {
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

	ajena := dialEscucha(t, rd)
	defer ajena.Close()
	escribir(t, ajena, protocolo.PeerInit{Usuario: "eve", Tipo: protocolo.TipoFichero})
	ajena.SetWriteDeadline(time.Now().Add(time.Second))
	ajena.Write(protocolo.CodificarInicioFichero(5))
	ajena.SetReadDeadline(time.Now().Add(time.Second))
	if _, err := ajena.Read(make([]byte, 1)); err == nil || esVencimiento(err) {
		t.Fatalf("la F ajena no se cerró: %v", err)
	}
	select {
	case cf := <-ch:
		cf.Conn.Close()
		t.Fatal("la F ajena llegó a la espera")
	default:
	}

	buena := dialEscucha(t, rd)
	defer buena.Close()
	escribir(t, buena, protocolo.PeerInit{Usuario: "bob", Tipo: protocolo.TipoFichero})
	buena.SetWriteDeadline(time.Now().Add(time.Second))
	buena.Write(protocolo.CodificarInicioFichero(5))
	select {
	case cf := <-ch:
		cf.Conn.Close()
		if cf.Usuario != "bob" {
			t.Fatalf("ConexionFichero = %#v", cf)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("la F del dueño no llegó: la ajena tumbó la espera")
	}
}

// esVencimiento dice si un error de lectura es el plazo, no un cierre.
func esVencimiento(err error) bool {
	var ne net.Error
	return errors.As(err, &ne) && ne.Timeout()
}

// esperarCondicion sondea cond hasta dos segundos.
func esperarCondicion(t *testing.T, desc string, cond func() bool) {
	t.Helper()
	limite := time.Now().Add(2 * time.Second)
	for time.Now().Before(limite) {
		if cond() {
			return
		}
		time.Sleep(5 * time.Millisecond)
	}
	t.Fatalf("no ocurrió: %s", desc)
}

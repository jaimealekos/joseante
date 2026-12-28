package descargas

import (
	"context"
	"errors"
	"testing"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
)

type resultadoCarpeta struct {
	carpetas []protocolo.Carpeta
	err      error
}

// pedirCarpeta lanza FolderContents y devuelve el request que mandó la red.
func pedirCarpeta(t *testing.T, g *Gestor, rf *redFalsa, usuario, carpeta string) (protocolo.FolderContentsRequest, chan resultadoCarpeta) {
	t.Helper()
	ch := make(chan resultadoCarpeta, 1)
	go func() {
		cs, err := g.FolderContents(context.Background(), usuario, carpeta)
		ch <- resultadoCarpeta{carpetas: cs, err: err}
	}()
	e := rf.esperarEnvio(t, func(e envio) bool {
		_, ok := e.mensaje.(protocolo.FolderContentsRequest)
		return ok
	})
	return e.mensaje.(protocolo.FolderContentsRequest), ch
}

func TestFolderContentsRespuestaConToken(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{EsperaCarpeta: time.Second})
	carpeta := `music\disco`
	req, ch := pedirCarpeta(t, g, rf, "ana", carpeta)
	if req.Carpeta != carpeta {
		t.Fatalf("carpeta = %q, quería %q", req.Carpeta, carpeta)
	}
	esperadas := []protocolo.Carpeta{
		{Nombre: carpeta, Ficheros: []protocolo.Fichero{{Ruta: "a.flac", Tamano: 10}}},
	}
	rf.enviarPeer("ana", protocolo.FolderContentsResponse{
		Token: req.Token, Carpeta: carpeta, Carpetas: esperadas,
	})
	select {
	case r := <-ch:
		if r.err != nil {
			t.Fatalf("FolderContents: %v", r.err)
		}
		if len(r.carpetas) != 1 || r.carpetas[0].Nombre != carpeta {
			t.Fatalf("carpetas = %+v", r.carpetas)
		}
		if len(r.carpetas[0].Ficheros) != 1 || r.carpetas[0].Ficheros[0].Ruta != "a.flac" {
			t.Fatalf("ficheros = %+v", r.carpetas[0].Ficheros)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("timeout esperando la respuesta")
	}
}

func TestFolderContentsRespondeConTokenCero(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{EsperaCarpeta: time.Second})
	carpeta := `music\disco`
	_, ch := pedirCarpeta(t, g, rf, "ana", carpeta)
	esperadas := []protocolo.Carpeta{{Nombre: carpeta}}
	rf.enviarPeer("ana", protocolo.FolderContentsResponse{
		Token: 0, Carpeta: carpeta, Carpetas: esperadas,
	})
	select {
	case r := <-ch:
		if r.err != nil {
			t.Fatalf("FolderContents: %v", r.err)
		}
		if len(r.carpetas) != 1 || r.carpetas[0].Nombre != carpeta {
			t.Fatalf("carpetas = %+v", r.carpetas)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("timeout esperando la respuesta")
	}
}

func TestFolderContentsSinRespuesta(t *testing.T) {
	g, _ := nuevoGestor(t, Opciones{EsperaCarpeta: 30 * time.Millisecond})
	_, err := g.FolderContents(context.Background(), "ana", `music\disco`)
	if !errors.Is(err, ErrSinRespuesta) {
		t.Fatalf("error = %v, quería ErrSinRespuesta", err)
	}
}

func TestFolderContentsIgnoraOtraCarpeta(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{EsperaCarpeta: 80 * time.Millisecond})
	carpeta := `music\disco`
	_, ch := pedirCarpeta(t, g, rf, "ana", carpeta)
	rf.enviarPeer("ana", protocolo.FolderContentsResponse{Token: 0, Carpeta: `music\otra`, Carpetas: []protocolo.Carpeta{{Nombre: `music\otra`}}})
	select {
	case r := <-ch:
		if !errors.Is(r.err, ErrSinRespuesta) {
			t.Fatalf("error = %v, quería ErrSinRespuesta", r.err)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("timeout")
	}
}

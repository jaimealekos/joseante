package descargas

import (
	"bytes"
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"joseante/slskpuente/soulseek/protocolo"
)

// espacioFijo es un disco con esos bytes libres.
func espacioFijo(libre uint64) func(string) (uint64, error) {
	return func(string) (uint64, error) { return libre, nil }
}

func TestOfertaSobreElTopeSeRechaza(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{MaxTamanoFichero: 100})
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), -1)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	rf.enviarPeer("ana", protocolo.TransferRequest{Direccion: protocolo.DireccionSubida, Token: 5, Fichero: ruta, Tamano: 101})
	rf.esperarEnvio(t, func(e envio) bool {
		tr, ok := e.mensaje.(protocolo.TransferResponse)
		return ok && tr.Token == 5 && !tr.Permitido
	})
	<-d.Hecho()
	if e := d.Estado(); e.Fase != Rechazada || e.Causa != TamanoExcesivo {
		t.Fatalf("estado = %s/%s", e.Fase, e.Causa)
	}
}

// TestSinTamanoSeCortaEnElTope: u64 > MaxInt64 se lee como -1 (desconocido); un
// par que manda sin fin se corta en el tope y no deja .part.
func TestSinTamanoSeCortaEnElTope(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{MaxTamanoFichero: 100})
	local := filepath.Join(t.TempDir(), "a.flac")
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, local, -1)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, -1)
	defer cliente.Close()
	leerDesplazamiento(t, cliente)
	go cliente.Write(bytes.Repeat([]byte{1}, 200))

	<-d.Hecho()
	if e := d.Estado(); e.Fase != Rechazada || e.Causa != TamanoExcesivo {
		t.Fatalf("estado = %s/%s", e.Fase, e.Causa)
	}
	if _, err := os.Stat(local + ".part"); !os.IsNotExist(err) {
		t.Fatal("quedó un .part")
	}
}

// TestEnElTopeSeBaja: un fichero justo en el tope es legítimo.
func TestEnElTopeSeBaja(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{MaxTamanoFichero: 100})
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 100)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 100)
	defer cliente.Close()
	leerDesplazamiento(t, cliente)
	if _, err := cliente.Write(bytes.Repeat([]byte{1}, 100)); err != nil {
		t.Fatal(err)
	}
	<-d.Hecho()
	if e := d.Estado(); e.Fase != Completa {
		t.Fatalf("estado = %s/%s: %s", e.Fase, e.Causa, e.Error)
	}
}

func TestSinEspacioFallaPorDisco(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{EspacioLibre: espacioFijo(999)})
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()
	<-d.Hecho()
	e := d.Estado()
	if e.Fase != Fallida || e.Causa != Disco || !strings.Contains(e.Error, "No hay espacio") {
		t.Fatalf("estado = %s/%s: %s", e.Fase, e.Causa, e.Error)
	}
}

// TestReanudarSoloPideElEspacioQueFalta: lo que ya hay en .part no cuenta.
func TestReanudarSoloPideElEspacioQueFalta(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{EspacioLibre: espacioFijo(400)})
	local := filepath.Join(t.TempDir(), "a.flac")
	if err := os.WriteFile(local+".part", bytes.Repeat([]byte{1}, 600), 0o644); err != nil {
		t.Fatal(err)
	}
	ruta := `music\a.flac`
	if _, err := g.Encolar(context.Background(), "ana", ruta, local, 1000); err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()
	if off := leerDesplazamiento(t, cliente); off != 600 {
		t.Fatalf("desplazamiento = %d", off)
	}
}

// TestEspacioIlegibleNoFrena: sin saber el espacio libre se sigue bajando.
func TestEspacioIlegibleNoFrena(t *testing.T) {
	medir := func(string) (uint64, error) { return 0, errors.New("sin statfs") }
	g, rf := nuevoGestor(t, Opciones{EspacioLibre: medir})
	ruta := `music\a.flac`
	if _, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000); err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()
	leerDesplazamiento(t, cliente)
}

func TestEspacioLibreReal(t *testing.T) {
	libre, err := EspacioLibre(t.TempDir())
	if err != nil || libre == 0 {
		t.Fatalf("EspacioLibre = %d, %v", libre, err)
	}
	if _, err := EspacioLibre(filepath.Join(t.TempDir(), "no-existe")); err == nil {
		t.Fatal("una carpeta inexistente debe dar error")
	}
}

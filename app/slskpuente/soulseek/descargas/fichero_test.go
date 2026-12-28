package descargas

import (
	"bytes"
	"context"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
)

// esQueueUpload filtra los envíos de QueueUpload.
func esQueueUpload(e envio) bool {
	_, ok := e.mensaje.(protocolo.QueueUpload)
	return ok
}

func TestDescargaCompleta(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{})
	dir := t.TempDir()
	local := filepath.Join(dir, "a.flac")
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, local, 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()

	if off := leerDesplazamiento(t, cliente); off != 0 {
		t.Fatalf("desplazamiento = %d, quería 0", off)
	}
	datos := bytes.Repeat([]byte{0xAB}, 1000)
	if _, err := cliente.Write(datos); err != nil {
		t.Fatalf("escribiendo: %v", err)
	}
	cliente.Close()

	<-d.Hecho()
	e := d.Estado()
	if e.Fase != Completa {
		t.Fatalf("Fase = %s, quería completa", e.Fase)
	}
	if e.Bytes != 1000 || e.Total != 1000 {
		t.Fatalf("Bytes/Total = %d/%d, quería 1000/1000", e.Bytes, e.Total)
	}
	got, err := os.ReadFile(local)
	if err != nil {
		t.Fatalf("leyendo el fichero: %v", err)
	}
	if !bytes.Equal(got, datos) {
		t.Fatalf("el fichero no coincide (%d bytes)", len(got))
	}
	if _, err := os.Stat(local + ".part"); !os.IsNotExist(err) {
		t.Fatalf("quedó un .part")
	}
}

func TestReanudacion(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{})
	dir := t.TempDir()
	local := filepath.Join(dir, "a.flac")
	ruta := `music\a.flac`
	iniciales := bytes.Repeat([]byte{0x11}, 400)
	if err := os.WriteFile(local+".part", iniciales, 0o644); err != nil {
		t.Fatal(err)
	}
	d, err := g.Encolar(context.Background(), "ana", ruta, local, 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()

	if off := leerDesplazamiento(t, cliente); off != 400 {
		t.Fatalf("desplazamiento = %d, quería 400", off)
	}
	resto := bytes.Repeat([]byte{0x22}, 600)
	if _, err := cliente.Write(resto); err != nil {
		t.Fatalf("escribiendo: %v", err)
	}
	cliente.Close()

	<-d.Hecho()
	if e := d.Estado(); e.Fase != Completa {
		t.Fatalf("Fase = %s, quería completa", e.Fase)
	}
	got, err := os.ReadFile(local)
	if err != nil {
		t.Fatal(err)
	}
	esperado := append(append([]byte{}, iniciales...), resto...)
	if !bytes.Equal(got, esperado) {
		t.Fatalf("el fichero no coincide (%d bytes)", len(got))
	}
}

func TestDesplazamientoIgnorado(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{ReintentoBase: 50 * time.Millisecond, ReintentoTope: 50 * time.Millisecond})
	dir := t.TempDir()
	local := filepath.Join(dir, "a.flac")
	ruta := `music\a.flac`
	if err := os.WriteFile(local+".part", bytes.Repeat([]byte{0x11}, 400), 0o644); err != nil {
		t.Fatal(err)
	}
	d, err := g.Encolar(context.Background(), "ana", ruta, local, 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()

	if off := leerDesplazamiento(t, cliente); off != 400 {
		t.Fatalf("desplazamiento = %d, quería 400", off)
	}
	_, _ = cliente.Write(bytes.Repeat([]byte{0x33}, 1000))

	e := esperarFase(t, d, Reintentando)
	if e.Causa != DesplazamientoIgnorado {
		t.Fatalf("Causa = %s, quería desplazamiento-ignorado", e.Causa)
	}
	if _, err := os.Stat(local + ".part"); !os.IsNotExist(err) {
		t.Fatalf(".part no borrado")
	}

	// En el siguiente intento el desplazamiento es 0.
	rf.esperarCuenta(t, 2, esQueueUpload)
	cliente2 := ofertarYConectar(t, rf, "ana", ruta, 6, 1000)
	defer cliente2.Close()
	if off := leerDesplazamiento(t, cliente2); off != 0 {
		t.Fatalf("desplazamiento en el reintento = %d, quería 0", off)
	}
}

func TestPartMayorQueTotal(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{})
	dir := t.TempDir()
	local := filepath.Join(dir, "a.flac")
	ruta := `music\a.flac`
	if err := os.WriteFile(local+".part", bytes.Repeat([]byte{0x11}, 2000), 0o644); err != nil {
		t.Fatal(err)
	}
	d, err := g.Encolar(context.Background(), "ana", ruta, local, 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()

	if off := leerDesplazamiento(t, cliente); off != 0 {
		t.Fatalf("desplazamiento = %d, quería 0", off)
	}
	datos := bytes.Repeat([]byte{0x22}, 1000)
	if _, err := cliente.Write(datos); err != nil {
		t.Fatal(err)
	}
	cliente.Close()

	<-d.Hecho()
	got, err := os.ReadFile(local)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(got, datos) {
		t.Fatalf("el fichero conserva bytes viejos (%d bytes)", len(got))
	}
}

func TestAtasco(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{Atasco: 30 * time.Millisecond, ReintentoBase: 10 * time.Second, ReintentoTope: 10 * time.Second})
	dir := t.TempDir()
	local := filepath.Join(dir, "a.flac")
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, local, 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()

	if off := leerDesplazamiento(t, cliente); off != 0 {
		t.Fatalf("desplazamiento = %d", off)
	}
	if _, err := cliente.Write(bytes.Repeat([]byte{0x44}, 10)); err != nil {
		t.Fatal(err)
	}

	e := esperarFase(t, d, Reintentando)
	if e.Causa != Atasco {
		t.Fatalf("Causa = %s, quería atasco", e.Causa)
	}
	info, err := os.Stat(local + ".part")
	if err != nil || info.Size() != 10 {
		t.Fatalf(".part = %v/%d, quería 10 bytes", err, tamaño(info))
	}
}

func TestCorto(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{ReintentoBase: 10 * time.Second, ReintentoTope: 10 * time.Second})
	dir := t.TempDir()
	local := filepath.Join(dir, "a.flac")
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, local, 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()

	if off := leerDesplazamiento(t, cliente); off != 0 {
		t.Fatalf("desplazamiento = %d", off)
	}
	if _, err := cliente.Write(bytes.Repeat([]byte{0x55}, 500)); err != nil {
		t.Fatal(err)
	}
	cliente.Close()

	e := esperarFase(t, d, Reintentando)
	if e.Causa != Corto {
		t.Fatalf("Causa = %s, quería corto", e.Causa)
	}
	info, err := os.Stat(local + ".part")
	if err != nil || info.Size() != 500 {
		t.Fatalf(".part = %v/%d, quería 500 bytes", err, tamaño(info))
	}
}

func TestSinConexionF(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{EsperaF: 30 * time.Millisecond, ReintentoBase: 10 * time.Second, ReintentoTope: 10 * time.Second})
	dir := t.TempDir()
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(dir, "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	rf.enviarPeer("ana", protocolo.TransferRequest{Direccion: protocolo.DireccionSubida, Token: 5, Fichero: ruta, Tamano: 1000})
	rf.esperarEnvio(t, func(e envio) bool {
		tr, ok := e.mensaje.(protocolo.TransferResponse)
		return ok && tr.Token == 5 && tr.Permitido
	})
	e := esperarFase(t, d, Reintentando)
	if e.Causa != SinConexionF || e.Espera != EsperaSinRespuesta {
		t.Fatalf("Causa/Espera = %s/%s, quería sin-conexion-f/sin-respuesta", e.Causa, e.Espera)
	}
	if rf.esperasPendientes() != 0 {
		t.Fatalf("la espera no se canceló: %d", rf.esperasPendientes())
	}
}

// TestCanalFCerradoDejaEsperaSinRespuesta: si la Red cierra el canal de la F
// sin entregar conexión, el detalle de espera queda en sin-respuesta.
func TestCanalFCerradoDejaEsperaSinRespuesta(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{EsperaF: 10 * time.Second, ReintentoBase: 10 * time.Second, ReintentoTope: 10 * time.Second})
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	rf.enviarPeer("ana", protocolo.TransferRequest{Direccion: protocolo.DireccionSubida, Token: 5, Fichero: ruta, Tamano: 1000})
	rf.esperarEnvio(t, func(e envio) bool {
		tr, ok := e.mensaje.(protocolo.TransferResponse)
		return ok && tr.Token == 5 && tr.Permitido
	})
	rf.muEsperas.Lock()
	close(rf.esperas[5])
	rf.muEsperas.Unlock()
	if e := esperarFase(t, d, Reintentando); e.Causa != SinConexionF || e.Espera != EsperaSinRespuesta {
		t.Fatalf("Causa/Espera = %s/%s, quería sin-conexion-f/sin-respuesta", e.Causa, e.Espera)
	}
}

func TestUploadFailedDuranteDescarga(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{ReintentoBase: 10 * time.Second, ReintentoTope: 10 * time.Second})
	dir := t.TempDir()
	local := filepath.Join(dir, "a.flac")
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, local, 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()
	if off := leerDesplazamiento(t, cliente); off != 0 {
		t.Fatalf("desplazamiento = %d", off)
	}
	esperarFase(t, d, Descargando)

	rf.enviarPeer("ana", protocolo.UploadFailed{Fichero: ruta})
	e := esperarFase(t, d, Reintentando)
	if e.Causa != SubidaFallida {
		t.Fatalf("Causa = %s, quería subida-fallida", e.Causa)
	}
	// La F tiene que quedar cerrada.
	_ = cliente.SetReadDeadline(time.Now().Add(time.Second))
	var b [1]byte
	if _, err := cliente.Read(b[:]); err == nil {
		t.Fatalf("la F seguía abierta")
	}
}

func TestCancelarDuranteDescarga(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{ReintentoBase: 10 * time.Second, ReintentoTope: 10 * time.Second})
	dir := t.TempDir()
	local := filepath.Join(dir, "a.flac")
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, local, 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	if off := leerDesplazamiento(t, cliente); off != 0 {
		t.Fatalf("desplazamiento = %d", off)
	}
	if _, err := cliente.Write(bytes.Repeat([]byte{0x66}, 10)); err != nil {
		t.Fatal(err)
	}
	esperarA(t, "10 bytes escritos", func() bool { return d.Estado().Bytes == 10 })

	d.Cancelar()
	<-d.Hecho()
	if e := d.Estado(); e.Fase != Cancelada {
		t.Fatalf("Fase = %s, quería cancelada", e.Fase)
	}
	info, err := os.Stat(local + ".part")
	if err != nil || info.Size() != 10 {
		t.Fatalf(".part = %v/%d, quería 10 bytes intactos", err, tamaño(info))
	}
	cliente.Close()

	// Un TransferRequest posterior del fichero se rechaza.
	rf.enviarPeer("ana", protocolo.TransferRequest{Direccion: protocolo.DireccionSubida, Token: 9, Fichero: ruta, Tamano: 1000})
	rf.esperarEnvio(t, func(e envio) bool {
		tr, ok := e.mensaje.(protocolo.TransferResponse)
		return ok && tr.Token == 9 && !tr.Permitido && tr.Motivo == "Cancelled"
	})
}

func TestCancelarPorContexto(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{})
	ctx, cancelar := context.WithCancel(context.Background())
	d, err := g.Encolar(ctx, "ana", `music\a.flac`, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cancelar()
	<-d.Hecho()
	if e := d.Estado(); e.Fase != Cancelada {
		t.Fatalf("Fase = %s, quería cancelada", e.Fase)
	}
}

func TestFalloDeDisco(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{})
	dir := t.TempDir()
	bloqueo := filepath.Join(dir, "no-es-directorio")
	if err := os.WriteFile(bloqueo, []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
	local := filepath.Join(bloqueo, "a.flac")
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, local, 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	<-d.Hecho()
	e := d.Estado()
	if e.Fase != Fallida || e.Causa != Disco {
		t.Fatalf("estado = %s/%s, quería fallida/disco", e.Fase, e.Causa)
	}
	if e.Error == "" {
		t.Fatalf("sin mensaje de error")
	}
}

// tamaño evita un nil deref al informar de un Stat fallido.
func tamaño(info os.FileInfo) int64 {
	if info == nil {
		return -1
	}
	return info.Size()
}

// quedaCerrada comprueba que el extremo del peer ve la F cerrada.
func quedaCerrada(t *testing.T, cliente net.Conn) {
	t.Helper()
	_ = cliente.SetReadDeadline(time.Now().Add(2 * time.Second))
	var b [1]byte
	if _, err := cliente.Read(b[:]); err == nil {
		t.Fatalf("la F seguía abierta")
	} else if ne, ok := err.(net.Error); ok && ne.Timeout() {
		t.Fatalf("la F seguía abierta: %v", err)
	}
}

func TestExcesoSinReanudarBorraPart(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{ReintentoBase: 10 * time.Second, ReintentoTope: 10 * time.Second})
	local := filepath.Join(t.TempDir(), "a.flac")
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, local, 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()
	if off := leerDesplazamiento(t, cliente); off != 0 {
		t.Fatalf("desplazamiento = %d", off)
	}
	_, _ = cliente.Write(bytes.Repeat([]byte{0x77}, 1500))

	e := esperarFase(t, d, Reintentando)
	if e.Causa != Corto {
		t.Fatalf("Causa = %s, quería corto", e.Causa)
	}
	if _, err := os.Stat(local + ".part"); !os.IsNotExist(err) {
		t.Fatalf(".part no borrado")
	}
	quedaCerrada(t, cliente)
}

func TestFCerradaEnAtasco(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{Atasco: 30 * time.Millisecond, ReintentoBase: 10 * time.Second, ReintentoTope: 10 * time.Second})
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()
	leerDesplazamiento(t, cliente)
	esperarFase(t, d, Reintentando)
	quedaCerrada(t, cliente)
}

func TestFCerradaEnErrorDeDisco(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{})
	dir := t.TempDir()
	bloqueo := filepath.Join(dir, "no-es-directorio")
	if err := os.WriteFile(bloqueo, []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(bloqueo, "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()
	<-d.Hecho()
	quedaCerrada(t, cliente)
}

func TestSondeoReanudarDetectaBytesSobrantes(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{SondeoReanudar: 500 * time.Millisecond, ReintentoBase: 10 * time.Second, ReintentoTope: 10 * time.Second})
	local := filepath.Join(t.TempDir(), "a.flac")
	ruta := `music\a.flac`
	if err := os.WriteFile(local+".part", bytes.Repeat([]byte{0x11}, 400), 0o644); err != nil {
		t.Fatal(err)
	}
	d, err := g.Encolar(context.Background(), "ana", ruta, local, 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()
	if off := leerDesplazamiento(t, cliente); off != 400 {
		t.Fatalf("desplazamiento = %d, quería 400", off)
	}
	// Los 600 bytes que faltan y uno más, dentro del plazo de sondeo.
	_, _ = cliente.Write(bytes.Repeat([]byte{0x22}, 600))
	_, _ = cliente.Write([]byte{0x33})

	e := esperarFase(t, d, Reintentando)
	if e.Causa != DesplazamientoIgnorado {
		t.Fatalf("Causa = %s, quería desplazamiento-ignorado", e.Causa)
	}
	if _, err := os.Stat(local + ".part"); !os.IsNotExist(err) {
		t.Fatalf(".part no borrado")
	}
}

func TestCancelarNoDejaTransicionesPosteriores(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{ReintentoBase: 10 * time.Second, ReintentoTope: 10 * time.Second})
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	cliente := ofertarYConectar(t, rf, "ana", ruta, 5, 1000)
	defer cliente.Close()
	leerDesplazamiento(t, cliente)
	esperarFase(t, d, Descargando)

	d.Cancelar()
	rf.enviarPeer("ana", protocolo.UploadFailed{Fichero: ruta})
	time.Sleep(50 * time.Millisecond)
	e := d.Estado()
	if e.Fase != Cancelada || e.Reintentos != 0 {
		t.Fatalf("estado = %s/%d reintentos, quería cancelada/0", e.Fase, e.Reintentos)
	}
	select {
	case <-d.Hecho():
	default:
		t.Fatalf("Hecho sin cerrar tras Cancelar")
	}
}

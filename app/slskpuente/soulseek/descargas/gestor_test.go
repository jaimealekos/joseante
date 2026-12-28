package descargas

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
	"joseante/slskpuente/soulseek/red"
)

// envio es un mensaje que el gestor mandó por la red.
type envio struct {
	usuario string
	mensaje protocolo.Mensaje
}

// redFalsa es una Red en memoria: registra lo enviado, deja inyectar mensajes
// de peer y entrega una conexión F sobre net.Pipe.
type redFalsa struct {
	mu       sync.Mutex
	enviados []envio
	fallos   int
	errFallo error
	fase     red.FaseConexion
	retener  chan struct{} // si no es nil, el QueueUpload espera a que se cierre
	subs     []chan red.MensajeDePeer

	muEsperas sync.Mutex
	esperas   map[uint32]chan red.ConexionFichero
}

func nuevaRedFalsa() *redFalsa {
	return &redFalsa{esperas: make(map[uint32]chan red.ConexionFichero)}
}

func (r *redFalsa) Enviar(_ context.Context, usuario string, m protocolo.Mensaje) error {
	r.mu.Lock()
	if _, ok := m.(protocolo.QueueUpload); ok && r.retener != nil {
		retener := r.retener
		r.mu.Unlock()
		<-retener
		r.mu.Lock()
	}
	defer r.mu.Unlock()
	if r.fallos > 0 {
		r.fallos--
		return r.errFallo
	}
	r.enviados = append(r.enviados, envio{usuario: usuario, mensaje: m})
	return nil
}

func (r *redFalsa) FaseConexion(string) red.FaseConexion {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.fase
}

func (r *redFalsa) Suscribir(_ ...uint32) (<-chan red.MensajeDePeer, func()) {
	ch := make(chan red.MensajeDePeer, 4096)
	r.mu.Lock()
	r.subs = append(r.subs, ch)
	r.mu.Unlock()
	return ch, func() {}
}

func (r *redFalsa) EsperarFichero(_ string, token uint32) (<-chan red.ConexionFichero, func(), error) {
	r.muEsperas.Lock()
	defer r.muEsperas.Unlock()
	if _, ok := r.esperas[token]; ok {
		return nil, nil, red.ErrEsperaRepetida
	}
	ch := make(chan red.ConexionFichero, 1)
	r.esperas[token] = ch
	cancelar := func() {
		r.muEsperas.Lock()
		if r.esperas[token] == ch {
			delete(r.esperas, token)
		}
		r.muEsperas.Unlock()
	}
	return ch, cancelar, nil
}

// fallar programa que los próximos Enviar den error.
func (r *redFalsa) fallar(veces int, err error) {
	r.mu.Lock()
	r.fallos = veces
	r.errFallo = err
	r.mu.Unlock()
}

// enviarPeer inyecta un mensaje de peer en todos los suscriptores.
func (r *redFalsa) enviarPeer(usuario string, m protocolo.Mensaje) {
	r.mu.Lock()
	subs := append([]chan red.MensajeDePeer(nil), r.subs...)
	r.mu.Unlock()
	for _, ch := range subs {
		ch <- red.MensajeDePeer{Usuario: usuario, Mensaje: m}
	}
}

// entregarFichero entrega una conexión F por el token esperado.
func (r *redFalsa) entregarFichero(usuario string, token uint32, conn net.Conn) {
	r.muEsperas.Lock()
	ch, ok := r.esperas[token]
	if ok {
		delete(r.esperas, token)
	}
	r.muEsperas.Unlock()
	if !ok {
		panic("redFalsa: no hay espera para el token")
	}
	ch <- red.ConexionFichero{Usuario: usuario, Token: token, Conn: conn}
}

func (r *redFalsa) esperasPendientes() int {
	r.muEsperas.Lock()
	defer r.muEsperas.Unlock()
	return len(r.esperas)
}

// esperarEnvio espera a que aparezca un envío que cumpla el filtro.
func (r *redFalsa) esperarEnvio(t *testing.T, f func(envio) bool) envio {
	t.Helper()
	fin := time.Now().Add(3 * time.Second)
	for {
		r.mu.Lock()
		for _, e := range r.enviados {
			if f(e) {
				r.mu.Unlock()
				return e
			}
		}
		r.mu.Unlock()
		if time.Now().After(fin) {
			t.Fatalf("no llegó el envío esperado")
		}
		time.Sleep(time.Millisecond)
	}
}

// esperarCuenta espera a que haya al menos n envíos que cumplan el filtro.
func (r *redFalsa) esperarCuenta(t *testing.T, n int, f func(envio) bool) {
	t.Helper()
	fin := time.Now().Add(3 * time.Second)
	for {
		r.mu.Lock()
		cuenta := 0
		for _, e := range r.enviados {
			if f(e) {
				cuenta++
			}
		}
		r.mu.Unlock()
		if cuenta >= n {
			return
		}
		if time.Now().After(fin) {
			t.Fatalf("no llegaron %d envíos esperados", n)
		}
		time.Sleep(time.Millisecond)
	}
}

// relojFijo es un reloj inyectable que solo avanza si se le pide.
type relojFijo struct {
	mu sync.Mutex
	t  time.Time
}

func (r *relojFijo) ahora() time.Time {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.t
}

// esperarA espera a que se cumpla una condición.
func esperarA(t *testing.T, que string, f func() bool) {
	t.Helper()
	fin := time.Now().Add(3 * time.Second)
	for !f() {
		if time.Now().After(fin) {
			t.Fatalf("no se cumplió: %s", que)
		}
		time.Sleep(time.Millisecond)
	}
}

// esperarFase espera a que la descarga llegue a una fase.
func esperarFase(t *testing.T, d *Descarga, fase Fase) Instantanea {
	t.Helper()
	var e Instantanea
	esperarA(t, string(fase), func() bool {
		e = d.Estado()
		return e.Fase == fase
	})
	return e
}

// nuevoGestor arranca un gestor con la red falsa y lo cierra al terminar.
func nuevoGestor(t *testing.T, o Opciones) (*Gestor, *redFalsa) {
	t.Helper()
	rf := nuevaRedFalsa()
	o.Red = rf
	g := Nuevo(o)
	g.Arrancar(context.Background())
	t.Cleanup(g.Cerrar)
	return g, rf
}

// ofertarYConectar lanza la oferta y devuelve el extremo cliente del pipe F.
func ofertarYConectar(t *testing.T, rf *redFalsa, usuario, ruta string, token uint32, tamano int64) net.Conn {
	t.Helper()
	rf.enviarPeer(usuario, protocolo.TransferRequest{
		Direccion: protocolo.DireccionSubida,
		Token:     token,
		Fichero:   ruta,
		Tamano:    tamano,
	})
	rf.esperarEnvio(t, func(e envio) bool {
		tr, ok := e.mensaje.(protocolo.TransferResponse)
		return ok && tr.Token == token && tr.Permitido
	})
	cliente, servidor := net.Pipe()
	rf.entregarFichero(usuario, token, servidor)
	return cliente
}

// leerDesplazamiento lee los 8 bytes del desplazamiento que manda quien baja.
func leerDesplazamiento(t *testing.T, conn net.Conn) int64 {
	t.Helper()
	var b [8]byte
	if _, err := io.ReadFull(conn, b[:]); err != nil {
		t.Fatalf("leyendo desplazamiento: %v", err)
	}
	return int64(binary.LittleEndian.Uint64(b[:]))
}

func TestEncolarPideLaCola(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{})
	ruta := `music\disco\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatalf("Encolar: %v", err)
	}
	rf.esperarEnvio(t, func(e envio) bool {
		q, ok := e.mensaje.(protocolo.QueueUpload)
		return ok && e.usuario == "ana" && q.Fichero == ruta
	})
	e := d.Estado()
	if e.Fase != EnCola {
		t.Fatalf("Fase = %s, quería %s", e.Fase, EnCola)
	}
	if e.Puesto != -1 {
		t.Fatalf("Puesto = %d, quería -1", e.Puesto)
	}
}

func TestOfertaAceptadaEsperaFicheroAntesDeResponder(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{EsperaF: 5 * time.Second})
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, func(e envio) bool { _, ok := e.mensaje.(protocolo.QueueUpload); return ok })

	rf.enviarPeer("ana", protocolo.TransferRequest{
		Direccion: protocolo.DireccionSubida, Token: 5, Fichero: ruta, Tamano: 1000,
	})
	rf.esperarEnvio(t, func(e envio) bool {
		tr, ok := e.mensaje.(protocolo.TransferResponse)
		return ok && tr.Token == 5 && tr.Permitido
	})
	if rf.esperasPendientes() != 1 {
		t.Fatalf("esperas pendientes = %d, quería 1", rf.esperasPendientes())
	}
	esperarFase(t, d, Conectando)
}

func TestPuestoEnCola(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{SondeoCola: 20 * time.Millisecond, VariacionCola: time.Millisecond})
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, func(e envio) bool {
		p, ok := e.mensaje.(protocolo.PlaceInQueueRequest)
		return ok && p.Fichero == ruta
	})
	rf.enviarPeer("ana", protocolo.PlaceInQueueResponse{Fichero: ruta, Puesto: 7})
	esperarA(t, "Puesto == 7", func() bool { return d.Estado().Puesto == 7 })
	select {
	case <-d.Cambios():
	default:
		t.Fatal("no se señaló el cambio de Puesto")
	}
}

// TestPrimerPuestoSinEsperarAlSondeo: en cuanto el par acepta en cola se pide
// el puesto, aunque el sondeo periódico tarde una hora.
func TestPrimerPuestoSinEsperarAlSondeo(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{SondeoCola: time.Hour, VariacionCola: time.Millisecond})
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, func(e envio) bool {
		p, ok := e.mensaje.(protocolo.PlaceInQueueRequest)
		return ok && p.Fichero == ruta
	})
	if e := d.Estado(); e.Espera != EsperaEnCola || e.Puesto != -1 {
		t.Fatalf("Espera/Puesto = %s/%d, quería cola/-1", e.Espera, e.Puesto)
	}
	rf.enviarPeer("ana", protocolo.PlaceInQueueResponse{Fichero: ruta, Puesto: 4})
	esperarA(t, "Puesto == 4", func() bool { return d.Estado().Puesto == 4 })
}

// TestEsperaIndirectaYDesconectado: mientras la Red negocia la conexión, la
// espera refleja la fase que ella informa; al fallar por desconexión queda así.
func TestEsperaIndirectaYDesconectado(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{
		SondeoConexion: 2 * time.Millisecond, ReintentoBase: time.Hour, ReintentoTope: time.Hour,
	})
	rf.retener = make(chan struct{})
	d, err := g.Encolar(context.Background(), "ana", `music\a.flac`, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	esperarA(t, "conectando", func() bool { return d.Estado().Espera == EsperaConectando })

	rf.mu.Lock()
	rf.fase = red.FaseIndirecta
	rf.mu.Unlock()
	esperarA(t, "indirecta", func() bool { return d.Estado().Espera == EsperaIndirecta })

	rf.fallar(1, fmt.Errorf("%w: sin dirección", red.ErrDesconectado))
	close(rf.retener)
	e := esperarFase(t, d, Reintentando)
	if e.Espera != EsperaDesconectado || e.Causa != Inalcanzable {
		t.Fatalf("Espera/Causa = %s/%s, quería desconectado/inalcanzable", e.Espera, e.Causa)
	}
}

// TestEsperaSinRespuesta: un fallo de conexión que no es de desconexión.
func TestEsperaSinRespuesta(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{ReintentoBase: time.Hour, ReintentoTope: time.Hour})
	rf.fallar(1, errors.New("no contesta"))
	d, err := g.Encolar(context.Background(), "ana", `music\a.flac`, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	if e := esperarFase(t, d, Reintentando); e.Espera != EsperaSinRespuesta {
		t.Fatalf("Espera = %s, quería sin-respuesta", e.Espera)
	}
}

// TestEsperaRechazadaConMotivo: el motivo del par llega tal cual a la foto.
func TestEsperaRechazadaConMotivo(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{ReintentoBase: time.Hour, ReintentoTope: time.Hour})
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, func(e envio) bool { _, ok := e.mensaje.(protocolo.QueueUpload); return ok })
	rf.enviarPeer("ana", protocolo.UploadDenied{Fichero: ruta, Motivo: "Too many files"})
	e := esperarFase(t, d, Reintentando)
	if e.Espera != EsperaRechazada || e.Motivo != "Too many files" {
		t.Fatalf("Espera/Motivo = %s/%q, quería rechazada/«Too many files»", e.Espera, e.Motivo)
	}
}

func TestUploadDeniedDefinitivoYtemporal(t *testing.T) {
	terminal := []string{"File not shared.", " Banned ", "Cancelled", "File read error.", "Disallowed extension"}
	for _, motivo := range terminal {
		t.Run("definitivo/"+motivo, func(t *testing.T) {
			g, rf := nuevoGestor(t, Opciones{})
			ruta := `music\a.flac`
			d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
			if err != nil {
				t.Fatal(err)
			}
			rf.esperarEnvio(t, func(e envio) bool { _, ok := e.mensaje.(protocolo.QueueUpload); return ok })
			rf.enviarPeer("ana", protocolo.UploadDenied{Fichero: ruta, Motivo: motivo})
			<-d.Hecho()
			e := d.Estado()
			if e.Fase != Rechazada || e.Causa != RechazoDefinitivo {
				t.Fatalf("estado = %s/%s, quería rechazada/rechazo-definitivo", e.Fase, e.Causa)
			}
		})
	}
	t.Run("temporal", func(t *testing.T) {
		g, rf := nuevoGestor(t, Opciones{ReintentoBase: 10 * time.Second, ReintentoTope: 10 * time.Second})
		ruta := `music\a.flac`
		d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
		if err != nil {
			t.Fatal(err)
		}
		rf.esperarEnvio(t, func(e envio) bool { _, ok := e.mensaje.(protocolo.QueueUpload); return ok })
		rf.enviarPeer("ana", protocolo.UploadDenied{Fichero: ruta, Motivo: "Too many files"})
		e := esperarFase(t, d, Reintentando)
		if e.Causa != RechazoTemporal {
			t.Fatalf("Causa = %s, quería rechazo-temporal", e.Causa)
		}
	})
}

func TestEscaladoDeReintentos(t *testing.T) {
	reloj := &relojFijo{t: time.Now()}
	g, rf := nuevoGestor(t, Opciones{
		ReintentoBase: 20 * time.Millisecond,
		ReintentoTope: 80 * time.Millisecond,
		Ahora:         reloj.ahora,
	})
	rf.fallar(1000, errors.New("sin red"))
	d, err := g.Encolar(context.Background(), "ana", `music\a.flac`, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	for n := 1; n <= 4; n++ {
		esperarA(t, "Reintentando", func() bool {
			e := d.Estado()
			return e.Fase == Reintentando && e.Reintentos == n
		})
		e := d.Estado()
		esperado := esperaReintento(20*time.Millisecond, 80*time.Millisecond, n)
		if got := e.ProximoIntento.Sub(reloj.ahora()); got != esperado {
			t.Fatalf("reintento %d: ProximoIntento−ahora = %s, quería %s", n, got, esperado)
		}
	}
}

func TestAgotadaTrasMaxReintentos(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{
		ReintentoBase: 5 * time.Millisecond,
		ReintentoTope: 5 * time.Millisecond,
		MaxReintentos: 2,
	})
	rf.fallar(1000, errors.New("sin red"))
	d, err := g.Encolar(context.Background(), "ana", `music\a.flac`, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	<-d.Hecho()
	e := d.Estado()
	if e.Fase != Agotada {
		t.Fatalf("Fase = %s, quería agotada", e.Fase)
	}
	if e.Error == "" || !strings.Contains(e.Error, "2 reintentos agotados:") {
		t.Fatalf("Error = %q, quería el mensaje de agotada", e.Error)
	}
}

func TestInalcanzableVuelveACeroAlReintentar(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{
		ReintentoBase: 20 * time.Millisecond,
		ReintentoTope: 20 * time.Millisecond,
	})
	rf.fallar(1, errors.New("sin red"))
	d, err := g.Encolar(context.Background(), "ana", `music\a.flac`, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	e := esperarFase(t, d, Reintentando)
	if e.Causa != Inalcanzable || e.SinConexionDesde.IsZero() {
		t.Fatalf("estado = %+v, quería inalcanzable con SinConexionDesde", e)
	}
	esperarA(t, "vuelve a EnCola", func() bool {
		e := d.Estado()
		return e.Fase == EnCola && e.SinConexionDesde.IsZero()
	})
}

func TestTamanoDistinto(t *testing.T) {
	t.Run("rechaza", func(t *testing.T) {
		g, rf := nuevoGestor(t, Opciones{})
		ruta := `music\a.flac`
		d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
		if err != nil {
			t.Fatal(err)
		}
		rf.esperarEnvio(t, func(e envio) bool { _, ok := e.mensaje.(protocolo.QueueUpload); return ok })
		rf.enviarPeer("ana", protocolo.TransferRequest{Direccion: protocolo.DireccionSubida, Token: 5, Fichero: ruta, Tamano: 2000})
		rf.esperarEnvio(t, func(e envio) bool {
			tr, ok := e.mensaje.(protocolo.TransferResponse)
			return ok && tr.Token == 5 && !tr.Permitido && tr.Motivo == "Cancelled"
		})
		<-d.Hecho()
		if e := d.Estado(); e.Fase != Rechazada || e.Causa != TamanoDistinto {
			t.Fatalf("estado = %s/%s", e.Fase, e.Causa)
		}
	})
	t.Run("adopta", func(t *testing.T) {
		g, rf := nuevoGestor(t, Opciones{EsperaF: 5 * time.Second})
		ruta := `music\a.flac`
		d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), -1)
		if err != nil {
			t.Fatal(err)
		}
		rf.esperarEnvio(t, func(e envio) bool { _, ok := e.mensaje.(protocolo.QueueUpload); return ok })
		rf.enviarPeer("ana", protocolo.TransferRequest{Direccion: protocolo.DireccionSubida, Token: 5, Fichero: ruta, Tamano: 2000})
		rf.esperarEnvio(t, func(e envio) bool {
			tr, ok := e.mensaje.(protocolo.TransferResponse)
			return ok && tr.Token == 5 && tr.Permitido
		})
		esperarA(t, "total adoptado", func() bool { return d.Estado().Total == 2000 })
	})
}

func TestOfertaSinDescargaYCancelled(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{})
	rf.enviarPeer("ana", protocolo.TransferRequest{Direccion: protocolo.DireccionSubida, Token: 9, Fichero: `music\no.flac`, Tamano: 10})
	rf.esperarEnvio(t, func(e envio) bool {
		tr, ok := e.mensaje.(protocolo.TransferResponse)
		return ok && tr.Token == 9 && !tr.Permitido && tr.Motivo == "Cancelled"
	})
	g.Cerrar()
}

func TestMismoTokenDosDescargasSegundaCancelled(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{EsperaF: 5 * time.Second})
	ra, rb := `music\a.flac`, `music\b.flac`
	_, err := g.Encolar(context.Background(), "ana", ra, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	_, err = g.Encolar(context.Background(), "ana", rb, filepath.Join(t.TempDir(), "b.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.enviarPeer("ana", protocolo.TransferRequest{Direccion: protocolo.DireccionSubida, Token: 7, Fichero: ra, Tamano: 1000})
	rf.esperarEnvio(t, func(e envio) bool {
		tr, ok := e.mensaje.(protocolo.TransferResponse)
		return ok && tr.Token == 7 && tr.Permitido
	})
	rf.enviarPeer("ana", protocolo.TransferRequest{Direccion: protocolo.DireccionSubida, Token: 7, Fichero: rb, Tamano: 1000})
	rf.esperarEnvio(t, func(e envio) bool {
		tr, ok := e.mensaje.(protocolo.TransferResponse)
		return ok && tr.Token == 7 && !tr.Permitido && tr.Motivo == "Cancelled"
	})
}

func TestEncolarRepetido(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{})
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "otro.flac"), 1000); !errors.Is(err, ErrRepetida) {
		t.Fatalf("segundo Encolar = %v, quería ErrRepetida", err)
	}
	d.Cancelar()
	<-d.Hecho()
	rf.esperarEnvio(t, func(e envio) bool { _, ok := e.mensaje.(protocolo.QueueUpload); return ok })
	if _, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000); err != nil {
		t.Fatalf("Encolar tras terminar: %v", err)
	}
}

func TestCerrarCancelaLasVivas(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{})
	d1, err := g.Encolar(context.Background(), "ana", `music\a.flac`, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	d2, err := g.Encolar(context.Background(), "ana", `music\b.flac`, filepath.Join(t.TempDir(), "b.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, func(e envio) bool { _, ok := e.mensaje.(protocolo.QueueUpload); return ok })
	g.Cerrar()
	for _, d := range []*Descarga{d1, d2} {
		<-d.Hecho()
		if e := d.Estado(); e.Fase != Cancelada {
			t.Fatalf("Fase = %s, quería cancelada", e.Fase)
		}
	}
	if _, err := g.Encolar(context.Background(), "ana", `music\c.flac`, filepath.Join(t.TempDir(), "c.flac"), 1); !errors.Is(err, ErrCerrado) {
		t.Fatalf("Encolar tras Cerrar = %v, quería ErrCerrado", err)
	}
}

func TestRepartidorNoBloquea(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{EsperaF: 5 * time.Second})
	ra, rb := `music\a.flac`, `music\b.flac`
	_, err := g.Encolar(context.Background(), "ana", ra, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	_, err = g.Encolar(context.Background(), "ana", rb, filepath.Join(t.TempDir(), "b.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, func(e envio) bool { _, ok := e.mensaje.(protocolo.QueueUpload); return ok })
	for i := 0; i < 200; i++ {
		rf.enviarPeer("ana", protocolo.PlaceInQueueResponse{Fichero: ra, Puesto: uint32(i)})
	}
	rf.enviarPeer("ana", protocolo.TransferRequest{Direccion: protocolo.DireccionSubida, Token: 3, Fichero: rb, Tamano: 1000})
	rf.esperarEnvio(t, func(e envio) bool {
		tr, ok := e.mensaje.(protocolo.TransferResponse)
		return ok && tr.Token == 3 && tr.Permitido
	})
}

func TestUploadDeniedTardioEnReintentandoSeIgnora(t *testing.T) {
	g, rf := nuevoGestor(t, Opciones{ReintentoBase: 10 * time.Second, ReintentoTope: 10 * time.Second})
	ruta := `music\a.flac`
	d, err := g.Encolar(context.Background(), "ana", ruta, filepath.Join(t.TempDir(), "a.flac"), 1000)
	if err != nil {
		t.Fatal(err)
	}
	rf.esperarEnvio(t, esQueueUpload)
	rf.enviarPeer("ana", protocolo.UploadDenied{Fichero: ruta, Motivo: "Too many files"})
	esperarFase(t, d, Reintentando)

	rf.enviarPeer("ana", protocolo.UploadFailed{Fichero: ruta})
	rf.enviarPeer("ana", protocolo.UploadDenied{Fichero: ruta, Motivo: "Banned"})
	time.Sleep(50 * time.Millisecond)
	e := d.Estado()
	if e.Fase != Reintentando || e.Reintentos != 1 {
		t.Fatalf("estado = %s/%d reintentos, quería reintentando/1", e.Fase, e.Reintentos)
	}
}

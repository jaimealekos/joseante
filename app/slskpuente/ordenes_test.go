package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"joseante/slskpuente/soulseek/busqueda"
	"joseante/slskpuente/soulseek/descargas"
	"joseante/slskpuente/soulseek/protocolo"
	"joseante/slskpuente/soulseek/puntuacion"
	"joseante/slskpuente/soulseek/sesion"
)

const plazoPrueba = 10 * time.Second

// motorFalso cumple Motor con funciones que cada prueba rellena.
type motorFalso struct {
	buscar    func(ctx context.Context, p PeticionBusqueda) (RespuestaBusqueda, error)
	descargar func(ctx context.Context, p PeticionDescarga, avisar func(descargas.Instantanea)) (int64, error)
	llamadas  atomic.Int32 // Buscar y Descargar
	cierres   atomic.Int32
	bloquear  chan struct{} // si no es nil, Cerrar se queda aquí
}

func (m *motorFalso) Conectar(_ context.Context, _, _ string, puerto int, _ time.Duration) (int, error) {
	return puerto, nil
}

func (m *motorFalso) Buscar(ctx context.Context, p PeticionBusqueda) (RespuestaBusqueda, error) {
	m.llamadas.Add(1)
	if m.buscar == nil {
		return RespuestaBusqueda{}, nil
	}
	return m.buscar(ctx, p)
}

func (m *motorFalso) Descargar(ctx context.Context, p PeticionDescarga, avisar func(descargas.Instantanea)) (int64, error) {
	m.llamadas.Add(1)
	if m.descargar == nil {
		return 0, nil
	}
	return m.descargar(ctx, p, avisar)
}

func (m *motorFalso) Cerrar() {
	m.cierres.Add(1)
	if m.bloquear != nil {
		<-m.bloquear
	}
}

// salidaVigilada recoge las líneas y detecta dos escrituras a la vez, de modo
// que un cerrojo que falte se vea también sin -race.
type salidaVigilada struct {
	dentro  atomic.Int32
	solapes atomic.Int32
	lineas  chan string
}

func (s *salidaVigilada) Write(b []byte) (int, error) {
	if s.dentro.Add(1) > 1 {
		s.solapes.Add(1)
	}
	time.Sleep(time.Millisecond)
	s.lineas <- string(b)
	s.dentro.Add(-1)
	return len(b), nil
}

// arnes es un puente en marcha con un motor inyectado.
type arnes struct {
	t       *testing.T
	entrada *io.PipeWriter
	salida  *salidaVigilada
	fin     chan struct{}
}

func nuevoArnes(t *testing.T, motor Motor) *arnes {
	t.Helper()
	return nuevoArnesCon(t, func(*escritor) Motor { return motor })
}

// nuevoArnesCon es nuevoArnes para un motor que necesita la salida del puente.
func nuevoArnesCon(t *testing.T, crear func(salida *escritor) Motor) *arnes {
	t.Helper()
	lector, entrada := io.Pipe()
	a := &arnes{t: t, entrada: entrada, salida: &salidaVigilada{lineas: make(chan string, 1000)}, fin: make(chan struct{})}
	salida := &escritor{destino: a.salida}
	motor := crear(salida)
	go func() {
		defer close(a.fin)
		defer lector.Close()
		nuevoPuente(motor, salida).servir(lector)
	}()
	t.Cleanup(a.cerrarEntrada)
	return a
}

// enviar falla, sin colgar la prueba, si el puente no lee: ha terminado o está
// atendiendo una orden en serie.
func (a *arnes) enviar(linea string) {
	a.t.Helper()
	enviado := make(chan error, 1)
	go func() {
		_, err := fmt.Fprintln(a.entrada, linea)
		enviado <- err
	}()
	select {
	case err := <-enviado:
		if err != nil {
			a.t.Fatalf("no se pudo enviar %q: %v", linea, err)
		}
	case <-time.After(plazoPrueba):
		a.t.Fatalf("el puente no leyó %q a tiempo", linea)
	}
}

func (a *arnes) cerrarEntrada() {
	a.entrada.Close()
	select {
	case <-a.fin:
	case <-time.After(plazoPrueba):
		a.t.Error("el puente no terminó tras cerrar la entrada")
	}
}

// leer devuelve la siguiente línea, comprobando que es un JSON íntegro.
func (a *arnes) leer() map[string]any {
	a.t.Helper()
	select {
	case linea := <-a.salida.lineas:
		var m map[string]any
		if err := json.Unmarshal([]byte(linea), &m); err != nil {
			a.t.Fatalf("línea que no es JSON íntegro %q: %v", linea, err)
		}
		return m
	case <-time.After(plazoPrueba):
		a.t.Fatal("no llegó ninguna línea a tiempo")
		return nil
	}
}

// conectar hace un connect correcto y consume su respuesta.
func (a *arnes) conectar() {
	a.t.Helper()
	a.enviar(`{"id":100,"op":"connect","user":"u","password":"p","port":2234,"timeout_s":1}`)
	if r := a.leer(); r["ok"] != true || r["port"] != float64(2234) {
		a.t.Fatalf("connect = %v", r)
	}
}

func comprobarError(t *testing.T, r map[string]any, id float64, codigo string) {
	t.Helper()
	if r["id"] != id || r["ok"] != false || r["code"] != codigo || r["error"] == "" {
		t.Fatalf("respuesta = %v; se esperaba id %v con código %s", r, id, codigo)
	}
}

// --- textos literales del protocolo ---

func TestLiteralesDelProtocolo(t *testing.T) {
	casos := map[string]string{
		codigoCredenciales: "credentials",
		codigoExpulsado:    "kicked",
		codigoInalcanzable: "unreachable",
		codigoPuerto:       "port",
		codigoNoConectado:  "not_connected",
		codigoOcupado:      "busy",
		codigoRechazada:    "rejected",
		codigoAgotada:      "exhausted",
		codigoDisco:        "disk",
		codigoCancelada:    "cancelled",
		codigoPeticion:     "bad_request",
	}
	for codigo, quiero := range casos {
		if codigo != quiero {
			t.Errorf("código %q, se esperaba %q", codigo, quiero)
		}
	}
	if TEXTO_EXPULSADO != "Otro programa ha abierto esta cuenta de Soulseek." {
		t.Errorf("TEXTO_EXPULSADO = %q", TEXTO_EXPULSADO)
	}
	if INTERVALO_PROGRESO != time.Second {
		t.Errorf("INTERVALO_PROGRESO = %s", INTERVALO_PROGRESO)
	}
}

// --- criterio: orden inválida ---

func TestOrdenInvalidaSigueVivo(t *testing.T) {
	casos := []struct {
		nombre, linea string
		id            float64
	}{
		{"no es JSON", `{esto no`, 0},
		{"línea vacía", ``, 0},
		{"no es objeto", `[1,2]`, 0},
		{"sin id", `{"op":"quit"}`, 0},
		{"id no entero", `{"id":"x","op":"quit"}`, 0},
		{"op desconocida", `{"id":7,"op":"bailar"}`, 7},
		{"tipo erróneo conserva id", `{"id":7,"op":"download","size":"x"}`, 7},
		{"connect sin user", `{"id":7,"op":"connect","password":"p","port":1,"timeout_s":1}`, 7},
		{"connect sin password", `{"id":7,"op":"connect","user":"u","port":1,"timeout_s":1}`, 7},
		{"connect sin port", `{"id":7,"op":"connect","user":"u","password":"p","timeout_s":1}`, 7},
		{"connect sin timeout", `{"id":7,"op":"connect","user":"u","password":"p","port":1}`, 7},
		{"search sin query", `{"id":7,"op":"search","seconds":1,"variants":false,"quality":"flac"}`, 7},
		{"search sin seconds", `{"id":7,"op":"search","query":"q","variants":false,"quality":"flac"}`, 7},
		{"search sin variants", `{"id":7,"op":"search","query":"q","seconds":1,"quality":"flac"}`, 7},
		{"search sin quality", `{"id":7,"op":"search","query":"q","seconds":1,"variants":false}`, 7},
		{"download sin user", `{"id":7,"op":"download","path":"x","local":"y","size":1}`, 7},
		{"download sin path", `{"id":7,"op":"download","user":"u","local":"y","size":1}`, 7},
		{"download sin local", `{"id":7,"op":"download","user":"u","path":"x","size":1}`, 7},
		{"download sin size", `{"id":7,"op":"download","user":"u","path":"x","local":"y"}`, 7},
		{"cancel sin target", `{"id":7,"op":"cancel"}`, 7},
	}
	a := nuevoArnes(t, &motorFalso{})
	for _, c := range casos {
		t.Log(c.nombre)
		a.enviar(c.linea)
		comprobarError(t, a.leer(), c.id, codigoPeticion)
	}
	a.enviar(`{"id":8,"op":"cancel","target":1}`)
	if r := a.leer(); r["id"] != float64(8) || r["ok"] != true {
		t.Fatalf("tras los errores el proceso no atiende: %v", r)
	}
}

// --- criterio: antes de connect ---

func TestAntesDeConnect(t *testing.T) {
	motor := &motorFalso{}
	a := nuevoArnes(t, motor)
	a.enviar(`{"id":1,"op":"search","query":"q","seconds":1,"variants":false,"quality":"flac"}`)
	comprobarError(t, a.leer(), 1, codigoNoConectado)
	a.enviar(`{"id":2,"op":"download","user":"u","path":"x","local":"y","size":1}`)
	comprobarError(t, a.leer(), 2, codigoNoConectado)
	if n := motor.llamadas.Load(); n != 0 {
		t.Fatalf("el motor se usó %d veces sin connect", n)
	}
}

// --- criterio: dos search simultáneas ---

func TestDosSearchSimultaneas(t *testing.T) {
	const pares = 8
	var llegadas sync.WaitGroup
	llegadas.Add(2 * pares)
	motor := &motorFalso{buscar: func(_ context.Context, p PeticionBusqueda) (RespuestaBusqueda, error) {
		// Ninguna responde hasta que están todas dentro: si fueran en serie, esto no acabaría.
		llegadas.Done()
		llegadas.Wait()
		return RespuestaBusqueda{Respuestas: 1, Enviadas: []string{p.Consulta},
			Fuentes: []puntuacion.Fuente{{Usuario: p.Consulta}}}, nil
	}}
	a := nuevoArnes(t, motor)
	a.conectar()
	for i := range 2 * pares {
		a.enviar(fmt.Sprintf(`{"id":%d,"op":"search","query":"q%d","seconds":1,"variants":false,"quality":"flac"}`, i+1, i+1))
	}
	vistos := map[float64]bool{}
	for range 2 * pares {
		r := a.leer()
		id := r["id"].(float64)
		if vistos[id] || r["ok"] != true {
			t.Fatalf("respuesta repetida o fallida: %v", r)
		}
		vistos[id] = true
		quiero := fmt.Sprintf("q%d", int(id))
		enviadas := r["sent"].([]any)
		fuente := r["sources"].([]any)[0].(map[string]any)
		if enviadas[0] != quiero || fuente["usuario"] != quiero || r["responses"] != float64(1) {
			t.Fatalf("el id %v trae la respuesta de otra búsqueda: %v", id, r)
		}
	}
	if n := a.salida.solapes.Load(); n != 0 {
		t.Fatalf("%d escrituras solapadas en stdout", n)
	}
}

func TestSearchPasaDatosYNuncaDaNull(t *testing.T) {
	var recibida PeticionBusqueda
	motor := &motorFalso{buscar: func(_ context.Context, p PeticionBusqueda) (RespuestaBusqueda, error) {
		recibida = p
		return RespuestaBusqueda{}, nil
	}}
	a := nuevoArnes(t, motor)
	a.conectar()
	a.enviar(`{"id":1,"op":"search","query":"q","seconds":12,"variants":true,"quality":"flac","expected":[{"disco":1,"numero":2,"titulo":"t","duracion":3}]}`)
	r := a.leer()
	if s, ok := r["sources"].([]any); !ok || len(s) != 0 {
		t.Fatalf("sources = %#v; se esperaba lista vacía", r["sources"])
	}
	if s, ok := r["sent"].([]any); !ok || len(s) != 0 {
		t.Fatalf("sent = %#v; se esperaba lista vacía", r["sent"])
	}
	esperada := puntuacion.PistaEsperada{Disco: 1, Numero: 2, Titulo: "t", Duracion: 3}
	if recibida.Consulta != "q" || recibida.Segundos != 12 || !recibida.Variantes || recibida.Calidad != "flac" ||
		len(recibida.Esperadas) != 1 || recibida.Esperadas[0] != esperada {
		t.Fatalf("petición = %+v", recibida)
	}
}

// --- criterio: progreso ---

func TestDownloadEmiteProgresoAntesDelFinal(t *testing.T) {
	var recibida PeticionDescarga
	motor := &motorFalso{descargar: func(_ context.Context, p PeticionDescarga, avisar func(descargas.Instantanea)) (int64, error) {
		recibida = p
		avisar(descargas.Instantanea{Fase: descargas.EnCola, Total: 1234, Velocidad: 5, Bytes: 6, Puesto: -1, Espera: descargas.EsperaEnCola})
		return 1234, nil
	}}
	a := nuevoArnes(t, motor)
	a.conectar()
	a.enviar(`{"id":3,"op":"download","user":"u","path":"@@x\\a\\b.flac","local":"C:/w/001.flac","size":1234}`)

	progreso := a.leer()
	quiero := map[string]any{"id": float64(3), "event": "progress", "phase": "en-cola", "bytes": float64(6),
		"total": float64(1234), "speed": float64(5), "place": float64(-1), "wait": "cola"}
	if len(progreso) != len(quiero) {
		t.Fatalf("progress = %v", progreso)
	}
	for k, v := range quiero {
		if progreso[k] != v {
			t.Fatalf("progress[%s] = %v, se esperaba %v", k, progreso[k], v)
		}
	}
	final := a.leer()
	if final["id"] != float64(3) || final["ok"] != true || final["path"] != "C:/w/001.flac" || final["bytes"] != float64(1234) {
		t.Fatalf("final = %v", final)
	}
	if recibida != (PeticionDescarga{Usuario: "u", Ruta: `@@x\a\b.flac`, Local: "C:/w/001.flac", Tamano: 1234}) {
		t.Fatalf("petición = %+v", recibida)
	}
}

// descargaFalsa cumple seguible.
type descargaFalsa struct {
	cambios, hecho chan struct{}
	mu             sync.Mutex
	bytes          int64
}

func (d *descargaFalsa) Cambios() <-chan struct{} { return d.cambios }
func (d *descargaFalsa) Hecho() <-chan struct{}   { return d.hecho }
func (d *descargaFalsa) Estado() descargas.Instantanea {
	d.mu.Lock()
	defer d.mu.Unlock()
	return descargas.Instantanea{Bytes: d.bytes}
}

func TestSeguirProgresoAvisaAlEmpezarYLimitaElRitmo(t *testing.T) {
	const intervalo = 300 * time.Millisecond
	d := &descargaFalsa{cambios: make(chan struct{}, 1), hecho: make(chan struct{})}
	avisos := make(chan descargas.Instantanea, 100)
	termino := make(chan struct{})
	go func() {
		seguirProgreso(d, intervalo, func(i descargas.Instantanea) { avisos <- i })
		close(termino)
	}()

	inicio := time.Now()
	select {
	case <-avisos:
	case <-time.After(plazoPrueba):
		t.Fatal("no hubo aviso al empezar")
	}

	// Una ráfaga de cambios dentro del intervalo da un solo aviso, con el último dato.
	for b := range int64(5) {
		d.mu.Lock()
		d.bytes = b + 1
		d.mu.Unlock()
		d.cambios <- struct{}{}
		time.Sleep(10 * time.Millisecond)
	}
	select {
	case i := <-avisos:
		if pasado := time.Since(inicio); pasado < intervalo {
			t.Fatalf("segundo aviso a los %s, antes del intervalo", pasado)
		}
		if i.Bytes != 5 {
			t.Fatalf("aviso con bytes = %d, se esperaba el último dato", i.Bytes)
		}
	case <-time.After(plazoPrueba):
		t.Fatal("el cambio pendiente no se avisó al cumplirse el intervalo")
	}
	if len(avisos) != 0 {
		t.Fatalf("sobran %d avisos tras la ráfaga", len(avisos))
	}

	close(d.hecho)
	select {
	case <-termino:
	case <-time.After(plazoPrueba):
		t.Fatal("seguirProgreso no volvió con Hecho")
	}
}

// --- criterio: cancel ---

func TestCancelDeDescargaViva(t *testing.T) {
	empezada := make(chan struct{})
	motor := &motorFalso{descargar: func(ctx context.Context, _ PeticionDescarga, _ func(descargas.Instantanea)) (int64, error) {
		close(empezada)
		<-ctx.Done()
		return 0, ctx.Err()
	}}
	a := nuevoArnes(t, motor)
	a.conectar()
	a.enviar(`{"id":3,"op":"download","user":"u","path":"x","local":"y","size":1}`)
	<-empezada
	a.enviar(`{"id":4,"op":"cancel","target":3}`)

	respuestas := map[float64]map[string]any{}
	for range 2 {
		r := a.leer()
		respuestas[r["id"].(float64)] = r
	}
	if respuestas[4]["ok"] != true {
		t.Fatalf("cancel = %v", respuestas[4])
	}
	comprobarError(t, respuestas[3], 3, codigoCancelada)
}

func TestCancelDeIdInexistente(t *testing.T) {
	a := nuevoArnes(t, &motorFalso{})
	a.enviar(`{"id":4,"op":"cancel","target":999}`)
	if r := a.leer(); r["id"] != float64(4) || r["ok"] != true {
		t.Fatalf("cancel = %v", r)
	}
}

func TestIdVivoRepetidoSeRechaza(t *testing.T) {
	soltar := make(chan struct{})
	empezada := make(chan struct{})
	motor := &motorFalso{descargar: func(context.Context, PeticionDescarga, func(descargas.Instantanea)) (int64, error) {
		close(empezada)
		<-soltar
		return 1, nil
	}}
	a := nuevoArnes(t, motor)
	a.conectar()
	orden := `{"id":3,"op":"download","user":"u","path":"x","local":"y","size":1}`
	a.enviar(orden)
	<-empezada
	a.enviar(orden)
	comprobarError(t, a.leer(), 3, codigoPeticion)
	close(soltar)
	if r := a.leer(); r["ok"] != true {
		t.Fatalf("la primera descarga = %v", r)
	}
}

// --- criterio: fases finales ---

func TestResultadoDescargaPorFase(t *testing.T) {
	casos := []struct {
		nombre string
		i      descargas.Instantanea
		codigo string
	}{
		{"rechazada", descargas.Instantanea{Fase: descargas.Rechazada, Causa: descargas.RechazoDefinitivo, Error: "no"}, codigoRechazada},
		{"rechazada sin texto", descargas.Instantanea{Fase: descargas.Rechazada}, codigoRechazada},
		{"fallida sin disco", descargas.Instantanea{Fase: descargas.Fallida, Causa: descargas.TamanoDistinto}, codigoRechazada},
		{"agotada", descargas.Instantanea{Fase: descargas.Agotada, Causa: descargas.Atasco}, codigoAgotada},
		{"fallida con disco", descargas.Instantanea{Fase: descargas.Fallida, Causa: descargas.Disco}, codigoDisco},
		{"cancelada", descargas.Instantanea{Fase: descargas.Cancelada}, codigoCancelada},
	}
	for _, c := range casos {
		t.Run(c.nombre, func(t *testing.T) {
			_, err := resultadoDescarga(c.i)
			var f falloPuente
			if !errors.As(err, &f) || f.codigo != c.codigo || f.texto == "" {
				t.Fatalf("error = %#v, se esperaba código %s con texto", err, c.codigo)
			}
		})
	}
	bytes, err := resultadoDescarga(descargas.Instantanea{Fase: descargas.Completa, Bytes: 77})
	if err != nil || bytes != 77 {
		t.Fatalf("completa = %d, %v", bytes, err)
	}
}

func TestFalloBusqueda(t *testing.T) {
	casos := []struct {
		err    error
		codigo string
	}{
		{fmt.Errorf("%w (20): espera", busqueda.ErrDemasiadas), codigoOcupado},
		{fmt.Errorf("%w: escribe", busqueda.ErrVacia), codigoPeticion},
		{fmt.Errorf("No se pudo lanzar: %w", sesion.ErrDesconectada), codigoNoConectado},
		{busqueda.ErrCerrado, codigoNoConectado},
	}
	for _, c := range casos {
		var f falloPuente
		if err := falloBusqueda(c.err); !errors.As(err, &f) || f.codigo != c.codigo {
			t.Errorf("falloBusqueda(%v) = %#v, se esperaba %s", c.err, err, c.codigo)
		}
	}
	if err := falloBusqueda(context.Canceled); !errors.Is(err, context.Canceled) {
		t.Errorf("la cancelación no pasa tal cual: %v", err)
	}
}

func TestFalloEncolar(t *testing.T) {
	casos := []struct {
		err    error
		codigo string
	}{
		{descargas.ErrCerrado, codigoNoConectado},
		{fmt.Errorf("%w: ya", descargas.ErrRepetida), codigoRechazada},
	}
	for _, c := range casos {
		var f falloPuente
		if err := falloEncolar(c.err); !errors.As(err, &f) || f.codigo != c.codigo {
			t.Errorf("falloEncolar(%v) = %#v, se esperaba %s", c.err, err, c.codigo)
		}
	}
}

// --- motor real sin red: la sesión marca a un servidor falso sobre net.Pipe ---

// oyenteFalso cumple net.Listener sin abrir ningún puerto.
type oyenteFalso struct {
	cerrado chan struct{}
	una     sync.Once
}

func escucharFalso(string) (net.Listener, error) {
	return &oyenteFalso{cerrado: make(chan struct{})}, nil
}

func (o *oyenteFalso) Accept() (net.Conn, error) {
	<-o.cerrado
	return nil, net.ErrClosed
}

func (o *oyenteFalso) Close() error {
	o.una.Do(func() { close(o.cerrado) })
	return nil
}

func (o *oyenteFalso) Addr() net.Addr { return &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)} }

// estadosVistos recoge los avisos de estado del motor real.
type estadosVistos struct {
	mu     sync.Mutex
	lineas []string
}

func (e *estadosVistos) anotar(estado, texto string) {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.lineas = append(e.lineas, estado+"|"+texto)
}

func (e *estadosVistos) contiene(linea string) bool {
	e.mu.Lock()
	defer e.mu.Unlock()
	for _, l := range e.lineas {
		if l == linea {
			return true
		}
	}
	return false
}

// nuevoMotorReal monta un motorReal cuyo servidor es atender; cuenta las marcas.
func nuevoMotorReal(t *testing.T, atender func(conn net.Conn)) (*motorReal, *estadosVistos, *atomic.Int32) {
	t.Helper()
	vistos := &estadosVistos{}
	marcas := &atomic.Int32{}
	m := &motorReal{
		avisarEstado: vistos.anotar,
		escuchar:     escucharFalso,
		marcar: func(context.Context, string) (net.Conn, error) {
			marcas.Add(1)
			cliente, servidor := net.Pipe()
			go atender(servidor)
			return cliente, nil
		},
	}
	t.Cleanup(m.Cerrar)
	return m, vistos, marcas
}

// leerLogin consume la trama de login que abre toda conexión.
func leerLogin(conn net.Conn) error {
	_, _, err := protocolo.LeerTrama(conn, protocolo.DialectoServidor)
	return err
}

// servirAceptando acepta el login y descarta lo demás.
func servirAceptando(conn net.Conn) {
	if leerLogin(conn) != nil {
		return
	}
	conn.Write(protocolo.LoginRecibido{Ok: true, Saludo: "hi"}.Trama())
	io.Copy(io.Discard, conn)
}

func comprobarFallo(t *testing.T, err error, codigo string) {
	t.Helper()
	var f falloPuente
	if !errors.As(err, &f) || f.codigo != codigo {
		t.Fatalf("error = %#v, se esperaba código %s", err, codigo)
	}
}

// --- criterio: Credenciales y Expulsado durante connect ---

func TestConectarCredenciales(t *testing.T) {
	m, _, _ := nuevoMotorReal(t, func(conn net.Conn) {
		if leerLogin(conn) == nil {
			conn.Write(protocolo.LoginRecibido{Ok: false, Motivo: "INVALIDPASS"}.Trama())
		}
		io.Copy(io.Discard, conn)
	})
	_, err := m.Conectar(context.Background(), "u", "p", 2234, plazoPrueba)
	comprobarFallo(t, err, codigoCredenciales)
	if !strings.Contains(err.Error(), "Contraseña incorrecta") {
		t.Fatalf("texto = %q", err)
	}
	if m.montado() != nil {
		t.Fatal("el motor sigue montado tras el rechazo")
	}
}

func TestConectarExpulsado(t *testing.T) {
	m, vistos, _ := nuevoMotorReal(t, func(conn net.Conn) {
		if leerLogin(conn) == nil {
			conn.Write(protocolo.Relogged{}.Trama())
		}
		io.Copy(io.Discard, conn)
	})
	_, err := m.Conectar(context.Background(), "u", "p", 2234, plazoPrueba)
	comprobarFallo(t, err, codigoExpulsado)
	if err.Error() != TEXTO_EXPULSADO {
		t.Fatalf("texto = %q", err)
	}
	if !vistos.contiene("expulsado|" + TEXTO_EXPULSADO) {
		t.Fatalf("evento de estado sin el texto propio: %v", vistos.lineas)
	}
}

func TestConectarInalcanzablePorPlazo(t *testing.T) {
	m, _, _ := nuevoMotorReal(t, func(conn net.Conn) { io.Copy(io.Discard, conn) })
	_, err := m.Conectar(context.Background(), "u", "p", 2234, 50*time.Millisecond)
	comprobarFallo(t, err, codigoInalcanzable)
	if m.montado() != nil {
		t.Fatal("el motor sigue montado tras agotar el plazo")
	}
}

func TestConectarSinPuerto(t *testing.T) {
	m, _, marcas := nuevoMotorReal(t, servirAceptando)
	m.escuchar = func(string) (net.Listener, error) { return nil, errors.New("ocupado") }
	_, err := m.Conectar(context.Background(), "u", "p", 2234, plazoPrueba)
	comprobarFallo(t, err, codigoPuerto)
	if marcas.Load() != 0 {
		t.Fatal("marcó al servidor sin puerto de escucha")
	}
}

func TestConectarDosVecesNoRemonta(t *testing.T) {
	m, vistos, marcas := nuevoMotorReal(t, servirAceptando)
	for range 2 {
		puerto, err := m.Conectar(context.Background(), "u", "p", 2234, plazoPrueba)
		if err != nil || puerto != 2234 {
			t.Fatalf("Conectar = %d, %v", puerto, err)
		}
	}
	if n := marcas.Load(); n != 1 {
		t.Fatalf("marcó %d veces", n)
	}
	if !vistos.contiene("conectado|") {
		t.Fatalf("sin evento de conectado: %v", vistos.lineas)
	}
}

func TestExpulsionTrasConectarDaKickedYSePuedeRemontar(t *testing.T) {
	expulsar := make(chan struct{})
	var primera atomic.Bool
	m, _, marcas := nuevoMotorReal(t, func(conn net.Conn) {
		if leerLogin(conn) != nil {
			return
		}
		conn.Write(protocolo.LoginRecibido{Ok: true, Saludo: "hi"}.Trama())
		go io.Copy(io.Discard, conn)
		if primera.CompareAndSwap(false, true) {
			<-expulsar
			conn.Write(protocolo.Relogged{}.Trama())
		}
	})
	if _, err := m.Conectar(context.Background(), "u", "p", 2234, plazoPrueba); err != nil {
		t.Fatal(err)
	}
	close(expulsar)
	limite := time.Now().Add(plazoPrueba)
	for {
		if estado, _ := m.montado().sesion.Estado(); estado == sesion.Expulsado {
			break
		}
		if time.Now().After(limite) {
			t.Fatal("la sesión no llegó a Expulsado")
		}
		time.Sleep(5 * time.Millisecond)
	}
	_, err := m.Buscar(context.Background(), PeticionBusqueda{Consulta: "q", Segundos: 1})
	comprobarFallo(t, err, codigoExpulsado)
	_, err = m.Descargar(context.Background(), PeticionDescarga{Local: filepath.Join(t.TempDir(), "a")}, func(descargas.Instantanea) {})
	comprobarFallo(t, err, codigoExpulsado)

	if _, err := m.Conectar(context.Background(), "u", "p", 2234, plazoPrueba); err != nil {
		t.Fatalf("reconectar tras la expulsión: %v", err)
	}
	if n := marcas.Load(); n != 2 {
		t.Fatalf("marcó %d veces", n)
	}
}

func TestMotorSinMontarDaNotConnected(t *testing.T) {
	m := &motorReal{}
	_, err := m.Buscar(context.Background(), PeticionBusqueda{Consulta: "q", Segundos: 1})
	comprobarFallo(t, err, codigoNoConectado)
	_, err = m.Descargar(context.Background(), PeticionDescarga{}, func(descargas.Instantanea) {})
	comprobarFallo(t, err, codigoNoConectado)
	m.Cerrar()
}

// buscadorEspia envuelve al buscador real y anota lo que se lanza y se borra.
type buscadorEspia struct {
	buscador
	lanzados, borrados []string
}

func (b *buscadorEspia) Lanzar(consulta string) (string, error) {
	id, err := b.buscador.Lanzar(consulta)
	b.lanzados = append(b.lanzados, id)
	return id, err
}

func (b *buscadorEspia) LanzarLibre(consulta string) (string, error) {
	id, err := b.buscador.LanzarLibre(consulta)
	b.lanzados = append(b.lanzados, id)
	return id, err
}

func (b *buscadorEspia) Borrar(id string) {
	b.borrados = append(b.borrados, id)
	b.buscador.Borrar(id)
}

func TestBuscarRealUsaSusSegundosYBorra(t *testing.T) {
	casos := []struct {
		nombre    string
		variantes bool
		enviada   string
	}{
		{"libre manda el texto tal cual", false, "Una Consulta"},
		{"con variantes manda el texto plegado", true, "una consulta"},
	}
	for _, c := range casos {
		t.Run(c.nombre, func(t *testing.T) {
			m, _, _ := nuevoMotorReal(t, servirAceptando)
			if _, err := m.Conectar(context.Background(), "u", "p", 2234, plazoPrueba); err != nil {
				t.Fatal(err)
			}
			espia := &buscadorEspia{buscador: m.montado().buscador}
			m.montado().buscador = espia
			inicio := time.Now()
			r, err := m.Buscar(context.Background(), PeticionBusqueda{Consulta: "Una Consulta", Segundos: 1, Variantes: c.variantes, Calidad: "flac"})
			if err != nil {
				t.Fatal(err)
			}
			// La duración por defecto de joseante son 20 s; aquí se pide 1 s y su revisión es cada 1 s.
			if pasado := time.Since(inicio); pasado < time.Second || pasado > 5*time.Second {
				t.Fatalf("la búsqueda duró %s", pasado)
			}
			if len(r.Enviadas) != 1 || r.Enviadas[0] != c.enviada || r.Fuentes == nil {
				t.Fatalf("respuesta = %+v", r)
			}
			if len(espia.lanzados) != 1 || len(espia.borrados) != 1 || espia.lanzados[0] != espia.borrados[0] {
				t.Fatalf("lanzadas %v, borradas %v", espia.lanzados, espia.borrados)
			}
		})
	}
}

func TestPuenteConMotorRealPublicaEstados(t *testing.T) {
	a := nuevoArnesCon(t, func(salida *escritor) Motor {
		m := motorConEventos(salida)
		m.escuchar = escucharFalso
		m.marcar = func(context.Context, string) (net.Conn, error) {
			cliente, servidor := net.Pipe()
			go func() {
				if leerLogin(servidor) == nil {
					servidor.Write(protocolo.Relogged{}.Trama())
				}
				io.Copy(io.Discard, servidor)
			}()
			return cliente, nil
		}
		return m
	})
	a.enviar(`{"id":1,"op":"connect","user":"u","password":"p","port":2234,"timeout_s":10}`)
	expulsado := false
	for {
		r := a.leer()
		if r["event"] == "state" {
			if _, conID := r["id"]; conID {
				t.Fatalf("evento de estado con id: %v", r)
			}
			if r["state"] == "expulsado" {
				expulsado = r["error"] == "Otro programa ha abierto esta cuenta de Soulseek."
			}
			continue
		}
		comprobarError(t, r, 1, codigoExpulsado)
		break
	}
	if !expulsado {
		t.Fatal("no llegó el evento de expulsión con el texto propio")
	}
}

func TestBuscarRealCancelada(t *testing.T) {
	m, _, _ := nuevoMotorReal(t, servirAceptando)
	if _, err := m.Conectar(context.Background(), "u", "p", 2234, plazoPrueba); err != nil {
		t.Fatal(err)
	}
	ctx, cancelar := context.WithCancel(context.Background())
	time.AfterFunc(20*time.Millisecond, cancelar)
	_, err := m.Buscar(ctx, PeticionBusqueda{Consulta: "q", Segundos: 60, Calidad: "flac"})
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("error = %v", err)
	}
}

func TestDescargarRealCreaCarpetaAvisaYSeCancela(t *testing.T) {
	m, _, _ := nuevoMotorReal(t, servirAceptando)
	if _, err := m.Conectar(context.Background(), "u", "p", 2234, plazoPrueba); err != nil {
		t.Fatal(err)
	}
	local := filepath.Join(t.TempDir(), "a", "b", "001.flac")
	ctx, cancelar := context.WithCancel(context.Background())
	var primera atomic.Pointer[descargas.Instantanea]
	_, err := m.Descargar(ctx, PeticionDescarga{Usuario: "otro", Ruta: `@@x\a.flac`, Local: local, Tamano: 1234},
		func(i descargas.Instantanea) {
			if primera.CompareAndSwap(nil, &i) {
				cancelar()
			}
		})
	comprobarFallo(t, err, codigoCancelada)
	if i := primera.Load(); i == nil || i.Fase != descargas.EnCola || i.Total != 1234 || i.Puesto != -1 {
		t.Fatalf("primer aviso = %+v", i)
	}
	if _, err := os.Stat(filepath.Dir(local)); err != nil {
		t.Fatalf("no se creó la carpeta: %v", err)
	}
}

func TestDescargarRealCarpetaImposibleDaDisk(t *testing.T) {
	m, _, _ := nuevoMotorReal(t, servirAceptando)
	if _, err := m.Conectar(context.Background(), "u", "p", 2234, plazoPrueba); err != nil {
		t.Fatal(err)
	}
	fichero := filepath.Join(t.TempDir(), "soy-un-fichero")
	if err := os.WriteFile(fichero, nil, 0o644); err != nil {
		t.Fatal(err)
	}
	_, err := m.Descargar(context.Background(), PeticionDescarga{Usuario: "otro", Ruta: "x", Local: filepath.Join(fichero, "a", "b.flac"), Tamano: 1},
		func(descargas.Instantanea) {})
	comprobarFallo(t, err, codigoDisco)
}

// --- cierre ---

func TestFinDeEntradaCancelaTodoYCierraMotor(t *testing.T) {
	empezada := make(chan struct{})
	motor := &motorFalso{descargar: func(ctx context.Context, _ PeticionDescarga, _ func(descargas.Instantanea)) (int64, error) {
		close(empezada)
		<-ctx.Done()
		return 0, ctx.Err()
	}}
	a := nuevoArnes(t, motor)
	a.conectar()
	a.enviar(`{"id":3,"op":"download","user":"u","path":"x","local":"y","size":1}`)
	<-empezada
	a.cerrarEntrada()
	comprobarError(t, a.leer(), 3, codigoCancelada)
	if n := motor.cierres.Load(); n != 1 {
		t.Fatalf("Cerrar llamado %d veces", n)
	}
}

func TestCierreNoEsperaMasDelPlazo(t *testing.T) {
	motor := &motorFalso{bloquear: make(chan struct{})}
	defer close(motor.bloquear)
	p := nuevoPuente(motor, &escritor{destino: io.Discard})
	p.plazoCierre = 20 * time.Millisecond
	fin := make(chan struct{})
	go func() {
		p.servir(strings.NewReader(""))
		close(fin)
	}()
	select {
	case <-fin:
	case <-time.After(plazoPrueba):
		t.Fatal("el cierre se quedó esperando al motor")
	}
}

// --- criterios: binario real ---

func TestBinarioReal(t *testing.T) {
	binario := filepath.Join(t.TempDir(), "joseante-slsk.exe")
	if salida, err := exec.Command("go", "build", "-o", binario, ".").CombinedOutput(); err != nil {
		t.Fatalf("no compila: %v\n%s", err, salida)
	}

	ejecutar := func(t *testing.T, entrada string) (string, error) {
		t.Helper()
		ctx, cancelar := context.WithTimeout(context.Background(), plazoPrueba)
		defer cancelar()
		orden := exec.CommandContext(ctx, binario)
		orden.Stdin = strings.NewReader(entrada)
		var salida bytes.Buffer
		orden.Stdout = &salida
		err := orden.Run()
		return salida.String(), err
	}

	t.Run("cierre de stdin sale con 0", func(t *testing.T) {
		salida, err := ejecutar(t, "")
		if err != nil {
			t.Fatalf("salida con error: %v", err)
		}
		if salida != "" {
			t.Fatalf("stdout = %q", salida)
		}
	})

	t.Run("quit responde y sale con 0", func(t *testing.T) {
		// La orden tras quit no debe atenderse.
		salida, err := ejecutar(t, `{"id":5,"op":"quit"}`+"\n"+`{"id":6,"op":"cancel","target":1}`+"\n")
		if err != nil {
			t.Fatalf("salida con error: %v", err)
		}
		if strings.TrimSpace(salida) != `{"id":5,"ok":true}` {
			t.Fatalf("stdout = %q", salida)
		}
	})

	t.Run("quit sin stdin cerrado sale con 0", func(t *testing.T) {
		ctx, cancelar := context.WithTimeout(context.Background(), plazoPrueba)
		defer cancelar()
		orden := exec.CommandContext(ctx, binario)
		stdin, err := orden.StdinPipe()
		if err != nil {
			t.Fatal(err)
		}
		defer stdin.Close()
		stdout, err := orden.StdoutPipe()
		if err != nil {
			t.Fatal(err)
		}
		if err := orden.Start(); err != nil {
			t.Fatal(err)
		}
		if _, err := io.WriteString(stdin, `{"id":5,"op":"quit"}`+"\n"); err != nil {
			t.Fatal(err)
		}
		linea, err := bufio.NewReader(stdout).ReadString('\n')
		if err != nil || strings.TrimSpace(linea) != `{"id":5,"ok":true}` {
			t.Fatalf("línea = %q, %v", linea, err)
		}
		if err := orden.Wait(); err != nil {
			t.Fatalf("salida con error: %v", err)
		}
	})

	t.Run("JSON inválido y órdenes sin connect siguen vivos", func(t *testing.T) {
		salida, err := ejecutar(t, "{mal\n"+
			`{"id":1,"op":"search","query":"q","seconds":1,"variants":false,"quality":"flac"}`+"\n"+
			`{"id":2,"op":"download","user":"u","path":"x","local":"y","size":1}`+"\n")
		if err != nil {
			t.Fatalf("salida con error: %v", err)
		}
		lineas := strings.Split(strings.TrimSpace(salida), "\n")
		if len(lineas) != 3 {
			t.Fatalf("stdout = %q", salida)
		}
		for i, codigo := range []string{codigoPeticion, codigoNoConectado, codigoNoConectado} {
			var r map[string]any
			if err := json.Unmarshal([]byte(lineas[i]), &r); err != nil {
				t.Fatalf("línea %q: %v", lineas[i], err)
			}
			comprobarError(t, r, float64(i), codigo)
		}
	})
}

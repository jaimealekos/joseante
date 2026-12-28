package busqueda

import (
	"context"
	"errors"
	"fmt"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
	"joseante/slskpuente/soulseek/red"
)

// agilizar acorta las cadencias internas mientras dura la prueba.
func agilizar(t *testing.T) {
	t.Helper()
	rr, rc := revisionRecogida, revisionCaducidad
	revisionRecogida, revisionCaducidad = time.Millisecond, time.Millisecond
	t.Cleanup(func() {
		revisionRecogida, revisionCaducidad = rr, rc
	})
}

// servidorFalso guarda los FileSearch que se le mandan.
type servidorFalso struct {
	mu       sync.Mutex
	enviados []protocolo.FileSearch
	err      error
}

func (s *servidorFalso) Enviar(m protocolo.Mensaje) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.err != nil {
		return s.err
	}
	fs, ok := m.(protocolo.FileSearch)
	if !ok {
		return fmt.Errorf("mensaje inesperado: %T", m)
	}
	s.enviados = append(s.enviados, fs)
	return nil
}

func (s *servidorFalso) lista() []protocolo.FileSearch {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]protocolo.FileSearch(nil), s.enviados...)
}

func (s *servidorFalso) total() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.enviados)
}

// peersFalso entrega un canal que la prueba llena a mano.
type peersFalso struct {
	ch  chan red.MensajeDePeer
	una sync.Once
}

func nuevoPeersFalso() *peersFalso {
	return &peersFalso{ch: make(chan red.MensajeDePeer, 8)}
}

func (p *peersFalso) Suscribir(codigos ...uint32) (<-chan red.MensajeDePeer, func()) {
	return p.ch, func() { p.una.Do(func() { close(p.ch) }) }
}

func (p *peersFalso) responder(t *testing.T, m red.MensajeDePeer) {
	t.Helper()
	select {
	case p.ch <- m:
	case <-time.After(2 * time.Second):
		t.Fatal("la recogida no leyó la respuesta")
	}
}

// montar crea el Buscador con dobles y lo arranca, con limpieza automática.
func montar(t *testing.T, o Opciones) (*Buscador, *servidorFalso, *peersFalso) {
	t.Helper()
	srv := &servidorFalso{}
	prs := nuevoPeersFalso()
	o.Servidor = srv
	o.Peers = prs
	b := Nuevo(o)
	ctx, cancelar := context.WithCancel(context.Background())
	b.Arrancar(ctx)
	t.Cleanup(func() {
		cancelar()
		b.Cerrar()
	})
	return b, srv, prs
}

// esperarA repite la condición hasta que se cumple o pasa el plazo.
func esperarA(t *testing.T, descripcion string, cond func() bool) {
	t.Helper()
	limite := time.Now().Add(3 * time.Second)
	for time.Now().Before(limite) {
		if cond() {
			return
		}
		time.Sleep(2 * time.Millisecond)
	}
	t.Fatalf("timeout esperando: %s", descripcion)
}

// fichero arma un fichero de respuesta con la ruta dada.
func fichero(ruta string) protocolo.Fichero {
	return protocolo.Fichero{Ruta: ruta, Tamano: 1000, Extension: "flac"}
}

// respuesta arma un MensajeDePeer con un FileSearchResponse.
func respuesta(usuario string, token uint32, rutas ...string) red.MensajeDePeer {
	files := make([]protocolo.Fichero, 0, len(rutas))
	for _, r := range rutas {
		files = append(files, fichero(r))
	}
	return red.MensajeDePeer{
		Usuario: usuario,
		Mensaje: protocolo.FileSearchResponse{
			Usuario: usuario, Token: token, Ficheros: files,
			SlotLibre: true, Velocidad: 1000, Cola: 2,
		},
	}
}

func TestLanzarEnviaPrimera(t *testing.T) {
	agilizar(t)
	b, srv, _ := montar(t, Opciones{Duracion: time.Hour})

	id, err := b.Lanzar("x y")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	if len(id) != 16 {
		t.Errorf("id = %q, se esperaban 16 caracteres", id)
	}
	esperarA(t, "el FileSearch llega", func() bool { return srv.total() == 1 })
	enviado := srv.lista()[0]
	if enviado.Consulta != "x y" || enviado.Token == 0 {
		t.Errorf("FileSearch = %+v, se esperaba consulta \"x y\" y token no nulo", enviado)
	}

	if _, err := b.Lanzar("  ...  "); !errors.Is(err, ErrVacia) {
		t.Errorf("Lanzar(\"...\") = %v, se esperaba ErrVacia", err)
	}
	if srv.total() != 1 {
		t.Errorf("se enviaron %d búsquedas, se esperaba 1", srv.total())
	}

	inst, err := b.Ver(id)
	if err != nil {
		t.Fatalf("Ver: %v", err)
	}
	if inst.Consulta != "x y" || inst.Terminada || len(inst.Enviadas) != 1 || inst.Enviadas[0] != "x y" {
		t.Errorf("Ver = %+v, no cuadra", inst)
	}
}

func TestLanzarEnvioFallido(t *testing.T) {
	agilizar(t)
	b, srv, _ := montar(t, Opciones{Duracion: time.Hour})
	srv.mu.Lock()
	srv.err = errors.New("sesión caída")
	srv.mu.Unlock()

	_, err := b.Lanzar("x y")
	if err == nil || !strings.Contains(err.Error(), "No se pudo lanzar la búsqueda") {
		t.Fatalf("Lanzar = %v, se esperaba error envuelto", err)
	}
	if srv.total() != 0 {
		t.Errorf("se guardó una búsqueda pese al fallo")
	}
}

func TestRespuestaYPrivados(t *testing.T) {
	agilizar(t)
	b, srv, prs := montar(t, Opciones{Duracion: time.Hour})
	id, err := b.Lanzar("x y")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	esperarA(t, "el FileSearch llega", func() bool { return srv.total() == 1 })
	token := srv.lista()[0].Token

	// Un fichero en Privados no entra.
	prs.responder(t, red.MensajeDePeer{
		Usuario: "u",
		Mensaje: protocolo.FileSearchResponse{
			Usuario:  "u",
			Token:    token,
			Ficheros: []protocolo.Fichero{fichero(`@@x\a.flac`), fichero(`@@x\b.flac`)},
			Privados: []protocolo.Fichero{fichero(`@@x\privado.flac`)},
		},
	})
	esperarA(t, "la respuesta se guarda", func() bool {
		inst, err := b.Ver(id)
		return err == nil && inst.Respuestas == 1
	})
	inst, _ := b.Ver(id)
	if len(inst.Resultados) != 1 || len(inst.Resultados[0].Ficheros) != 2 {
		t.Fatalf("Resultados = %+v, se esperaban 2 ficheros", inst.Resultados)
	}

	// Token desconocido: no cambia nada.
	prs.responder(t, respuesta("otro", token+9999, `@@x\z.flac`))
	time.Sleep(30 * time.Millisecond)
	if inst2, _ := b.Ver(id); len(inst2.Resultados) != 1 {
		t.Errorf("un token desconocido añadió resultados: %+v", inst2.Resultados)
	}
}

func TestVarianteEscalonada(t *testing.T) {
	agilizar(t)
	b, srv, prs := montar(t, Opciones{Duracion: time.Hour, EsperaVariante: 20 * time.Millisecond, MinRespuestas: 5})
	id, err := b.Lanzar("The Beatles Abbey Road")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	esperarA(t, "llega la segunda variante", func() bool { return srv.total() >= 2 })
	primera, segunda := srv.lista()[0], srv.lista()[1]
	if segunda.Token == primera.Token {
		t.Errorf("la segunda variante reutiliza el token %d", primera.Token)
	}
	if segunda.Consulta != "beatles abbey road" {
		t.Errorf("segunda consulta = %q, se esperaba \"beatles abbey road\"", segunda.Consulta)
	}

	// Una respuesta con el token nuevo cuenta en la misma búsqueda.
	prs.responder(t, respuesta("u", segunda.Token, `@@x\song.flac`))
	esperarA(t, "la respuesta de la variante cuenta", func() bool {
		inst, err := b.Ver(id)
		return err == nil && inst.Respuestas == 1
	})
}

func TestMinRespuestasFrenaVariante(t *testing.T) {
	agilizar(t)
	b, srv, prs := montar(t, Opciones{Duracion: time.Hour, EsperaVariante: 40 * time.Millisecond, MinRespuestas: 1})
	if _, err := b.Lanzar("The Beatles Abbey Road"); err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	esperarA(t, "el FileSearch llega", func() bool { return srv.total() == 1 })
	prs.responder(t, respuesta("u", srv.lista()[0].Token, `@@x\song.flac`))
	time.Sleep(120 * time.Millisecond)
	if srv.total() != 1 {
		t.Errorf("se enviaron %d variantes con MinRespuestas ya cumplido", srv.total())
	}
}

func TestSpam(t *testing.T) {
	agilizar(t)
	b, srv, prs := montar(t, Opciones{Duracion: time.Hour})
	id, err := b.Lanzar("radiohead ok computer")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	esperarA(t, "el FileSearch llega", func() bool { return srv.total() == 1 })
	token := srv.lista()[0].Token

	prs.responder(t, respuesta("bot", token, `@@x\radiohead ok computer.mp3`))
	esperarA(t, "el usuario va a Spam", func() bool {
		inst, err := b.Ver(id)
		return err == nil && len(inst.Spam) == 1
	})
	inst, _ := b.Ver(id)
	if inst.Spam[0] != "bot" || len(inst.Resultados) != 0 || inst.Respuestas != 0 {
		t.Fatalf("Spam = %+v, Resultados = %+v", inst.Spam, inst.Resultados)
	}

	// Una respuesta posterior y limpia del mismo usuario tampoco entra.
	prs.responder(t, respuesta("bot", token, `@@x\limpio.flac`))
	time.Sleep(30 * time.Millisecond)
	if inst2, _ := b.Ver(id); len(inst2.Resultados) != 0 {
		t.Errorf("el usuario en Spam volvió a colar resultados: %+v", inst2.Resultados)
	}
}

func TestDuplicados(t *testing.T) {
	agilizar(t)
	b, srv, prs := montar(t, Opciones{Duracion: time.Hour})
	id, err := b.Lanzar("x y")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	esperarA(t, "el FileSearch llega", func() bool { return srv.total() == 1 })
	token := srv.lista()[0].Token

	prs.responder(t, respuesta("u", token, `@@x\a.flac`, `@@x\b.flac`))
	esperarA(t, "la primera respuesta", func() bool {
		inst, err := b.Ver(id)
		return err == nil && len(inst.Resultados) == 1
	})
	prs.responder(t, respuesta("u", token, `@@x\a.flac`, `@@x\b.flac`, `@@x\c.flac`))
	esperarA(t, "la segunda respuesta añade solo el nuevo", func() bool {
		inst, err := b.Ver(id)
		return err == nil && totalFicheros(inst) == 3
	})
	inst, _ := b.Ver(id)
	if inst.Respuestas != 1 {
		t.Errorf("Respuestas = %d, se esperaba 1", inst.Respuestas)
	}
}

func TestTope(t *testing.T) {
	agilizar(t)
	b, srv, prs := montar(t, Opciones{Duracion: time.Hour, MaxFicheros: 5})
	id, err := b.Lanzar("x y")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	esperarA(t, "el FileSearch llega", func() bool { return srv.total() == 1 })
	token := srv.lista()[0].Token

	prs.responder(t, respuesta("u1", token, `@@x\a.flac`, `@@x\b.flac`, `@@x\c.flac`))
	prs.responder(t, respuesta("u2", token, `@@y\a.flac`, `@@y\b.flac`, `@@y\c.flac`, `@@y\d.flac`))
	esperarA(t, "se alcanza el tope", func() bool {
		inst, err := b.Ver(id)
		return err == nil && totalFicheros(inst) == 5
	})
	inst, _ := b.Ver(id)
	if inst.Descartados != 2 {
		t.Errorf("Descartados = %d, se esperaban 2", inst.Descartados)
	}
	if inst.Respuestas != 2 {
		t.Errorf("Respuestas = %d, se esperaban 2", inst.Respuestas)
	}
}

func TestDuracion(t *testing.T) {
	agilizar(t)
	ctx := context.Background()
	b, srv, prs := montar(t, Opciones{Duracion: 60 * time.Millisecond, EsperaVariante: time.Hour})
	id, err := b.Lanzar("x y")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	esperarA(t, "el FileSearch llega", func() bool { return srv.total() == 1 })
	token := srv.lista()[0].Token

	inst, err := b.Esperar(ctx, id)
	if err != nil {
		t.Fatalf("Esperar: %v", err)
	}
	if !inst.Terminada {
		t.Errorf("la búsqueda no terminó pasada la duración")
	}

	// Una respuesta tardía no cambia nada.
	prs.responder(t, respuesta("u", token, `@@x\tarde.flac`))
	time.Sleep(30 * time.Millisecond)
	if inst2, _ := b.Ver(id); len(inst2.Resultados) != 0 {
		t.Errorf("una respuesta tardía añadió resultados: %+v", inst2.Resultados)
	}
}

// TestDuracionPorDefecto: sin Duracion ni DuracionDe, una búsqueda dura 20 s.
func TestDuracionPorDefecto(t *testing.T) {
	if duracionPorDefecto != 20*time.Second {
		t.Fatalf("duracionPorDefecto = %s, se esperaban 20 s", duracionPorDefecto)
	}
	if b := Nuevo(Opciones{}); b.o.Duracion != 20*time.Second {
		t.Fatalf("Nuevo sin Duracion = %s, se esperaban 20 s", b.o.Duracion)
	}
	if b := Nuevo(Opciones{Duracion: 7 * time.Second}); b.o.Duracion != 7*time.Second {
		t.Fatalf("Nuevo con Duracion = %s, se esperaban 7 s", b.o.Duracion)
	}
}

// TestInstantaneaDaInicioYDuracion: el estado de la búsqueda lleva cuándo
// empezó y cuánto dura, para que el navegador pinte la barra de progreso (T24).
func TestInstantaneaDaInicioYDuracion(t *testing.T) {
	agilizar(t)
	b, _, _ := montar(t, Opciones{Duracion: 7 * time.Second})
	id, err := b.Lanzar("x y")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	inst, err := b.Ver(id)
	if err != nil {
		t.Fatalf("Ver: %v", err)
	}
	if inst.Inicio.IsZero() {
		t.Error("la instantánea no lleva Inicio")
	}
	if inst.Duracion != 7*time.Second {
		t.Errorf("Duracion = %s, quiero 7s", inst.Duracion)
	}
}

// TestDuracionDe comprueba que la duración se consulta en cada Lanzar: un
// cambio del ajuste vale para las búsquedas siguientes sin rehacer el Buscador.
func TestDuracionDe(t *testing.T) {
	agilizar(t)
	ctx, cancelar := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancelar()
	duracion := time.Hour
	b, _, _ := montar(t, Opciones{Duracion: time.Hour, DuracionDe: func() time.Duration { return duracion }})

	larga, err := b.Lanzar("x y")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	duracion = 60 * time.Millisecond
	corta, err := b.Lanzar("z w")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}

	if inst, err := b.Esperar(ctx, corta); err != nil || !inst.Terminada {
		t.Fatalf("la búsqueda corta debía terminar: %+v, %v", inst, err)
	}
	if inst, _ := b.Ver(larga); inst.Terminada {
		t.Errorf("la búsqueda lanzada con la duración larga terminó antes de tiempo")
	}
}

func TestCaducidadYBorrar(t *testing.T) {
	agilizar(t)
	ctx := context.Background()
	b, srv, prs := montar(t, Opciones{Duracion: time.Hour, Caducidad: 40 * time.Millisecond})

	id, err := b.Lanzar("x y")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	esperarA(t, "el FileSearch llega", func() bool { return srv.total() == 1 })
	esperarA(t, "caduca", func() bool {
		_, err := b.Ver(id)
		return errors.Is(err, ErrNoExiste)
	})
	if _, err := b.Esperar(ctx, id); !errors.Is(err, ErrNoExiste) {
		t.Errorf("Esperar de una caducada = %v, se esperaba ErrNoExiste", err)
	}

	// Borrar la quita al momento.
	id2, err := b.Lanzar("a b")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	b.Borrar(id2)
	if _, err := b.Ver(id2); !errors.Is(err, ErrNoExiste) {
		t.Errorf("Ver tras Borrar = %v, se esperaba ErrNoExiste", err)
	}
	prs.responder(t, respuesta("u", 1, `@@x\a.flac`)) // no debe entrar en pánico
}

func TestMaxActivas(t *testing.T) {
	agilizar(t)
	b, srv, _ := montar(t, Opciones{Duracion: 60 * time.Millisecond, MaxActivas: 2})
	id1, err := b.Lanzar("a b")
	if err != nil {
		t.Fatalf("Lanzar 1: %v", err)
	}
	id2, err := b.Lanzar("c d")
	if err != nil {
		t.Fatalf("Lanzar 2: %v", err)
	}
	if _, err := b.Lanzar("e f"); !errors.Is(err, ErrDemasiadas) {
		t.Fatalf("Lanzar 3 = %v, se esperaba ErrDemasiadas", err)
	}
	if srv.total() != 2 {
		t.Errorf("se enviaron %d búsquedas, se esperaban 2", srv.total())
	}

	// Al terminar una, cabe otra.
	esperarA(t, "la primera termina", func() bool {
		inst, err := b.Ver(id1)
		return err == nil && inst.Terminada
	})
	esperarA(t, "la segunda termina", func() bool {
		inst, err := b.Ver(id2)
		return err == nil && inst.Terminada
	})
	if _, err := b.Lanzar("g h"); err != nil {
		t.Errorf("Lanzar tras terminar una = %v", err)
	}
}

func TestActivas(t *testing.T) {
	agilizar(t)
	b, _, _ := montar(t, Opciones{Duracion: 60 * time.Millisecond})

	if n := b.Activas(); n != 0 {
		t.Fatalf("Activas sin búsquedas = %d, se esperaba 0", n)
	}
	id, err := b.Lanzar("a b")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	if n := b.Activas(); n != 1 {
		t.Fatalf("Activas con una búsqueda = %d, se esperaba 1", n)
	}
	esperarA(t, "la búsqueda termina por duración", func() bool {
		inst, err := b.Ver(id)
		return err == nil && inst.Terminada
	})
	if n := b.Activas(); n != 0 {
		t.Fatalf("Activas tras terminar = %d, se esperaba 0", n)
	}
}

func TestEsperarYCerrar(t *testing.T) {
	agilizar(t)
	srv := &servidorFalso{}
	prs := nuevoPeersFalso()
	b := Nuevo(Opciones{Servidor: srv, Peers: prs, Duracion: time.Hour})
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	b.Arrancar(ctx)
	id, err := b.Lanzar("x y")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	go func() {
		time.Sleep(20 * time.Millisecond)
		b.Cerrar()
	}()
	inst, err := b.Esperar(ctx, id)
	if err != nil {
		t.Fatalf("Esperar tras Cerrar: %v", err)
	}
	if !inst.Terminada {
		t.Errorf("Cerrar no terminó la búsqueda")
	}
}

func TestCerrarDejaCeroGorrutinas(t *testing.T) {
	agilizar(t)
	base := runtime.NumGoroutine()
	srv := &servidorFalso{}
	prs := nuevoPeersFalso()
	b := Nuevo(Opciones{Servidor: srv, Peers: prs, Duracion: time.Hour})
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	b.Arrancar(ctx)
	if _, err := b.Lanzar("x y"); err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	time.Sleep(20 * time.Millisecond)
	b.Cerrar()
	esperarA(t, "las gorrutinas propias se paran", func() bool {
		return runtime.NumGoroutine() <= base
	})
}

func TestLanzarTrasCerrar(t *testing.T) {
	agilizar(t)
	srv := &servidorFalso{}
	prs := nuevoPeersFalso()
	b := Nuevo(Opciones{Servidor: srv, Peers: prs, Duracion: time.Hour})
	ctx, cancelar := context.WithCancel(context.Background())
	defer cancelar()
	b.Arrancar(ctx)
	if _, err := b.Lanzar("a b"); err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	b.Cerrar()
	if _, err := b.Lanzar("c d"); !errors.Is(err, ErrCerrado) {
		t.Errorf("Lanzar tras Cerrar = %v, se esperaba ErrCerrado", err)
	}
}

// totalFicheros suma los ficheros guardados en todos los resultados.
func totalFicheros(inst Instantanea) int {
	total := 0
	for _, r := range inst.Resultados {
		total += len(r.Ficheros)
	}
	return total
}

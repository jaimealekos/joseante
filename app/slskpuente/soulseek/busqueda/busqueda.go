// Lanza búsquedas de Soulseek, recoge las respuestas que llegan por conexiones
// P durante sesenta segundos, manda variantes de la consulta si llegan pocas,
// filtra el eco de los robots de spam y guarda los resultados crudos con tope
// hasta que caducan.
//
// No puntúa: entrega []protocolo.Resultado crudos para que slsk-puntuacion los
// agrupe. Entrega los resultados a soulseek-trabajos y soulseek-rutas.
package busqueda

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"log"
	"strings"
	"sync"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
	"joseante/slskpuente/soulseek/red"
)

// Valores por defecto de Opciones (core/tuning.rs y core/config.rs de vespers).
const (
	duracionPorDefecto       = 20 * time.Second
	esperaVariantePorDefecto = 8 * time.Second
	minRespuestasPorDefecto  = 5
	caducidadPorDefecto      = 30 * time.Minute
	maxFicherosPorDefecto    = 10_000
	maxPorUsuarioPorDefecto  = 2_000
	maxActivasPorDefecto     = 20
)

// Tamano del id de búsqueda: 8 bytes → 16 caracteres hexadecimales.
const bytesID = 8

// Cadencias internas de revisión. Son variables para que las pruebas las
// acorten; en producción son un segundo y un minuto.
var (
	revisionRecogida  = time.Second // variantes y terminación
	revisionCaducidad = time.Minute // barrido de caducidad
)

// Servidor es lo que se necesita de la sesión (*sesion.Sesion lo cumple).
type Servidor interface {
	Enviar(m protocolo.Mensaje) error
}

// Peers es lo que se necesita de la red (*red.Red lo cumple).
type Peers interface {
	Suscribir(codigos ...uint32) (<-chan red.MensajeDePeer, func())
}

// Opciones configura el Buscador. Los campos a cero toman su valor por defecto.
type Opciones struct {
	Servidor Servidor
	Peers    Peers

	Duracion       time.Duration        // 0 = 20 s recogiendo desde Lanzar
	DuracionDe     func() time.Duration // nil = Duracion; si no, se consulta en cada Lanzar (ajuste vivo); <= 0 = Duracion
	EsperaVariante time.Duration        // 0 = 8 s entre una variante y la revisión de la siguiente
	MinRespuestas  int                  // 0 = 5: con menos usuarios distintos, se manda la siguiente variante
	Caducidad      time.Duration        // 0 = 30 min desde Lanzar: se borra entera
	MaxFicheros    int                  // 0 = 10 000 ficheros guardados por búsqueda
	MaxPorUsuario  int                  // 0 = 2 000 de ellos de un mismo usuario
	MaxActivas     int                  // 0 = 20 búsquedas recogiendo a la vez
	Ahora          func() time.Time     // nil = time.Now
}

// Instantanea es la foto pública de una búsqueda.
type Instantanea struct {
	ID          string
	Consulta    string
	Enviadas    []string
	Terminada   bool
	Respuestas  int
	Resultados  []protocolo.Resultado
	Descartados int
	Spam        []string
	Inicio      time.Time
	Duracion    time.Duration // cuánto recoge respuestas, para la barra de progreso (T24)
}

// Errores de la búsqueda.
var (
	ErrVacia      = errors.New("la búsqueda está vacía")
	ErrDemasiadas = errors.New("hay demasiadas búsquedas en marcha")
	ErrNoExiste   = errors.New("esa búsqueda no existe o ya caducó")
	ErrCerrado    = errors.New("el buscador está cerrado")
)

// busqueda es el estado privado de una búsqueda en curso. Todo él queda bajo el
// cerrojo del Buscador.
type busqueda struct {
	id       string
	consulta string
	plegada  string // Plegar(consulta), calculada al crear la búsqueda
	inicio   time.Time
	duracion time.Duration // cuánto recoge respuestas, fijada al lanzarla

	variantes []string  // todas las variantes calculadas
	enviadas  []string  // variantes ya mandadas, en orden
	siguiente int       // índice de la próxima variante a considerar
	ultimo    time.Time // momento de la última variante enviada

	terminada bool
	fin       chan struct{} // se cierra al terminar o al olvidarla

	tokens map[uint32]struct{} // tokens vivos de esta búsqueda

	spamUsuario map[string]bool
	spam        []string

	vistos      map[string]bool // (usuario, ruta) ya guardados
	usuarios    map[string]bool // usuarios distintos con algo guardado
	ficheros    int             // ficheros guardados
	porUsuario  map[string]int  // ficheros guardados de cada usuario
	resultados  []protocolo.Resultado
	respuestas  int
	descartados int
	llegadas    int // FileSearchResponse con un token suyo, antes de filtrar
}

// Buscador reúne las búsquedas vivas.
type Buscador struct {
	o Opciones

	mu        sync.Mutex
	busquedas map[string]*busqueda
	tokens    map[uint32]*busqueda
	baja      func()
	arrancado bool
	cerrado   bool
	hecho     chan struct{}
	wg        sync.WaitGroup
	ajenas    int // respuestas con un token que no es de ninguna búsqueda viva
}

// Nuevo crea el Buscador y rellena los valores por defecto.
func Nuevo(o Opciones) *Buscador {
	if o.Duracion <= 0 {
		o.Duracion = duracionPorDefecto
	}
	if o.EsperaVariante <= 0 {
		o.EsperaVariante = esperaVariantePorDefecto
	}
	if o.MinRespuestas <= 0 {
		o.MinRespuestas = minRespuestasPorDefecto
	}
	if o.Caducidad <= 0 {
		o.Caducidad = caducidadPorDefecto
	}
	if o.MaxFicheros <= 0 {
		o.MaxFicheros = maxFicherosPorDefecto
	}
	if o.MaxPorUsuario <= 0 {
		o.MaxPorUsuario = maxPorUsuarioPorDefecto
	}
	if o.MaxActivas <= 0 {
		o.MaxActivas = maxActivasPorDefecto
	}
	if o.Ahora == nil {
		o.Ahora = time.Now
	}
	return &Buscador{
		o:         o,
		busquedas: make(map[string]*busqueda),
		tokens:    make(map[uint32]*busqueda),
		hecho:     make(chan struct{}),
	}
}

// Arrancar se suscribe a PeerFileSearchResponse en Peers y lanza las gorrutinas
// de recogida y de revisión. Termina con ctx o Cerrar.
func (b *Buscador) Arrancar(ctx context.Context) {
	b.mu.Lock()
	if b.cerrado || b.arrancado {
		b.mu.Unlock()
		return
	}
	b.arrancado = true
	canal, baja := b.o.Peers.Suscribir(protocolo.PeerFileSearchResponse)
	b.baja = baja
	b.wg.Add(3)
	b.mu.Unlock()

	go b.consumir(ctx, canal)
	go b.revisarBucle(ctx)
	go b.barrerBucle(ctx)
	// Al cancelarse el contexto, se cierra el buscador para terminar las
	// búsquedas vivas. No entra en el WaitGroup: Cerrar lo esperaría a él.
	go func() {
		select {
		case <-ctx.Done():
			b.cerrar()
		case <-b.hecho:
		}
	}()
}

// consumir atiende las respuestas de peer hasta que se cancela ctx, se cierra
// el canal o se llama a Cerrar.
func (b *Buscador) consumir(ctx context.Context, canal <-chan red.MensajeDePeer) {
	defer b.wg.Done()
	for {
		select {
		case <-ctx.Done():
			return
		case <-b.hecho:
			return
		case mensaje, ok := <-canal:
			if !ok {
				return
			}
			b.recibir(mensaje)
		}
	}
}

// recibir guarda la respuesta de peer si su token sigue vivo. Todo el trabajo
// va bajo el cerrojo; nunca se manda nada a la sesión desde aquí.
func (b *Buscador) recibir(mensaje red.MensajeDePeer) {
	respuesta, ok := mensaje.Mensaje.(protocolo.FileSearchResponse)
	if !ok {
		return
	}
	usuario := respuesta.Usuario

	b.mu.Lock()
	defer b.mu.Unlock()

	bs := b.tokens[respuesta.Token]
	if bs == nil || bs.terminada {
		b.ajenas++
		return
	}
	bs.llegadas++
	// Una respuesta posterior a la duración se descarta sin esperar al tick.
	if b.o.Ahora().Sub(bs.inicio) >= bs.duracion {
		b.terminar(bs)
		return
	}
	if bs.spamUsuario[usuario] {
		return
	}

	// Spam: cualquier fichero eco descarta la respuesta entera.
	for _, fichero := range respuesta.Ficheros {
		if EsEco(fichero.Ruta, bs.plegada) {
			bs.spamUsuario[usuario] = true
			bs.spam = append(bs.spam, usuario)
			return
		}
	}

	// Duplicados: se descartan los (usuario, ruta) ya guardados y los que se
	// repiten dentro de la propia respuesta.
	vistos := make(map[string]bool, len(respuesta.Ficheros))
	var unicos []protocolo.Fichero
	for _, fichero := range respuesta.Ficheros {
		clave := usuario + "\x00" + fichero.Ruta
		if bs.vistos[clave] || vistos[clave] {
			continue
		}
		vistos[clave] = true
		unicos = append(unicos, fichero)
	}
	if len(unicos) == 0 {
		return
	}

	// Topes: lo que no cabe se cuenta como descartado; solo los aceptados
	// quedan apuntados en vistos, que es el tope real de memoria. El cupo por
	// usuario impide que uno solo llene la búsqueda entera.
	caben := min(b.o.MaxFicheros-bs.ficheros, b.o.MaxPorUsuario-bs.porUsuario[usuario])
	if caben < 0 {
		caben = 0
	}
	aceptados := unicos
	if len(aceptados) > caben {
		aceptados = aceptados[:caben]
	}
	bs.descartados += len(unicos) - len(aceptados)
	if len(aceptados) == 0 {
		return
	}
	for _, fichero := range aceptados {
		bs.vistos[usuario+"\x00"+fichero.Ruta] = true
	}

	bs.resultados = append(bs.resultados, protocolo.Resultado{
		Usuario:   usuario,
		Ficheros:  aceptados,
		SlotLibre: respuesta.SlotLibre,
		Velocidad: int(respuesta.Velocidad),
		Cola:      int(respuesta.Cola),
	})
	bs.ficheros += len(aceptados)
	bs.porUsuario[usuario] += len(aceptados)
	if !bs.usuarios[usuario] {
		bs.usuarios[usuario] = true
		bs.respuestas++
	}
}

// revisarBucle revisa las variantes y la terminación cada revisionRecogida.
func (b *Buscador) revisarBucle(ctx context.Context) {
	defer b.wg.Done()
	ticker := time.NewTicker(revisionRecogida)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-b.hecho:
			return
		case <-ticker.C:
			b.revisar()
		}
	}
}

// revisar manda la siguiente variante de cada búsqueda que lo necesite y
// termina las que ya cumplieron su duración. Envía fuera del cerrojo.
func (b *Buscador) revisar() {
	type envio struct {
		token    uint32
		consulta string
	}
	ahora := b.o.Ahora()

	var envios []envio
	b.mu.Lock()
	for _, bs := range b.busquedas {
		if bs.terminada {
			continue
		}
		if ahora.Sub(bs.inicio) >= bs.duracion {
			b.terminar(bs)
			continue
		}
		if bs.siguiente >= len(bs.variantes) || bs.respuestas >= b.o.MinRespuestas {
			continue
		}
		if ahora.Sub(bs.ultimo) < b.o.EsperaVariante {
			continue
		}
		token := protocolo.NuevoToken()
		consulta := bs.variantes[bs.siguiente]
		bs.tokens[token] = struct{}{}
		b.tokens[token] = bs
		bs.siguiente++
		bs.ultimo = ahora
		envios = append(envios, envio{token: token, consulta: consulta})
	}
	b.mu.Unlock()

	for _, e := range envios {
		if err := b.o.Servidor.Enviar(protocolo.FileSearch{Token: e.token, Consulta: e.consulta}); err != nil {
			log.Printf("busqueda: no se pudo enviar la variante %q: %v", e.consulta, err)
			// El token no llegó a usarse: se suelta.
			b.mu.Lock()
			if bs := b.tokens[e.token]; bs != nil {
				delete(b.tokens, e.token)
				delete(bs.tokens, e.token)
			}
			b.mu.Unlock()
			continue
		}
		// Enviadas solo cuenta lo que de verdad salió.
		b.mu.Lock()
		if bs := b.tokens[e.token]; bs != nil {
			bs.enviadas = append(bs.enviadas, e.consulta)
		}
		b.mu.Unlock()
	}
}

// barrerBucle barre las búsquedas caducadas cada revisionCaducidad.
func (b *Buscador) barrerBucle(ctx context.Context) {
	defer b.wg.Done()
	ticker := time.NewTicker(revisionCaducidad)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-b.hecho:
			return
		case <-ticker.C:
			b.barrer()
		}
	}
}

// barrer olvida las búsquedas que pasaron de Caducidad.
func (b *Buscador) barrer() {
	ahora := b.o.Ahora()
	b.mu.Lock()
	defer b.mu.Unlock()
	for _, bs := range b.busquedas {
		if ahora.Sub(bs.inicio) >= b.o.Caducidad {
			b.olvidar(bs)
		}
	}
}

// Lanzar crea la búsqueda, manda la primera variante y devuelve su id.
func (b *Buscador) Lanzar(consulta string) (string, error) {
	return b.lanzar(consulta, Variantes(consulta))
}

// LanzarLibre crea una búsqueda de texto libre: una sola consulta, la que
// escribió el usuario, sin variantes.
func (b *Buscador) LanzarLibre(consulta string) (string, error) {
	texto := strings.TrimSpace(consulta)
	if texto == "" {
		return b.lanzar(consulta, nil)
	}
	return b.lanzar(texto, []string{texto})
}

// lanzar es lo común de Lanzar y LanzarLibre.
func (b *Buscador) lanzar(consulta string, variantes []string) (string, error) {
	if len(variantes) == 0 {
		return "", fmt.Errorf("%w: escribe artista o disco", ErrVacia)
	}

	ahora := b.o.Ahora()
	duracion := b.o.Duracion
	if b.o.DuracionDe != nil {
		if d := b.o.DuracionDe(); d > 0 {
			duracion = d
		}
	}
	b.mu.Lock()
	if b.cerrado {
		b.mu.Unlock()
		return "", ErrCerrado
	}
	// Mismo criterio que la instantánea: una búsqueda cuya duración ya pasó no
	// cuenta aunque el tick de revisión aún no la haya marcado.
	activas := b.activas(ahora)
	if activas >= b.o.MaxActivas {
		tope := b.o.MaxActivas
		b.mu.Unlock()
		return "", fmt.Errorf("%w (%d): espera a que acaben", ErrDemasiadas, tope)
	}

	id, err := nuevoID()
	if err != nil {
		b.mu.Unlock()
		return "", err
	}
	token := protocolo.NuevoToken()
	bs := &busqueda{
		id:          id,
		consulta:    consulta,
		plegada:     Plegar(consulta),
		inicio:      ahora,
		duracion:    duracion,
		variantes:   variantes,
		siguiente:   len(variantes), // bloquea el envío de variantes hasta registrar la primera
		ultimo:      ahora,
		fin:         make(chan struct{}),
		tokens:      map[uint32]struct{}{token: {}},
		spamUsuario: make(map[string]bool),
		vistos:      make(map[string]bool),
		porUsuario:  make(map[string]int),
		usuarios:    make(map[string]bool),
	}
	b.busquedas[id] = bs
	b.tokens[token] = bs
	b.mu.Unlock()

	// El envío va fuera del cerrojo.
	if err := b.o.Servidor.Enviar(protocolo.FileSearch{Token: token, Consulta: variantes[0]}); err != nil {
		b.mu.Lock()
		b.olvidar(bs)
		b.mu.Unlock()
		return "", fmt.Errorf("No se pudo lanzar la búsqueda: %w", err)
	}
	// Enviadas solo cuenta lo que de verdad salió.
	b.mu.Lock()
	bs.enviadas = append(bs.enviadas, variantes[0])
	bs.siguiente = 1
	b.mu.Unlock()
	log.Printf("[soulseek/busqueda] «%s» enviada al servidor (%d variantes, escucha %s)", variantes[0], len(variantes), duracion)
	return id, nil
}

// Activas dice cuántas búsquedas siguen vivas (no terminadas y dentro de su
// duración): el mismo criterio que el tope de Lanzar. Lo usa el vigilante de
// Hit&Run para no desconectar con una búsqueda en marcha.
func (b *Buscador) Activas() int {
	ahora := b.o.Ahora()
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.activas(ahora)
}

// activas cuenta las búsquedas vivas. Hay que tener el cerrojo.
func (b *Buscador) activas(ahora time.Time) int {
	n := 0
	for _, bs := range b.busquedas {
		if !bs.terminada && ahora.Sub(bs.inicio) < bs.duracion {
			n++
		}
	}
	return n
}

// Ver devuelve una copia del estado de la búsqueda.
func (b *Buscador) Ver(id string) (Instantanea, error) {
	ahora := b.o.Ahora()
	b.mu.Lock()
	defer b.mu.Unlock()
	bs, ok := b.busquedas[id]
	if !ok {
		return Instantanea{}, fmt.Errorf("%w: %s", ErrNoExiste, id)
	}
	return bs.instantanea(ahora), nil
}

// Esperar bloquea hasta que la búsqueda termine, se olvide o se cancele ctx.
func (b *Buscador) Esperar(ctx context.Context, id string) (Instantanea, error) {
	b.mu.Lock()
	bs, ok := b.busquedas[id]
	b.mu.Unlock()
	if !ok {
		return Instantanea{}, fmt.Errorf("%w: %s", ErrNoExiste, id)
	}

	select {
	case <-ctx.Done():
		return Instantanea{}, ctx.Err()
	case <-bs.fin:
	}
	return b.Ver(id)
}

// Borrar la olvida; sus tokens dejan de aceptar respuestas. Id desconocido: nada.
func (b *Buscador) Borrar(id string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if bs, ok := b.busquedas[id]; ok {
		b.olvidar(bs)
	}
}

// Cerrar da de baja la suscripción, termina todas y para las gorrutinas.
func (b *Buscador) Cerrar() {
	b.cerrar()
	b.wg.Wait()
}

// cerrar hace el trabajo de Cerrar sin esperar a las gorrutinas; así puede
// llamarlo la que vigila el contexto sin bloquearse consigo misma.
func (b *Buscador) cerrar() {
	b.mu.Lock()
	if b.cerrado {
		b.mu.Unlock()
		return
	}
	b.cerrado = true
	close(b.hecho)
	for _, bs := range b.busquedas {
		b.terminar(bs)
	}
	baja := b.baja
	b.mu.Unlock()

	if baja != nil {
		baja()
	}
}

// terminar marca la búsqueda como terminada, olvida sus tokens y despierta a
// quien espere. Hay que tener el cerrojo.
func (b *Buscador) terminar(bs *busqueda) {
	if bs.terminada {
		return
	}
	bs.terminada = true
	// Rastro de cada búsqueda: sin él no se distingue «la red no contesta» de
	// «contesta y lo filtramos» (búsquedas a 0 del 28-10).
	log.Printf("[soulseek/busqueda] «%s» terminada a los %s: %d variantes enviadas, %d respuestas llegadas, %d usuarios útiles, %d spam, %d ficheros descartados; respuestas sin búsqueda viva desde el arranque: %d",
		bs.consulta, b.o.Ahora().Sub(bs.inicio).Round(time.Second), len(bs.enviadas), bs.llegadas, bs.respuestas, len(bs.spam), bs.descartados, b.ajenas)
	for token := range bs.tokens {
		delete(b.tokens, token)
	}
	bs.tokens = nil
	close(bs.fin)
}

// olvidar termina la búsqueda y la saca del mapa. Hay que tener el cerrojo.
func (b *Buscador) olvidar(bs *busqueda) {
	b.terminar(bs)
	delete(b.busquedas, bs.id)
}

// instantanea construye la foto copiando las listas y compartiendo los
// Resultado ya guardados. Marca Terminada si ya pasó la duración, sin esperar
// al tick de revisión.
func (bs *busqueda) instantanea(ahora time.Time) Instantanea {
	inst := Instantanea{
		ID:          bs.id,
		Consulta:    bs.consulta,
		Terminada:   bs.terminada || ahora.Sub(bs.inicio) >= bs.duracion,
		Respuestas:  bs.respuestas,
		Descartados: bs.descartados,
		Inicio:      bs.inicio,
		Duracion:    bs.duracion,
	}
	inst.Enviadas = append([]string(nil), bs.enviadas...)
	inst.Spam = append([]string(nil), bs.spam...)
	inst.Resultados = append([]protocolo.Resultado(nil), bs.resultados...)
	return inst
}

// nuevoID genera 16 caracteres hexadecimales de crypto/rand.
func nuevoID() (string, error) {
	var bytes [bytesID]byte
	if _, err := rand.Read(bytes[:]); err != nil {
		return "", fmt.Errorf("No se pudo generar el id de la búsqueda: %w", err)
	}
	return hex.EncodeToString(bytes[:]), nil
}

// El gestor de descargas mantiene una gorrutina por fichero, reparte los
// mensajes de peer que llegan por la Red y atiende la petición de contenido de
// una carpeta. No comparte nada ni importa slsk-sesion: la red entra por la
// interfaz Red.
package descargas

import (
	"context"
	"errors"
	"fmt"
	"math/rand/v2"
	"sync"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
	"joseante/slskpuente/soulseek/red"
)

// Errores públicos.
var (
	ErrRepetida     = errors.New("ese fichero ya se está descargando de ese usuario")
	ErrCerrado      = errors.New("el gestor de descargas está cerrado")
	ErrSinRespuesta = errors.New("el usuario no mandó la lista de la carpeta")
)

// Red es lo que se necesita de slsk-red (*red.Red lo cumple).
type Red interface {
	Enviar(ctx context.Context, usuario string, m protocolo.Mensaje) error
	Suscribir(codigos ...uint32) (<-chan red.MensajeDePeer, func())
	EsperarFichero(usuario string, token uint32) (<-chan red.ConexionFichero, func(), error)
	FaseConexion(usuario string) red.FaseConexion
}

// Valores por defecto de Opciones (core/tuning.rs:173-222; core/config.rs:416).
const (
	esperaFPorDefecto        = 60 * time.Second
	atascoPorDefecto         = 90 * time.Second
	reintentoBasePorDefecto  = 30 * time.Second
	reintentoTopePorDefecto  = 30 * time.Minute
	maxReintentosPorDefecto  = 12
	sondeoColaPorDefecto     = 5 * time.Minute
	variacionColaPorDefecto  = 30 * time.Second
	esperaCarpetaPorDefecto  = 30 * time.Second
	sondeoReanudarPorDefecto = 2 * time.Second
	sondeoConexionPorDefecto = time.Second
	trozoPorDefecto          = 64 << 10
)

// MaxTamanoFicheroPorDefecto es el tope de bytes de un fichero descargado: cabe
// de sobra cualquier disco en un solo FLAC o una imagen de disco en alta
// resolución, y corta a quien manda datos sin fin.
const MaxTamanoFicheroPorDefecto int64 = 32 << 30

// Opciones configura el gestor. Los campos de tiempo e enteros a cero usan el
// valor por defecto documentado.
type Opciones struct {
	Red Red
	// 0 = valor por defecto (core/tuning.rs:173-222; core/config.rs:416).
	EsperaF        time.Duration    // 60 s: de aceptar la oferta a recibir la F
	Atasco         time.Duration    // 90 s sin bytes con la F abierta
	ReintentoBase  time.Duration    // 30 s
	ReintentoTope  time.Duration    // 30 min
	MaxReintentos  int              // 12
	SondeoCola     time.Duration    // 5 min entre PlaceInQueueRequest
	VariacionCola  time.Duration    // ± 30 s sobre SondeoCola
	EsperaCarpeta  time.Duration    // 30 s para FolderContentsResponse
	SondeoReanudar time.Duration    // 2 s: comprobar que el peer respetó el FileOffset
	SondeoConexion time.Duration    // 1 s: mirar si la conexión con el peer va por la vía indirecta
	Trozo          int              // 64 KiB por lectura de la F
	Ahora          func() time.Time // nil = time.Now
	Azar           func() float64   // nil = math/rand/v2

	// MaxTamanoFichero es el tope de bytes de un fichero; 0 = MaxTamanoFicheroPorDefecto.
	MaxTamanoFichero int64
	// EspacioLibre da los bytes libres de una carpeta; nil = EspacioLibre real.
	EspacioLibre func(ruta string) (uint64, error)
}

// clave identifica una descarga viva.
type clave struct {
	usuario string
	rutaRed string
}

// Gestor reúne las descargas vivas.
type Gestor struct {
	o Opciones

	mu        sync.Mutex
	descargas map[clave]*Descarga
	carpetas  []*esperaCarpeta
	cerrado   bool
	arrancado bool

	ctx      context.Context
	cancelar context.CancelFunc
	baja     func()
	wg       sync.WaitGroup
	hecho    chan struct{}
	una      sync.Once
}

// Nuevo crea el gestor, rellenando los valores por defecto.
func Nuevo(o Opciones) *Gestor {
	if o.EsperaF <= 0 {
		o.EsperaF = esperaFPorDefecto
	}
	if o.Atasco <= 0 {
		o.Atasco = atascoPorDefecto
	}
	if o.ReintentoBase <= 0 {
		o.ReintentoBase = reintentoBasePorDefecto
	}
	if o.ReintentoTope <= 0 {
		o.ReintentoTope = reintentoTopePorDefecto
	}
	if o.MaxReintentos <= 0 {
		o.MaxReintentos = maxReintentosPorDefecto
	}
	if o.SondeoCola <= 0 {
		o.SondeoCola = sondeoColaPorDefecto
	}
	if o.VariacionCola <= 0 {
		o.VariacionCola = variacionColaPorDefecto
	}
	if o.EsperaCarpeta <= 0 {
		o.EsperaCarpeta = esperaCarpetaPorDefecto
	}
	if o.SondeoReanudar <= 0 {
		o.SondeoReanudar = sondeoReanudarPorDefecto
	}
	if o.SondeoConexion <= 0 {
		o.SondeoConexion = sondeoConexionPorDefecto
	}
	if o.Trozo <= 0 {
		o.Trozo = trozoPorDefecto
	}
	if o.MaxTamanoFichero <= 0 {
		o.MaxTamanoFichero = MaxTamanoFicheroPorDefecto
	}
	if o.EspacioLibre == nil {
		o.EspacioLibre = EspacioLibre
	}
	if o.Ahora == nil {
		o.Ahora = time.Now
	}
	if o.Azar == nil {
		o.Azar = rand.Float64
	}
	return &Gestor{
		o:         o,
		descargas: make(map[clave]*Descarga),
		hecho:     make(chan struct{}),
	}
}

// Arrancar se suscribe en la Red a los mensajes de peer que le tocan y lanza el
// repartidor. Termina con ctx o Cerrar.
func (g *Gestor) Arrancar(ctx context.Context) {
	g.mu.Lock()
	if g.cerrado || g.arrancado {
		g.mu.Unlock()
		return
	}
	g.arrancado = true
	gctx, cancelar := context.WithCancel(ctx)
	g.ctx = gctx
	g.cancelar = cancelar
	g.mu.Unlock()

	canal, baja := g.o.Red.Suscribir(
		protocolo.PeerTransferRequest,
		protocolo.PeerPlaceInQueueResponse,
		protocolo.PeerUploadFailed,
		protocolo.PeerUploadDenied,
		protocolo.PeerFolderContentsResponse,
	)

	g.mu.Lock()
	if g.cerrado {
		g.mu.Unlock()
		baja()
		cancelar()
		return
	}
	g.baja = sync.OnceFunc(baja)
	g.wg.Add(1)
	g.mu.Unlock()
	go g.repartir(canal)
}

// repartir encamina los mensajes de peer a las descargas vivas. Nunca llama a
// Red.Enviar ni bloquea.
func (g *Gestor) repartir(canal <-chan red.MensajeDePeer) {
	defer g.wg.Done()
	for {
		select {
		case <-g.ctx.Done():
			g.despedir()
			g.cancelarTodas()
			return
		case m, ok := <-canal:
			if !ok {
				g.despedir()
				g.cancelarTodas()
				return
			}
			g.encaminar(m)
		}
	}
}

// encaminar busca la descarga viva de (usuario, fichero) y le pasa el mensaje.
// Sin descarga viva, una TransferRequest se rechaza con "Cancelled"; con el
// canal lleno, se registra y se descarta, salvo la oferta, que se contesta
// "Queued".
func (g *Gestor) encaminar(m red.MensajeDePeer) {
	if resp, ok := m.Mensaje.(protocolo.FolderContentsResponse); ok {
		g.entregarCarpeta(m.Usuario, resp)
		return
	}

	var fichero string
	var token uint32
	var esOferta bool
	switch msg := m.Mensaje.(type) {
	case protocolo.TransferRequest:
		if msg.Direccion != protocolo.DireccionSubida {
			return
		}
		fichero, token, esOferta = msg.Fichero, msg.Token, true
	case protocolo.PlaceInQueueResponse:
		fichero = msg.Fichero
	case protocolo.UploadFailed:
		fichero = msg.Fichero
	case protocolo.UploadDenied:
		fichero = msg.Fichero
	default:
		return
	}

	g.mu.Lock()
	d := g.descargas[clave{usuario: m.Usuario, rutaRed: fichero}]
	g.mu.Unlock()

	if d != nil {
		select {
		case d.bufer <- m:
		default:
			if esOferta {
				g.responderCorta(m.Usuario, protocolo.TransferResponse{Token: token, Permitido: false, Tamano: -1, Motivo: "Queued"})
			}
		}
		return
	}
	if esOferta {
		g.responderCorta(m.Usuario, protocolo.TransferResponse{Token: token, Permitido: false, Tamano: -1, Motivo: "Cancelled"})
	}
}

// responderCorta manda una respuesta desde una gorrutina corta, sin bloquear al
// repartidor.
func (g *Gestor) responderCorta(usuario string, m protocolo.Mensaje) {
	ctx := g.ctx
	if ctx == nil {
		ctx = context.Background()
	}
	g.mu.Lock()
	if g.cerrado {
		g.mu.Unlock()
		return
	}
	g.wg.Add(1)
	g.mu.Unlock()
	go func() {
		defer g.wg.Done()
		_ = g.o.Red.Enviar(ctx, usuario, m)
	}()
}

// Encolar crea la descarga y lanza su gorrutina. tamano -1 = desconocido.
// Repetir (usuario, rutaRed) con otra viva devuelve ErrRepetida.
func (g *Gestor) Encolar(ctx context.Context, usuario, rutaRed, rutaLocal string, tamano int64) (*Descarga, error) {
	g.mu.Lock()
	if g.cerrado {
		g.mu.Unlock()
		return nil, ErrCerrado
	}
	k := clave{usuario: usuario, rutaRed: rutaRed}
	if _, ok := g.descargas[k]; ok {
		g.mu.Unlock()
		return nil, fmt.Errorf("%w: Ya se está descargando %s de %s", ErrRepetida, rutaRed, usuario)
	}
	dctx, cancelar := context.WithCancel(ctx)
	d := &Descarga{
		g:         g,
		usuario:   usuario,
		rutaRed:   rutaRed,
		rutaLocal: rutaLocal,
		ctx:       dctx,
		cancelar:  cancelar,
		bufer:     make(chan red.MensajeDePeer, 16),
		cambios:   make(chan struct{}, 1),
		hecho:     make(chan struct{}),
		est: Instantanea{
			Usuario:   usuario,
			RutaRed:   rutaRed,
			RutaLocal: rutaLocal,
			Fase:      EnCola,
			Total:     tamano,
			Puesto:    -1,
			Creada:    g.o.Ahora(),
		},
	}
	g.descargas[k] = d
	g.wg.Add(1)
	g.mu.Unlock()
	go d.correr()
	return d, nil
}

// olvidar quita una descarga terminada del registro.
func (g *Gestor) olvidar(d *Descarga) {
	g.mu.Lock()
	k := clave{usuario: d.usuario, rutaRed: d.rutaRed}
	if g.descargas[k] == d {
		delete(g.descargas, k)
	}
	g.mu.Unlock()
}

// cancelarTodas cancela las descargas vivas.
func (g *Gestor) cancelarTodas() {
	g.mu.Lock()
	vivas := make([]*Descarga, 0, len(g.descargas))
	for _, d := range g.descargas {
		vivas = append(vivas, d)
	}
	g.mu.Unlock()
	for _, d := range vivas {
		d.Cancelar()
	}
}

// despedir cierra el gestor una sola vez.
func (g *Gestor) despedir() {
	g.una.Do(func() {
		g.mu.Lock()
		g.cerrado = true
		g.mu.Unlock()
		close(g.hecho)
	})
}

// Cerrar cancela todas las descargas vivas (Cancelada), da de baja las
// suscripciones y espera a todas las gorrutinas.
func (g *Gestor) Cerrar() {
	// Primero se marca cerrado: desde ahí Encolar falla y cancelarTodas ve
	// todas las descargas.
	g.despedir()
	g.mu.Lock()
	cancelar := g.cancelar
	baja := g.baja
	g.mu.Unlock()

	if cancelar != nil {
		cancelar()
	}
	g.cancelarTodas()
	if baja != nil {
		baja()
	}
	g.wg.Wait()
}

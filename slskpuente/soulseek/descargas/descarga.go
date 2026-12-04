// Este fichero define una descarga y la gorrutina que la conduce: pedir la
// cola, aceptar la oferta, esperar la conexión F, recibir los bytes, y ante un
// fallo temporal reintentar con espera creciente. La política está portada de
// core/transfers/mod.rs de vespers (no su máquina de acciones).
package descargas

import (
	"context"
	"errors"
	"fmt"
	"net"
	"strings"
	"sync"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
	"joseante/slskpuente/soulseek/red"
)

// Fase es el momento en que va una descarga.
type Fase string

const (
	EnCola       Fase = "en-cola"      // QueueUpload enviado; esperando que el peer ofrezca el fichero
	Conectando   Fase = "conectando"   // oferta aceptada; esperando la conexión F
	Descargando  Fase = "descargando"  // recibiendo bytes
	Reintentando Fase = "reintentando" // esperando ProximoIntento tras un fallo temporal
	Completa     Fase = "completa"     // fichero en RutaLocal
	Rechazada    Fase = "rechazada"    // rechazo definitivo del peer
	Agotada      Fase = "agotada"      // MaxReintentos fallos temporales
	Fallida      Fase = "fallida"      // error local (disco): no se reintenta
	Cancelada    Fase = "cancelada"
)

// motivoSubidaFallida es el Motivo de EsperaRechazada cuando el peer manda
// UploadFailed, que no trae texto.
const motivoSubidaFallida = "canceló la subida"

// Causa del último fallo, para que soulseek-trabajos decida si cambia de
// fuente.
type Causa string

const (
	SinCausa               Causa = ""
	Inalcanzable           Causa = "inalcanzable"     // red.Enviar falló (usuario desconectado o sin conexión)
	RechazoTemporal        Causa = "rechazo-temporal" // UploadDenied con motivo no definitivo
	RechazoDefinitivo      Causa = "rechazo-definitivo"
	SinConexionF           Causa = "sin-conexion-f"          // la F no llegó en EsperaF
	Atasco                 Causa = "atasco"                  // sin bytes en Atasco
	SubidaFallida          Causa = "subida-fallida"          // UploadFailed del peer
	Corto                  Causa = "corto"                   // la F se cerró antes del tamaño esperado
	DesplazamientoIgnorado Causa = "desplazamiento-ignorado" // el peer mandó el fichero desde 0 al reanudar
	TamanoDistinto         Causa = "tamano-distinto"         // el peer ofrece otro tamaño (definitivo)
	TamanoExcesivo         Causa = "tamano-excesivo"         // pasa de Opciones.MaxTamanoFichero (definitivo)
	Disco                  Causa = "disco"                   // error al escribir o renombrar (definitivo)
)

// Espera detalla por qué una descarga aún no recibe bytes, para que la interfaz
// no se quede en un genérico «esperando». Vacía una vez que la oferta del peer
// está aceptada o se reciben bytes.
type Espera string

const (
	EsperaNinguna      Espera = ""
	EsperaConectando   Espera = "conectando"    // abriendo la conexión con el peer (directa)
	EsperaIndirecta    Espera = "indirecta"     // la directa falló; se espera que el peer nos marque
	EsperaDesconectado Espera = "desconectado"  // el servidor dice que el peer no está conectado
	EsperaSinRespuesta Espera = "sin-respuesta" // el peer está conectado pero no contesta
	EsperaEnCola       Espera = "cola"          // en la cola del peer; Puesto dice cuál (-1 = no se sabe)
	EsperaRechazada    Espera = "rechazada"     // el peer rechazó o canceló; Motivo dice por qué
)

// Instantanea es la foto pública de una descarga.
type Instantanea struct {
	Usuario, RutaRed, RutaLocal string
	Fase                        Fase
	Bytes                       int64 // en disco (.part incluido)
	Total                       int64 // -1 = desconocido
	Velocidad                   int64 // bytes/s, media de los últimos 5 s; 0 fuera de Descargando
	Puesto                      int   // puesto en la cola del peer; -1 = desconocido
	Reintentos                  int   // fallos temporales acumulados
	Causa                       Causa
	Espera                      Espera    // detalle mientras no hay bytes ni oferta aceptada
	Motivo                      string    // en EsperaRechazada: el motivo que dio el peer
	Error                       string    // último error en castellano ("" si no hay)
	Creada                      time.Time // Encolar
	PrimerByte                  time.Time // primer byte recibido en cualquier intento (cero si aún no)
	SinConexionDesde            time.Time // primer Inalcanzable de la racha actual (cero si el último envío llegó)
	ProximoIntento              time.Time // en Reintentando
}

// muestra es un punto de la ventana de velocidad.
type muestra struct {
	t time.Time
	b int64
}

// Descarga es un fichero en marcha. Su estado se consulta con Estado y sus
// cambios se anuncian por Cambios.
type Descarga struct {
	g *Gestor

	usuario   string
	rutaRed   string
	rutaLocal string

	ctx      context.Context
	cancelar context.CancelFunc

	bufer   chan red.MensajeDePeer
	cambios chan struct{}
	hecho   chan struct{}
	una     sync.Once

	mu       sync.Mutex
	final    bool // estado final fijado: ya no se admiten transiciones
	est      Instantanea
	muestras []muestra
	conn     net.Conn
}

// oferta es una TransferRequest de subida dirigida a esta descarga.
type oferta struct {
	Token  uint32
	Tamano int64
}

// evento es el desenlace de una espera.
type evento int

const (
	eventoNada   evento = iota
	eventoSeguir        // seguir esperando en la misma fase (p. ej., oferta duplicada)
	eventoOferta
	eventoPlazo     // venció el plazo del reintento: toca pedir otra vez
	eventoReintento // fallo temporal registrado: toca esperar ProximoIntento
	eventoConectado
	eventoFin // estado final ya fijado
	eventoCancelar
)

// correr es la gorrutina de la descarga: vive hasta un estado final.
func (d *Descarga) correr() {
	defer d.g.wg.Done()
	// Solo al terminar la gorrutina se olvida la descarga y se cierra Hecho:
	// así nadie más escribe el mismo .part mientras ésta sigue viva.
	defer func() {
		d.terminar(Cancelada, "", "")
		d.g.olvidar(d)
		close(d.hecho)
	}()

	sondeo := true
	var plazo time.Time
	for {
		if d.ctx.Err() != nil {
			d.terminar(Cancelada, "", "")
			return
		}
		ev := d.pedir()
		switch ev {
		case eventoFin:
			return
		case eventoCancelar:
			d.terminar(Cancelada, "", "")
			return
		case eventoReintento:
			sondeo, plazo = false, d.proximoIntento()
		default:
			sondeo, plazo = true, time.Time{}
		}

		// Espera de la oferta (con sondeo de cola) o del reintento.
		for {
			of, ev := d.cazar(sondeo, plazo)
			switch ev {
			case eventoCancelar:
				d.terminar(Cancelada, "", "")
				return
			case eventoFin:
				return
			case eventoReintento:
				sondeo, plazo = false, d.proximoIntento()
				continue
			case eventoPlazo:
				// Se acabó la espera del reintento: volver a pedir.
			case eventoOferta:
				conn, ev := d.conectar(of)
				switch ev {
				case eventoCancelar:
					d.terminar(Cancelada, "", "")
					return
				case eventoFin:
					return
				case eventoSeguir:
					continue
				case eventoReintento:
					sondeo, plazo = false, d.proximoIntento()
					continue
				case eventoConectado:
					switch d.recibirYTerminar(conn) {
					case eventoFin:
						return
					case eventoCancelar:
						d.terminar(Cancelada, "", "")
						return
					default:
						sondeo, plazo = false, d.proximoIntento()
						continue
					}
				}
			}
			break
		}
	}
}

// pedir manda QueueUpload y deja la descarga en EnCola. Devuelve eventoFin si
// ya no debe continuar (inalcanzable agotado) o eventoReintento si hay que
// esperar antes de reintentar.
func (d *Descarga) pedir() evento {
	if d.ctx.Err() != nil {
		return eventoCancelar
	}
	d.fijar(func(e *Instantanea) { e.Espera, e.Motivo = EsperaConectando, "" })
	err := d.enviarObservando(protocolo.QueueUpload{Fichero: d.rutaRed})
	if err != nil {
		if d.ctx.Err() != nil {
			return eventoCancelar
		}
		return d.falloInalcanzable(err)
	}
	d.fijar(func(e *Instantanea) {
		e.Fase = EnCola
		e.Espera = EsperaEnCola
		e.Puesto = -1
		e.SinConexionDesde = time.Time{}
		e.Error = ""
	})
	// El par ya tiene el fichero en su cola: se pregunta el puesto ahora, sin
	// esperar al primer sondeo periódico.
	// Se ignora el error: el puesto es solo informativo y el sondeo periódico lo repite.
	_ = d.enviar(protocolo.PlaceInQueueRequest{Fichero: d.rutaRed})
	return eventoNada
}

// enviarObservando manda m y, mientras la Red negocia la conexión con el peer,
// refleja en Espera si va por la vía indirecta o el peer está desconectado.
func (d *Descarga) enviarObservando(m protocolo.Mensaje) error {
	parar := make(chan struct{})
	terminado := make(chan struct{})
	go func() {
		defer close(terminado)
		ticker := time.NewTicker(d.g.o.SondeoConexion)
		defer ticker.Stop()
		for {
			select {
			case <-parar:
				return
			case <-ticker.C:
				switch d.g.o.Red.FaseConexion(d.usuario) {
				case red.FaseIndirecta:
					d.fijar(func(e *Instantanea) { e.Espera = EsperaIndirecta })
				case red.FaseDesconectado:
					d.fijar(func(e *Instantanea) { e.Espera = EsperaDesconectado })
				}
			}
		}
	}()
	err := d.enviar(m)
	close(parar)
	<-terminado
	return err
}

// cazar espera una oferta. Con sondeo manda PlaceInQueueRequest cada
// SondeoCola±VariacionCola. Con plazo distinto de cero vence y devuelve
// eventoPlazo. Aplica los mensajes del peer.
func (d *Descarga) cazar(sondeo bool, plazo time.Time) (oferta, evento) {
	var timerPlazo *time.Timer
	if !plazo.IsZero() {
		espera := plazo.Sub(d.g.o.Ahora())
		if espera < 0 {
			espera = 0
		}
		timerPlazo = time.NewTimer(espera)
		defer timerPlazo.Stop()
	}
	var timerCola *time.Timer
	if sondeo {
		timerCola = time.NewTimer(d.intervaloSondeo())
		defer timerCola.Stop()
	}
	for {
		var canalPlazo <-chan time.Time
		if timerPlazo != nil {
			canalPlazo = timerPlazo.C
		}
		var canalCola <-chan time.Time
		if timerCola != nil {
			canalCola = timerCola.C
		}
		select {
		case <-d.ctx.Done():
			return oferta{}, eventoCancelar
		case <-canalPlazo:
			return oferta{}, eventoPlazo
		case <-canalCola:
			_ = d.enviar(protocolo.PlaceInQueueRequest{Fichero: d.rutaRed})
			timerCola.Reset(d.intervaloSondeo())
		case m := <-d.bufer:
			of, ev := d.procesarEnEspera(m)
			if ev != eventoNada {
				return of, ev
			}
		}
	}
}

// procesarEnEspera aplica un mensaje recibido en EnCola o Reintentando.
func (d *Descarga) procesarEnEspera(m red.MensajeDePeer) (oferta, evento) {
	switch msg := m.Mensaje.(type) {
	case protocolo.TransferRequest:
		if msg.Direccion != protocolo.DireccionSubida {
			return oferta{}, eventoNada
		}
		return oferta{Token: msg.Token, Tamano: msg.Tamano}, eventoOferta
	case protocolo.PlaceInQueueResponse:
		d.fijar(func(e *Instantanea) { e.Puesto = int(msg.Puesto); e.Espera = EsperaEnCola })
		return oferta{}, eventoNada
	case protocolo.UploadDenied:
		if d.enReintento() {
			return oferta{}, eventoNada
		}
		if terminal, mensaje := d.denegar(msg.Motivo); terminal {
			return oferta{}, eventoFin
		} else if !d.falloTemporal(RechazoTemporal, mensaje) {
			return oferta{}, eventoFin
		}
		return oferta{}, eventoReintento
	case protocolo.UploadFailed:
		if d.enReintento() {
			return oferta{}, eventoNada
		}
		d.fijar(func(e *Instantanea) { e.Espera, e.Motivo = EsperaRechazada, motivoSubidaFallida })
		if !d.falloTemporal(SubidaFallida, fmt.Sprintf("%s canceló la subida", d.usuario)) {
			return oferta{}, eventoFin
		}
		return oferta{}, eventoReintento
	}
	return oferta{}, eventoNada
}

// conectar procesa la oferta, responde y espera la conexión F. Devuelve la
// conexión junto a eventoConectado, o nil con el desenlace que toque.
func (d *Descarga) conectar(of oferta) (net.Conn, evento) {
	total := d.total()
	if total >= 0 && of.Tamano >= 0 && of.Tamano != total {
		_ = d.enviar(protocolo.TransferResponse{Token: of.Token, Permitido: false, Tamano: -1, Motivo: "Cancelled"})
		d.terminar(Rechazada, TamanoDistinto,
			fmt.Sprintf("%s ofrece %d bytes para un fichero de %d", d.usuario, of.Tamano, total))
		return nil, eventoFin
	}
	if max(total, of.Tamano) > d.g.o.MaxTamanoFichero {
		_ = d.enviar(protocolo.TransferResponse{Token: of.Token, Permitido: false, Tamano: -1, Motivo: "Cancelled"})
		d.terminar(Rechazada, TamanoExcesivo, d.mensajeTope())
		return nil, eventoFin
	}
	if total < 0 && of.Tamano >= 0 {
		d.fijar(func(e *Instantanea) { e.Total = of.Tamano })
	}

	canalF, cancelarF, err := d.g.o.Red.EsperarFichero(d.usuario, of.Token)
	if err != nil {
		if errors.Is(err, red.ErrEsperaRepetida) {
			_ = d.enviar(protocolo.TransferResponse{Token: of.Token, Permitido: false, Tamano: -1, Motivo: "Cancelled"})
			return nil, eventoSeguir
		}
		return nil, d.falloInalcanzable(err)
	}
	if err := d.enviar(protocolo.TransferResponse{Token: of.Token, Permitido: true, Tamano: -1, Motivo: ""}); err != nil {
		cancelarF()
		return nil, d.falloInalcanzable(err)
	}
	d.fijar(func(e *Instantanea) { e.Fase, e.Espera, e.Motivo = Conectando, EsperaNinguna, "" })

	timer := time.NewTimer(d.g.o.EsperaF)
	defer timer.Stop()
	for {
		select {
		case <-d.ctx.Done():
			cancelarF()
			return nil, eventoCancelar
		case <-timer.C:
			cancelarF()
			d.fijar(func(e *Instantanea) { e.Espera = EsperaSinRespuesta })
			if !d.falloTemporal(SinConexionF, d.mensajeSinConexionF()) {
				return nil, eventoFin
			}
			return nil, eventoReintento
		case cf, ok := <-canalF:
			if !ok {
				d.fijar(func(e *Instantanea) { e.Espera = EsperaSinRespuesta })
				if !d.falloTemporal(SinConexionF, d.mensajeSinConexionF()) {
					return nil, eventoFin
				}
				return nil, eventoReintento
			}
			return cf.Conn, eventoConectado
		case m := <-d.bufer:
			switch msg := m.Mensaje.(type) {
			case protocolo.UploadDenied:
				cancelarF()
				if terminal, mensaje := d.denegar(msg.Motivo); terminal {
					return nil, eventoFin
				} else if !d.falloTemporal(RechazoTemporal, mensaje) {
					return nil, eventoFin
				}
				return nil, eventoReintento
			case protocolo.UploadFailed:
				cancelarF()
				d.fijar(func(e *Instantanea) { e.Espera, e.Motivo = EsperaRechazada, motivoSubidaFallida })
				if !d.falloTemporal(SubidaFallida, fmt.Sprintf("%s canceló la subida", d.usuario)) {
					return nil, eventoFin
				}
				return nil, eventoReintento
			}
		}
	}
}

// recibirYTerminar recibe los bytes y fija el estado final que corresponda.
func (d *Descarga) recibirYTerminar(conn net.Conn) evento {
	if conn == nil {
		return eventoReintento
	}
	d.ponerConexion(conn)
	res := recibirFichero(d, conn)
	d.quitarConexion()
	switch {
	case res.completa:
		d.terminar(Completa, "", "")
		return eventoFin
	case res.terminal:
		return eventoFin
	case res.cancelada:
		return eventoCancelar
	case res.disco:
		d.terminar(Fallida, Disco, res.mensaje)
		return eventoFin
	default:
		if !d.falloTemporal(res.causa, res.mensaje) {
			return eventoFin
		}
		return eventoReintento
	}
}

// falloInalcanzable registra el fallo de red y lo trata como temporal.
func (d *Descarga) falloInalcanzable(err error) evento {
	d.marcarInalcanzable(err)
	if !d.falloTemporal(Inalcanzable, d.estadoError()) {
		return eventoFin
	}
	return eventoReintento
}

// marcarInalcanzable deja constancia del fallo de red, fijando SinConexionDesde
// solo la primera vez de la racha.
func (d *Descarga) marcarInalcanzable(err error) {
	ahora := d.g.o.Ahora()
	d.fijar(func(e *Instantanea) {
		e.Causa = Inalcanzable
		e.Espera = EsperaSinRespuesta
		if errors.Is(err, red.ErrDesconectado) {
			e.Espera = EsperaDesconectado
		}
		if e.SinConexionDesde.IsZero() {
			e.SinConexionDesde = ahora
		}
		e.Error = fmt.Sprintf("No se pudo contactar con %s: %v", d.usuario, err)
	})
}

// enReintento dice si la descarga espera ya su próximo intento: los
// UploadDenied y UploadFailed que llegan entonces son tardíos y se ignoran.
func (d *Descarga) enReintento() bool {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.est.Fase == Reintentando
}

// falloTemporal suma un reintento y deja la descarga en Reintentando. Devuelve
// false si se agotaron los reintentos (ya queda Agotada).
func (d *Descarga) falloTemporal(causa Causa, mensaje string) bool {
	d.mu.Lock()
	if d.final {
		d.mu.Unlock()
		return false
	}
	d.est.Reintentos++
	n := d.est.Reintentos
	d.est.Causa = causa
	d.est.Error = mensaje
	if n > d.g.o.MaxReintentos {
		d.mu.Unlock()
		d.terminar(Agotada, "", fmt.Sprintf("%d reintentos agotados: %s", n-1, mensaje))
		return false
	}
	d.est.Fase = Reintentando
	d.est.ProximoIntento = d.g.o.Ahora().Add(esperaReintento(d.g.o.ReintentoBase, d.g.o.ReintentoTope, n))
	d.mu.Unlock()
	d.senalar()
	return true
}

// denegar aplica un UploadDenied. Devuelve terminal=true si el motivo es
// definitivo (ya queda Rechazada).
func (d *Descarga) denegar(motivo string) (terminal bool, mensaje string) {
	mensaje = fmt.Sprintf("%s rechazó el fichero: %s", d.usuario, motivo)
	d.fijar(func(e *Instantanea) { e.Espera, e.Motivo = EsperaRechazada, strings.TrimSpace(motivo) })
	switch strings.TrimSpace(motivo) {
	case protocolo.MotivoBanned, protocolo.MotivoFileNotShared, protocolo.MotivoFileReadError,
		protocolo.MotivoCancelled, "Disallowed extension":
		d.terminar(Rechazada, RechazoDefinitivo, mensaje)
		return true, mensaje
	}
	return false, mensaje
}

// mensajeSinConexionF compone el error del paso a Conectando fallido.
func (d *Descarga) mensajeSinConexionF() string {
	return fmt.Sprintf("%s aceptó pero no abrió la conexión del fichero en %s",
		d.usuario, segundos(d.g.o.EsperaF))
}

// proximoIntento lee el instante del siguiente intento.
func (d *Descarga) proximoIntento() time.Time {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.est.ProximoIntento
}

// estadoError lee el error vigente para el mensaje de Agotada.
func (d *Descarga) estadoError() string {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.est.Error
}

// total lee el tamaño conocido del fichero.
func (d *Descarga) total() int64 {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.est.Total
}

// enviar manda un mensaje de peer por la Red.
func (d *Descarga) enviar(m protocolo.Mensaje) error {
	return d.g.o.Red.Enviar(d.ctx, d.usuario, m)
}

// intervaloSondeo devuelve SondeoCola ± VariacionCola.
func (d *Descarga) intervaloSondeo() time.Duration {
	intervalo := d.g.o.SondeoCola
	if d.g.o.VariacionCola > 0 {
		desviacion := (d.g.o.Azar()*2 - 1) * float64(d.g.o.VariacionCola)
		intervalo += time.Duration(desviacion)
	}
	if intervalo <= 0 {
		intervalo = time.Millisecond
	}
	return intervalo
}

// fijar actualiza la instantánea y anuncia el cambio. Tras un estado final no
// aplica nada.
func (d *Descarga) fijar(f func(*Instantanea)) {
	d.mu.Lock()
	if d.final {
		d.mu.Unlock()
		return
	}
	f(&d.est)
	d.mu.Unlock()
	d.senalar()
}

// senalar avisa de un cambio coalescido.
func (d *Descarga) senalar() {
	select {
	case d.cambios <- struct{}{}:
	default:
	}
}

// terminar fija el estado final una sola vez.
func (d *Descarga) terminar(fase Fase, causa Causa, mensaje string) {
	d.una.Do(func() {
		d.fijar(func(e *Instantanea) {
			e.Fase = fase
			if causa != "" {
				e.Causa = causa
			}
			if mensaje != "" {
				e.Error = mensaje
			}
		})
		d.mu.Lock()
		d.final = true
		d.mu.Unlock()
	})
}

// ponerConexion guarda la conexión F abierta para poder cortarla al cancelar.
func (d *Descarga) ponerConexion(conn net.Conn) {
	d.mu.Lock()
	d.conn = conn
	d.mu.Unlock()
}

// quitarConexion suelta la conexión F.
func (d *Descarga) quitarConexion() {
	d.mu.Lock()
	d.conn = nil
	d.mu.Unlock()
}

// anotarBytes suma bytes al contador y a la ventana de velocidad.
func (d *Descarga) anotarBytes(n int64) {
	ahora := d.g.o.Ahora()
	d.mu.Lock()
	d.est.Bytes += n
	if d.est.PrimerByte.IsZero() {
		d.est.PrimerByte = ahora
	}
	d.muestras = append(d.muestras, muestra{t: ahora, b: d.est.Bytes})
	if len(d.muestras) > 64 {
		d.muestras = d.muestras[len(d.muestras)-64:]
	}
	d.mu.Unlock()
	d.senalar()
}

// Estado devuelve la foto actual, con la velocidad calculada.
func (d *Descarga) Estado() Instantanea {
	d.mu.Lock()
	defer d.mu.Unlock()
	e := d.est
	e.Velocidad = d.velocidadLocked()
	return e
}

// velocidadLocked calcula los bytes/s de los últimos 5 s.
func (d *Descarga) velocidadLocked() int64 {
	if d.est.Fase != Descargando || len(d.muestras) < 2 {
		return 0
	}
	limite := d.g.o.Ahora().Add(-5 * time.Second)
	i := 0
	for i < len(d.muestras)-1 && d.muestras[i].t.Before(limite) {
		i++
	}
	prim, ult := d.muestras[i], d.muestras[len(d.muestras)-1]
	transcurrido := ult.t.Sub(prim.t)
	if transcurrido <= 0 {
		return 0
	}
	return int64(float64(ult.b-prim.b) / transcurrido.Seconds())
}

// Cambios señala (búfer 1, se coalescen) cada cambio de Instantanea.
func (d *Descarga) Cambios() <-chan struct{} { return d.cambios }

// Hecho se cierra al llegar a un estado final.
func (d *Descarga) Hecho() <-chan struct{} { return d.hecho }

// Cancelar es idempotente; corta la F si la hay y deja Cancelada. El .part se
// queda. Vuelve cuando la gorrutina de la descarga ya ha terminado.
func (d *Descarga) Cancelar() {
	d.cancelar()
	d.mu.Lock()
	conn := d.conn
	d.mu.Unlock()
	if conn != nil {
		conn.Close()
	}
	d.terminar(Cancelada, "", "")
	<-d.hecho
}

// esperaReintento escala ReintentoBase × 2^(n−1) sin pasar de ReintentoTope.
func esperaReintento(base, tope time.Duration, n int) time.Duration {
	e := base
	for i := 1; i < n; i++ {
		if e >= tope {
			return tope
		}
		e *= 2
	}
	if e > tope {
		return tope
	}
	return e
}

// segundos formatea una duración para los mensajes de error.
func segundos(d time.Duration) string {
	if d < time.Second {
		return fmt.Sprintf("%d ms", d.Milliseconds())
	}
	return fmt.Sprintf("%d s", int(d.Round(time.Second).Seconds()))
}

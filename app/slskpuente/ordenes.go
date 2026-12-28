package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"joseante/slskpuente/soulseek/descargas"
	"joseante/slskpuente/soulseek/puntuacion"
)

// PLAZO_CIERRE es lo que se espera al cierre ordenado; pasado, el proceso sale
// igualmente para no quedar huérfano si algo de joseante no termina.
const PLAZO_CIERRE = 10 * time.Second

// Códigos de error del protocolo.
const (
	codigoCredenciales = "credentials"
	codigoExpulsado    = "kicked"
	codigoInalcanzable = "unreachable"
	codigoPuerto       = "port"
	codigoNoConectado  = "not_connected"
	codigoOcupado      = "busy"
	codigoRechazada    = "rejected"
	codigoAgotada      = "exhausted"
	codigoDisco        = "disk"
	codigoCancelada    = "cancelled"
	codigoPeticion     = "bad_request"
)

// falloPuente es un error de Motor con su código del protocolo.
type falloPuente struct {
	codigo, texto string
}

func (f falloPuente) Error() string { return f.texto }

// PeticionBusqueda son los datos de una orden `search`.
type PeticionBusqueda struct {
	Consulta  string
	Segundos  int
	Variantes bool
	Calidad   string
	Esperadas []puntuacion.PistaEsperada
}

// RespuestaBusqueda es el resultado de una búsqueda ya terminada y puntuada.
type RespuestaBusqueda struct {
	Respuestas int
	Enviadas   []string
	Fuentes    []puntuacion.Fuente
}

// PeticionDescarga son los datos de una orden `download`.
type PeticionDescarga struct {
	Usuario string
	Ruta    string
	Local   string
	Tamano  int64
}

// Motor es lo que el puente necesita del cliente Soulseek; las pruebas inyectan
// uno falso.
type Motor interface {
	Conectar(ctx context.Context, usuario, clave string, puerto int, espera time.Duration) (int, error)
	Buscar(ctx context.Context, p PeticionBusqueda) (RespuestaBusqueda, error)
	Descargar(ctx context.Context, p PeticionDescarga, avisar func(descargas.Instantanea)) (int64, error)
	Cerrar()
}

// peticion es una línea de stdin. Los punteros distinguen «falta» de «vale cero».
type peticion struct {
	ID       *int64                     `json:"id"`
	Op       string                     `json:"op"`
	User     string                     `json:"user"`
	Password string                     `json:"password"`
	Port     int                        `json:"port"`
	TimeoutS int                        `json:"timeout_s"`
	Query    string                     `json:"query"`
	Seconds  int                        `json:"seconds"`
	Variants *bool                      `json:"variants"`
	Quality  string                     `json:"quality"`
	Expected []puntuacion.PistaEsperada `json:"expected"`
	Path     string                     `json:"path"`
	Local    string                     `json:"local"`
	Size     *int64                     `json:"size"`
	Target   *int64                     `json:"target"`
}

// Líneas de stdout.
type (
	respuestaOk struct {
		ID int64 `json:"id"`
		Ok bool  `json:"ok"`
	}
	respuestaError struct {
		ID     int64  `json:"id"`
		Ok     bool   `json:"ok"`
		Codigo string `json:"code"`
		Error  string `json:"error"`
	}
	respuestaConnect struct {
		ID     int64 `json:"id"`
		Ok     bool  `json:"ok"`
		Puerto int   `json:"port"`
	}
	respuestaSearch struct {
		ID         int64               `json:"id"`
		Ok         bool                `json:"ok"`
		Respuestas int                 `json:"responses"`
		Enviadas   []string            `json:"sent"`
		Fuentes    []puntuacion.Fuente `json:"sources"`
	}
	respuestaDownload struct {
		ID    int64  `json:"id"`
		Ok    bool   `json:"ok"`
		Ruta  string `json:"path"`
		Bytes int64  `json:"bytes"`
	}
	eventoProgreso struct {
		ID        int64  `json:"id"`
		Evento    string `json:"event"`
		Fase      string `json:"phase"`
		Bytes     int64  `json:"bytes"`
		Total     int64  `json:"total"`
		Velocidad int64  `json:"speed"`
		Puesto    int    `json:"place"`
		Espera    string `json:"wait"`
	}
	eventoEstado struct {
		Evento string `json:"event"`
		Estado string `json:"state"`
		Error  string `json:"error"`
	}
)

// puente reparte las órdenes y lleva las que están en marcha.
type puente struct {
	motor       Motor
	salida      *escritor
	ctx         context.Context
	cancelar    context.CancelFunc
	plazoCierre time.Duration
	conectado   atomic.Bool
	gorrutinas  sync.WaitGroup
	mu          sync.Mutex
	vivas       map[int64]context.CancelFunc
}

func nuevoPuente(motor Motor, salida *escritor) *puente {
	ctx, cancelar := context.WithCancel(context.Background())
	return &puente{
		motor:       motor,
		salida:      salida,
		ctx:         ctx,
		cancelar:    cancelar,
		plazoCierre: PLAZO_CIERRE,
		vivas:       map[int64]context.CancelFunc{},
	}
}

// atender procesa una línea de stdin. Devuelve false si hay que salir.
func (p *puente) atender(linea []byte) bool {
	var pet peticion
	if err := json.Unmarshal(linea, &pet); err != nil {
		// Con un campo de tipo erróneo Unmarshal rellena el resto: el id se aprovecha.
		var id int64
		if pet.ID != nil {
			id = *pet.ID
		}
		p.responderError(id, falloPuente{codigoPeticion,
			"La orden no es un JSON válido con los tipos del protocolo: " + err.Error()})
		return true
	}
	if pet.ID == nil {
		p.responderError(0, falloPuente{codigoPeticion, "A la orden le falta el campo id"})
		return true
	}
	id := *pet.ID
	switch pet.Op {
	case "connect":
		p.ordenConnect(id, pet)
	case "search":
		p.ordenSearch(id, pet)
	case "download":
		p.ordenDownload(id, pet)
	case "cancel":
		p.ordenCancel(id, pet)
	case "quit":
		p.salida.escribir(respuestaOk{ID: id, Ok: true})
		return false
	default:
		p.responderError(id, falloPuente{codigoPeticion, fmt.Sprintf("Orden desconocida: «%s»", pet.Op)})
	}
	return true
}

// ordenConnect monta el motor y espera a la conexión.
func (p *puente) ordenConnect(id int64, pet peticion) {
	if p.faltaCampo(id, primerFalta(
		campoVacio("user", pet.User == ""),
		campoVacio("password", pet.Password == ""),
		campoVacio("port", pet.Port <= 0),
		campoVacio("timeout_s", pet.TimeoutS <= 0),
	)) {
		return
	}
	p.enGorrutina(id, func(ctx context.Context) (any, error) {
		espera := time.Duration(pet.TimeoutS) * time.Second
		puerto, err := p.motor.Conectar(ctx, pet.User, pet.Password, pet.Port, espera)
		p.conectado.Store(err == nil)
		if err != nil {
			return nil, err
		}
		return respuestaConnect{ID: id, Ok: true, Puerto: puerto}, nil
	})
}

// ordenSearch lanza una búsqueda y responde al terminar, ya puntuada.
func (p *puente) ordenSearch(id int64, pet peticion) {
	if p.faltaCampo(id, primerFalta(
		campoVacio("query", strings.TrimSpace(pet.Query) == ""),
		campoVacio("seconds", pet.Seconds <= 0),
		campoVacio("variants", pet.Variants == nil),
		campoVacio("quality", pet.Quality == ""),
	)) || !p.exigirConexion(id) {
		return
	}
	busqueda := PeticionBusqueda{
		Consulta:  pet.Query,
		Segundos:  pet.Seconds,
		Variantes: *pet.Variants,
		Calidad:   pet.Quality,
		Esperadas: pet.Expected,
	}
	p.enGorrutina(id, func(ctx context.Context) (any, error) {
		r, err := p.motor.Buscar(ctx, busqueda)
		if err != nil {
			return nil, err
		}
		// joseante recibe siempre listas, nunca null.
		if r.Enviadas == nil {
			r.Enviadas = []string{}
		}
		if r.Fuentes == nil {
			r.Fuentes = []puntuacion.Fuente{}
		}
		return respuestaSearch{ID: id, Ok: true, Respuestas: r.Respuestas, Enviadas: r.Enviadas, Fuentes: r.Fuentes}, nil
	})
}

// ordenDownload baja un fichero avisando del progreso.
func (p *puente) ordenDownload(id int64, pet peticion) {
	if p.faltaCampo(id, primerFalta(
		campoVacio("user", pet.User == ""),
		campoVacio("path", pet.Path == ""),
		campoVacio("local", pet.Local == ""),
		campoVacio("size", pet.Size == nil),
	)) || !p.exigirConexion(id) {
		return
	}
	descarga := PeticionDescarga{Usuario: pet.User, Ruta: pet.Path, Local: pet.Local, Tamano: *pet.Size}
	p.enGorrutina(id, func(ctx context.Context) (any, error) {
		bytes, err := p.motor.Descargar(ctx, descarga, func(i descargas.Instantanea) {
			p.salida.escribir(eventoProgreso{
				ID: id, Evento: "progress", Fase: string(i.Fase), Bytes: i.Bytes, Total: i.Total,
				Velocidad: i.Velocidad, Puesto: i.Puesto, Espera: string(i.Espera),
			})
		})
		if err != nil {
			return nil, err
		}
		return respuestaDownload{ID: id, Ok: true, Ruta: pet.Local, Bytes: bytes}, nil
	})
}

// ordenCancel corta la orden `target` si sigue viva; si no, no hace nada.
func (p *puente) ordenCancel(id int64, pet peticion) {
	if p.faltaCampo(id, primerFalta(campoVacio("target", pet.Target == nil))) {
		return
	}
	p.mu.Lock()
	cancelar := p.vivas[*pet.Target]
	p.mu.Unlock()
	if cancelar != nil {
		cancelar()
	}
	p.salida.escribir(respuestaOk{ID: id, Ok: true})
}

// enGorrutina corre orden en su gorrutina, cancelable por su id, y escribe su
// respuesta final. connect va también aquí para que su espera no impida leer el
// fin de stdin.
func (p *puente) enGorrutina(id int64, orden func(ctx context.Context) (any, error)) {
	ctx, cancelar := context.WithCancel(p.ctx)
	p.mu.Lock()
	_, repetida := p.vivas[id]
	if !repetida {
		p.vivas[id] = cancelar
	}
	p.mu.Unlock()
	if repetida {
		cancelar()
		p.responderError(id, falloPuente{codigoPeticion, fmt.Sprintf("Ya hay una orden en marcha con el id %d", id)})
		return
	}
	p.gorrutinas.Add(1)
	go func() {
		defer p.gorrutinas.Done()
		defer cancelar()
		respuesta, err := orden(ctx)
		p.mu.Lock()
		delete(p.vivas, id)
		p.mu.Unlock()
		if err != nil {
			p.responderError(id, err)
			return
		}
		p.salida.escribir(respuesta)
	}()
}

// exigirConexion responde not_connected si aún no hay un connect con éxito.
func (p *puente) exigirConexion(id int64) bool {
	if p.conectado.Load() {
		return true
	}
	p.responderError(id, falloPuente{codigoNoConectado, "No hay conexión con Soulseek: manda antes la orden connect"})
	return false
}

// faltaCampo responde bad_request si falta algún campo; true si lo ha hecho.
func (p *puente) faltaCampo(id int64, campo string) bool {
	if campo == "" {
		return false
	}
	p.responderError(id, falloPuente{codigoPeticion, fmt.Sprintf("Falta el campo %s o no es válido", campo)})
	return true
}

// campoVacio devuelve el nombre del campo si falta, o "".
func campoVacio(nombre string, falta bool) string {
	if falta {
		return nombre
	}
	return ""
}

// primerFalta devuelve el primer nombre no vacío, o "".
func primerFalta(campos ...string) string {
	for _, c := range campos {
		if c != "" {
			return c
		}
	}
	return ""
}

// responderError escribe la línea de error con el código de err. Motor siempre
// da falloPuente o la cancelación de su contexto; cualquier otro error se
// responde como rechazo, sin perder su texto.
func (p *puente) responderError(id int64, err error) {
	var f falloPuente
	switch {
	case errors.As(err, &f):
	case errors.Is(err, context.Canceled):
		f = falloPuente{codigoCancelada, "Orden cancelada"}
	default:
		f = falloPuente{codigoRechazada, err.Error()}
	}
	p.salida.escribir(respuestaError{ID: id, Ok: false, Codigo: f.codigo, Error: f.texto})
}

// cerrar cancela todo, espera las respuestas de lo que estaba en marcha y para
// el motor. Pasado plazoCierre vuelve igualmente: el proceso no queda huérfano.
func (p *puente) cerrar() {
	p.cancelar()
	terminado := make(chan struct{})
	go func() {
		p.gorrutinas.Wait()
		p.motor.Cerrar()
		close(terminado)
	}()
	select {
	case <-terminado:
	case <-time.After(p.plazoCierre):
		log.Printf("[slskpuente] el cierre ordenado superó %s: se sale igualmente", p.plazoCierre)
	}
}

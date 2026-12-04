package main

import (
	"context"
	"errors"
	"fmt"
	"log"
	"net"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"time"

	"joseante/slskpuente/soulseek/busqueda"
	"joseante/slskpuente/soulseek/descargas"
	"joseante/slskpuente/soulseek/puntuacion"
	"joseante/slskpuente/soulseek/red"
	"joseante/slskpuente/soulseek/sesion"
)

const (
	// INTERVALO_PROGRESO es lo mínimo entre dos `progress` del mismo id.
	INTERVALO_PROGRESO = time.Second
	// INTENTOS_PUERTO son los puertos siguientes al pedido que se prueban.
	INTENTOS_PUERTO = 5
	// TEXTO_EXPULSADO sustituye al del paquete sesion, que dice «pulsa Conectar».
	TEXTO_EXPULSADO = "Otro programa ha abierto esta cuenta de Soulseek."
	// permisoCarpeta es el de las carpetas creadas para los ficheros bajados.
	permisoCarpeta = 0o755
)

// buscador es lo que se usa de *busqueda.Buscador; las pruebas lo envuelven para
// ver qué búsquedas se borran.
type buscador interface {
	Lanzar(consulta string) (string, error)
	LanzarLibre(consulta string) (string, error)
	Esperar(ctx context.Context, id string) (busqueda.Instantanea, error)
	Borrar(id string)
	Cerrar()
}

// montaje es un motor en marcha: lo que hay entre un connect y su parada.
type montaje struct {
	puerto   int
	sesion   *sesion.Sesion
	red      *red.Red
	buscador buscador
	gestor   *descargas.Gestor
	cancelar context.CancelFunc

	// DuracionDe no recibe parámetros: lanzarMu fija duracion justo antes de
	// cada Lanzar para que lea la de esa búsqueda.
	lanzarMu sync.Mutex
	duracion atomic.Int64
}

// motorReal cumple Motor con el cliente de soulseek/.
type motorReal struct {
	avisarEstado func(estado, texto string)
	// marcar y escuchar a nil usan la red de verdad; las pruebas los sustituyen.
	marcar   sesion.Marcador
	escuchar func(direccion string) (net.Listener, error)

	montajeMu sync.Mutex // serializa montar y parar
	mu        sync.Mutex // protege actual
	actual    *montaje
}

// Conectar deja el motor conectado. Con uno ya conectado no hace nada; uno que
// no lo esté (expulsado, por ejemplo) se para y se monta de nuevo.
func (m *motorReal) Conectar(ctx context.Context, usuario, clave string, puerto int, espera time.Duration) (int, error) {
	m.montajeMu.Lock()
	defer m.montajeMu.Unlock()
	if a := m.montado(); a != nil {
		if estado, _ := a.sesion.Estado(); estado == sesion.Conectado {
			return a.puerto, nil
		}
		m.desmontar()
	}
	senal := make(chan struct{}, 1)
	nuevo, err := m.montar(usuario, clave, puerto, senal)
	if err != nil {
		return 0, err
	}
	m.mu.Lock()
	m.actual = nuevo
	m.mu.Unlock()
	if err := esperarConexion(ctx, senal, nuevo.sesion.Estado, espera); err != nil {
		m.desmontar()
		return 0, err
	}
	return nuevo.puerto, nil
}

// montar arranca el motor en este orden: la sesión se construye
// antes porque la red la necesita como Servidor, pero la red arranca primero. Su
// contexto no es el de la orden connect, que acaba al responder.
func (m *motorReal) montar(usuario, clave string, puerto int, senal chan<- struct{}) (*montaje, error) {
	mctx, cancelar := context.WithCancel(context.Background())
	var rd *red.Red
	s := sesion.Nueva(sesion.Opciones{
		Usuario:       usuario,
		Contrasena:    clave,
		Marcar:        m.marcar,
		PuertoEscucha: func() uint32 { return uint32(rd.Puerto()) },
		AlCambiar: func(estado sesion.Conexion, texto string) {
			m.avisarEstado(string(estado), textoEstado(estado, texto))
			select {
			case senal <- struct{}{}:
			default:
			}
		},
	})
	rd = red.Nueva(red.Opciones{Servidor: s, Puerto: puerto, IntentosPuerto: INTENTOS_PUERTO, Escuchar: m.escuchar})
	puertoReal, err := rd.Arrancar(mctx)
	if err != nil {
		rd.Cerrar()
		cancelar()
		log.Printf("[slskpuente] no se pudo abrir el puerto: %v", err)
		return nil, falloPuente{codigoPuerto, fmt.Sprintf(
			"No se pudo abrir ningún puerto de escucha de Soulseek entre %d y %d: están ocupados o bloqueados", puerto, puerto+INTENTOS_PUERTO)}
	}
	s.Arrancar(mctx)
	nuevo := &montaje{puerto: puertoReal, sesion: s, red: rd, cancelar: cancelar}
	buscar := busqueda.Nuevo(busqueda.Opciones{Servidor: s, Peers: rd,
		DuracionDe: func() time.Duration { return time.Duration(nuevo.duracion.Load()) }})
	buscar.Arrancar(mctx)
	nuevo.buscador = buscar
	nuevo.gestor = descargas.Nuevo(descargas.Opciones{Red: rd})
	nuevo.gestor.Arrancar(mctx)
	return nuevo, nil
}

// textoEstado es el texto que ve joseante para un estado de la sesión.
func textoEstado(estado sesion.Conexion, texto string) string {
	if estado == sesion.Expulsado {
		return TEXTO_EXPULSADO
	}
	return texto
}

// esperarConexion vuelve con nil en Conectado, con su fallo en Credenciales o
// Expulsado, o al agotar espera. senal avisa de cada cambio de estado.
func esperarConexion(ctx context.Context, senal <-chan struct{}, estado func() (sesion.Conexion, string), espera time.Duration) error {
	plazo := time.NewTimer(espera)
	defer plazo.Stop()
	for {
		actual, texto := estado()
		switch actual {
		case sesion.Conectado:
			return nil
		case sesion.Credenciales:
			return falloPuente{codigoCredenciales, texto}
		case sesion.Expulsado:
			return falloPuente{codigoExpulsado, TEXTO_EXPULSADO}
		}
		select {
		case <-senal:
		case <-plazo.C:
			return falloPuente{codigoInalcanzable, fmt.Sprintf("No se llegó al servidor de Soulseek en %s. %s", espera, texto)}
		case <-ctx.Done():
			return ctx.Err()
		}
	}
}

// montado devuelve el motor en marcha, o nil.
func (m *motorReal) montado() *montaje {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.actual
}

// desmontar saca el motor actual y lo para en orden. Con montajeMu tomado.
func (m *motorReal) desmontar() {
	m.mu.Lock()
	a := m.actual
	m.actual = nil
	m.mu.Unlock()
	if a == nil {
		return
	}
	a.gestor.Cerrar()
	a.buscador.Cerrar()
	a.sesion.Parar()
	a.red.Cerrar()
	a.cancelar()
}

// Cerrar para el motor si lo hay.
func (m *motorReal) Cerrar() {
	m.montajeMu.Lock()
	defer m.montajeMu.Unlock()
	m.desmontar()
}

// operativo devuelve el motor si se puede usar; si no, el fallo que lo explica.
// Reintentando no es un fallo: la sesión vuelve sola y las descargas reintentan.
func (m *motorReal) operativo() (*montaje, error) {
	a := m.montado()
	if a == nil {
		return nil, falloPuente{codigoNoConectado, "No hay conexión con Soulseek: manda antes la orden connect"}
	}
	estado, texto := a.sesion.Estado()
	switch estado {
	case sesion.Credenciales:
		return nil, falloPuente{codigoCredenciales, texto}
	case sesion.Expulsado:
		return nil, falloPuente{codigoExpulsado, TEXTO_EXPULSADO}
	}
	return a, nil
}

// Buscar lanza la búsqueda, espera a que termine y la devuelve puntuada.
func (m *motorReal) Buscar(ctx context.Context, p PeticionBusqueda) (RespuestaBusqueda, error) {
	a, err := m.operativo()
	if err != nil {
		return RespuestaBusqueda{}, err
	}
	id, err := a.lanzar(p)
	if err != nil {
		return RespuestaBusqueda{}, falloBusqueda(err)
	}
	defer a.buscador.Borrar(id)
	inst, err := a.buscador.Esperar(ctx, id)
	if err != nil {
		return RespuestaBusqueda{}, falloBusqueda(err)
	}
	lista := puntuacion.Puntuar(inst.Resultados, puntuacion.Opciones{Esperadas: p.Esperadas, Calidad: p.Calidad})
	return RespuestaBusqueda{Respuestas: inst.Respuestas, Enviadas: inst.Enviadas, Fuentes: lista.Fuentes}, nil
}

// lanzar fija la duración de esta búsqueda y la lanza, con o sin variantes.
func (a *montaje) lanzar(p PeticionBusqueda) (string, error) {
	a.lanzarMu.Lock()
	defer a.lanzarMu.Unlock()
	a.duracion.Store(int64(time.Duration(p.Segundos) * time.Second))
	if p.Variantes {
		return a.buscador.Lanzar(p.Consulta)
	}
	return a.buscador.LanzarLibre(p.Consulta)
}

// falloBusqueda da el código de un error del buscador. La cancelación pasa tal
// cual; el resto (sesión caída, buscador cerrado) es que no hay conexión útil.
func falloBusqueda(err error) error {
	switch {
	case errors.Is(err, context.Canceled):
		return err
	case errors.Is(err, busqueda.ErrDemasiadas):
		return falloPuente{codigoOcupado, err.Error()}
	case errors.Is(err, busqueda.ErrVacia):
		return falloPuente{codigoPeticion, err.Error()}
	default:
		return falloPuente{codigoNoConectado, err.Error()}
	}
}

// Descargar baja un fichero, avisa de su progreso y da los bytes finales.
func (m *motorReal) Descargar(ctx context.Context, p PeticionDescarga, avisar func(descargas.Instantanea)) (int64, error) {
	a, err := m.operativo()
	if err != nil {
		return 0, err
	}
	if err := os.MkdirAll(filepath.Dir(p.Local), permisoCarpeta); err != nil {
		return 0, falloPuente{codigoDisco, fmt.Sprintf("No se pudo crear la carpeta de %s: %v", p.Local, err)}
	}
	d, err := a.gestor.Encolar(ctx, p.Usuario, p.Ruta, p.Local, p.Tamano)
	if err != nil {
		return 0, falloEncolar(err)
	}
	go func() {
		select {
		case <-ctx.Done():
			d.Cancelar()
		case <-d.Hecho():
		}
	}()
	seguirProgreso(d, INTERVALO_PROGRESO, avisar)
	return resultadoDescarga(d.Estado())
}

// falloEncolar da el código de un error de Encolar. La tabla del protocolo no
// tiene código para «ya se está bajando»: es un rechazo.
func falloEncolar(err error) error {
	if errors.Is(err, descargas.ErrCerrado) {
		return falloPuente{codigoNoConectado, err.Error()}
	}
	return falloPuente{codigoRechazada, err.Error()}
}

// seguible es lo que seguirProgreso usa de *descargas.Descarga.
type seguible interface {
	Cambios() <-chan struct{}
	Hecho() <-chan struct{}
	Estado() descargas.Instantanea
}

// seguirProgreso avisa una vez al empezar y luego tras cada cambio, con intervalo
// como mínimo entre dos avisos. Un cambio dentro del intervalo se avisa al
// cumplirse, para no dejar a joseante con una fase vieja. Vuelve con Hecho.
func seguirProgreso(d seguible, intervalo time.Duration, avisar func(descargas.Instantanea)) {
	avisar(d.Estado())
	ultimo := time.Now()
	var pendiente <-chan time.Time
	for {
		select {
		case <-d.Hecho():
			return
		case <-d.Cambios():
			if pendiente == nil {
				pendiente = time.After(intervalo - time.Since(ultimo))
			}
		case <-pendiente:
			pendiente = nil
			avisar(d.Estado())
			ultimo = time.Now()
		}
	}
}

// resultadoDescarga convierte la foto final de una descarga en bytes o en error.
func resultadoDescarga(i descargas.Instantanea) (int64, error) {
	switch {
	case i.Fase == descargas.Completa:
		return i.Bytes, nil
	case i.Fase == descargas.Cancelada:
		return 0, falloPuente{codigoCancelada, "Descarga cancelada"}
	case i.Causa == descargas.Disco:
		return 0, falloPuente{codigoDisco, textoFinal(i)}
	case i.Fase == descargas.Agotada:
		return 0, falloPuente{codigoAgotada, textoFinal(i)}
	default:
		return 0, falloPuente{codigoRechazada, textoFinal(i)}
	}
}

// textoFinal es el error de la descarga, o uno genérico si joseante no dio ninguno.
func textoFinal(i descargas.Instantanea) string {
	if i.Error != "" {
		return i.Error
	}
	return fmt.Sprintf("La descarga de %s terminó en fase %s", i.RutaRed, i.Fase)
}

package red

import (
	"log"
	"net"
	"sync"
	"sync/atomic"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
)

// conexion es una conexión P establecida con un usuario.
type conexion struct {
	red     *Red
	usuario string
	conn    net.Conn

	mu      sync.Mutex // serializa las escrituras
	cerrada atomic.Bool
	una     sync.Once

	ultimoUso atomic.Int64 // UnixNano del último leer o escribir
}

// nuevaConexion envuelve un net.Conn ya establecido y con el init hecho.
func nuevaConexion(r *Red, usuario string, conn net.Conn) *conexion {
	c := &conexion{red: r, usuario: usuario, conn: conn}
	c.ultimoUso.Store(time.Now().UnixNano())
	return c
}

// enviar escribe un mensaje con cerrojo y plazo de escritura.
func (c *conexion) enviar(m protocolo.Mensaje) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.cerrada.Load() {
		return net.ErrClosed
	}
	c.conn.SetWriteDeadline(time.Now().Add(c.red.o.TiempoEscritura))
	if _, err := c.conn.Write(m.Trama()); err != nil {
		return err
	}
	return nil
}

// leer decodifica los mensajes de la conexión hasta que se cierre. La cuenta de
// inundación va antes de decodificar; un mensaje ilegible se registra y se
// salta hasta MaxIlegibles; más que eso, una trama grande, el EOF o un error de
// lectura la cierran.
func (c *conexion) leer() {
	defer c.cerrar()

	ventana := time.Now()
	cuenta := 0
	ilegibles := 0
	for {
		codigo, carga, err := protocolo.LeerTrama(c.conn, protocolo.DialectoPeer)
		if err != nil {
			return
		}

		if ahora := time.Now(); ahora.Sub(ventana) >= time.Second {
			ventana = ahora
			cuenta = 0
		}
		cuenta++
		if cuenta > c.red.o.MaxMensajesSeg {
			log.Printf("[soulseek/red] %q inunda la conexión: se cierra", c.usuario)
			return
		}

		mensaje, err := protocolo.DecodificarPeer(codigo, carga)
		if err != nil {
			ilegibles++
			if ilegibles > c.red.o.MaxIlegibles {
				log.Printf("[soulseek/red] %q manda demasiados mensajes ilegibles: se cierra", c.usuario)
				return
			}
			log.Printf("[soulseek/red] mensaje de peer ilegible de %q: %v", c.usuario, err)
			continue
		}

		if _, ok := mensaje.(protocolo.Ignorado); ok {
			continue
		}
		if tramaUtil(mensaje) {
			c.ultimoUso.Store(time.Now().UnixNano())
		}
		if c.red.atenderPropia(c, mensaje) {
			continue
		}
		c.red.repartir(MensajeDePeer{Usuario: c.usuario, Mensaje: mensaje})
	}
}

// cerrar da de baja la conexión y cierra el net.Conn sin esperar al cerrojo de
// escritura. Da de baja antes de cerrar el socket: así quien ve el cierre por
// el otro extremo ya la cuenta menos. Idempotente.
func (c *conexion) cerrar() {
	c.una.Do(func() {
		c.cerrada.Store(true)
		c.red.olvidar(c)
		c.conn.Close()
	})
}

// tramaUtil dice si una trama entrante renueva el reloj de inactividad: solo lo
// hacen las respuestas a cosas que pedimos nosotros (búsqueda, carpeta y
// fichero) y los avisos de una transferencia. Las peticiones del par que red
// contesta solo (UserInfoRequest, QueueUpload…) y las Ignorado no cuentan: un
// par que solo pregunta no mantiene la P viva.
func tramaUtil(m protocolo.Mensaje) bool {
	switch v := m.(type) {
	case protocolo.FileSearchResponse,
		protocolo.FolderContentsResponse,
		protocolo.TransferResponse,
		protocolo.PlaceInQueueResponse,
		protocolo.UploadFailed,
		protocolo.UploadDenied:
		return true
	case protocolo.TransferRequest:
		// De subida la atiende slsk-descargas (una descarga nuestra); de
		// bajada la contesta propias, así que no cuenta.
		return v.Direccion != protocolo.DireccionBajada
	}
	return false
}

// vigilarInactividad revisa cada Inactividad/6 las conexiones P sin tráfico, las
// cierra y purga los fallos ya enfriados.
func (r *Red) vigilarInactividad() {
	defer r.wg.Done()

	intervalo := r.o.Inactividad / divisionesRevisionInactivo
	if intervalo <= 0 {
		intervalo = time.Second
	}
	t := time.NewTicker(intervalo)
	defer t.Stop()
	for {
		select {
		case <-t.C:
			r.cerrarInactivas()
			r.purgarFallos()
		case <-r.hecho:
			return
		}
	}
}

// cerrarInactivas cierra las conexiones cuyo último uso supera Inactividad.
func (r *Red) cerrarInactivas() {
	limite := time.Now().Add(-r.o.Inactividad).UnixNano()
	r.mu.Lock()
	var muertas []*conexion
	for c := range r.conexiones {
		if c.ultimoUso.Load() < limite {
			muertas = append(muertas, c)
		}
	}
	r.mu.Unlock()
	for _, c := range muertas {
		log.Printf("[soulseek/red] %q lleva sin tráfico más de %s: se cierra la conexión", c.usuario, r.o.Inactividad)
		c.cerrar()
	}
}

// vigilarDiagnostico deja cada intervaloDiagnostico una línea con el estado de
// las conexiones, para poder confirmar la causa de una fuga de
// descriptores.
func (r *Red) vigilarDiagnostico() {
	defer r.wg.Done()

	t := time.NewTicker(intervaloDiagnostico)
	defer t.Stop()
	for {
		select {
		case <-t.C:
			r.registrarDiagnostico()
		case <-r.hecho:
			return
		}
	}
}

// registrarDiagnostico resume las conexiones vivas: P por IP, saludos en curso
// y esperas de F. Con la red cerrada no dice nada.
func (r *Red) registrarDiagnostico() {
	r.mu.Lock()
	if r.cerrada {
		r.mu.Unlock()
		return
	}
	conexionesP := len(r.conexiones)
	saludos := r.saludosTotales
	esperasF := len(r.esperas)
	porIP := make(map[string]int)
	for c := range r.conexiones {
		porIP[ipDe(c.conn)]++
	}
	r.mu.Unlock()

	ipMax, maxIP := "", 0
	for ip, n := range porIP {
		if n > maxIP {
			ipMax, maxIP = ip, n
		}
	}
	log.Printf("[soulseek/red] conexiones P=%d (por IP máx %d en %s), esperando saludo=%d, F=%d",
		conexionesP, maxIP, ipMax, saludos, esperasF)
}

// suscriptor es un canal registrado con Suscribir.
type suscriptor struct {
	codigos map[uint32]struct{}
	ch      chan MensajeDePeer
	una     sync.Once
}

// cerrar cierra el canal del suscriptor una sola vez.
func (s *suscriptor) cerrar() {
	s.una.Do(func() { close(s.ch) })
}

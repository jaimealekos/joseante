package red

import (
	"errors"
	"log"
	"net"
	"sort"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
)

// aceptar recibe conexiones entrantes hasta que se cierre la escucha. Un error
// de aceptación que no sea el cierre se reintenta con espera creciente (de
// esperaAceptarInicial a esperaAceptarMaxima) y con un solo aviso de registro
// por intervaloAvisoAceptar, no uno por vuelta.
func (r *Red) aceptar() {
	defer r.wg.Done()

	r.mu.Lock()
	ln := r.escucha
	r.mu.Unlock()

	var espera time.Duration
	var ultimoAviso time.Time
	for {
		conn, err := ln.Accept()
		if err != nil {
			r.mu.Lock()
			cerrada := r.cerrada
			r.mu.Unlock()
			if cerrada {
				return
			}
			if espera == 0 {
				espera = esperaAceptarInicial
			} else {
				espera *= 2
				if espera > esperaAceptarMaxima {
					espera = esperaAceptarMaxima
				}
			}
			if time.Since(ultimoAviso) >= intervaloAvisoAceptar {
				log.Printf("[soulseek/red] error aceptando conexión (se reintenta cada %s): %v", espera, err)
				ultimoAviso = time.Now()
			}
			time.Sleep(espera)
			continue
		}
		r.aceptadas.Add(1)
		espera = 0
		if !r.admitirSaludo(conn) {
			conn.Close()
			continue
		}
		r.lanzarEntrante(conn)
	}
}

// lanzarEntrante arranca la atención de la conexión bajo el WaitGroup y con la
// red comprobada; no lanza nada si ya está cerrada.
func (r *Red) lanzarEntrante(conn net.Conn) {
	r.mu.Lock()
	if r.cerrada {
		r.mu.Unlock()
		conn.Close()
		return
	}
	r.wg.Add(1)
	r.mu.Unlock()

	go func() {
		defer r.wg.Done()
		r.atenderEntrante(conn)
	}()
}

// admitirSaludo aplica el cupo global y por IP. Sin cupo, la conexión se cierra
// al momento.
func (r *Red) admitirSaludo(conn net.Conn) bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	ip := ipDe(conn)
	if r.saludosTotales >= r.o.MaxSaludos {
		return false
	}
	if r.saludosPorIP[ip] >= r.o.MaxSaludosPorIP {
		return false
	}
	r.saludosTotales++
	r.saludosPorIP[ip]++
	return true
}

// finSaludo libera el cupo que ocupaba una conexión entrante.
func (r *Red) finSaludo(conn net.Conn) {
	r.mu.Lock()
	defer r.mu.Unlock()
	ip := ipDe(conn)
	r.saludosTotales--
	if r.saludosPorIP[ip] <= 1 {
		delete(r.saludosPorIP, ip)
		return
	}
	r.saludosPorIP[ip]--
}

// anotarEntrante registra una conexión todavía en saludo o leyendo su token F
// para que Cerrar pueda cortarla al momento. Devuelve false si la red ya está
// cerrada.
func (r *Red) anotarEntrante(conn net.Conn) bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.cerrada {
		return false
	}
	r.entrantes[conn] = struct{}{}
	return true
}

// soltarEntrante da de baja una conexión del conjunto de entrantes.
func (r *Red) soltarEntrante(conn net.Conn) {
	r.mu.Lock()
	delete(r.entrantes, conn)
	r.mu.Unlock()
}

// atenderEntrante lee el init de una conexión entrante dentro de TiempoSaludo
// y decide qué hacer con ella.
func (r *Red) atenderEntrante(conn net.Conn) {
	defer r.finSaludo(conn)
	if !r.anotarEntrante(conn) {
		conn.Close()
		return
	}
	defer r.soltarEntrante(conn)

	conn.SetReadDeadline(time.Now().Add(r.o.TiempoSaludo))
	codigo, carga, err := protocolo.LeerTrama(conn, protocolo.DialectoInit)
	if err != nil {
		conn.Close()
		return
	}
	msg, err := protocolo.DecodificarInit(codigo, carga)
	if err != nil {
		conn.Close()
		return
	}

	switch m := msg.(type) {
	case protocolo.PeerInit:
		switch m.Tipo {
		case protocolo.TipoPeer:
			conn.SetReadDeadline(time.Time{})
			if _, err := r.registrarP(m.Usuario, conn); err != nil && !errors.Is(err, ErrCerrada) {
				r.avisarRechazoP(err)
			}
		case protocolo.TipoFichero:
			token, err := protocolo.LeerInicioFichero(conn)
			if err != nil {
				conn.Close()
				return
			}
			conn.SetReadDeadline(time.Time{})
			r.entregarFichero(m.Usuario, token, conn)
		default:
			conn.Close()
		}
	case protocolo.PierceFireWall:
		// La conexión pasa a ser una P establecida: fuera el plazo de saludo.
		conn.SetReadDeadline(time.Time{})
		r.recibirPierce(m.Token, conn)
	default:
		conn.Close()
	}
}

// registrarP da de alta una conexión P para usuario y lanza su lectura. Si ya
// había otra, la nueva sustituye a la vieja para enviar y la vieja se cierra.
// Se aplica el tope por IP y, si se llegó al global, se cierran primero las P
// inactivas más viejas. Sin hueco, la nueva se rechaza y se cierra. En los
// fallos la conexión ya queda cerrada.
func (r *Red) registrarP(usuario string, conn net.Conn) (*conexion, error) {
	c := nuevaConexion(r, usuario, conn)
	ip := ipDe(conn)
	r.mu.Lock()
	if r.cerrada {
		r.mu.Unlock()
		conn.Close()
		return nil, ErrCerrada
	}
	vieja := r.pConns[usuario]
	// Tope por IP: no se cuenta la vieja que se sustituye, para que el mismo
	// usuario pueda reconectar.
	if r.contarPPorIP(ip, vieja) >= r.o.MaxConexionesPPorIP {
		r.mu.Unlock()
		conn.Close()
		return nil, errDemasiadasConexiones
	}
	var muertas []*conexion
	if !r.hacerHuecoP(vieja, &muertas) {
		r.mu.Unlock()
		conn.Close()
		for _, m := range muertas {
			m.cerrar()
		}
		return nil, errDemasiadasConexiones
	}
	r.pConns[usuario] = c
	r.conexiones[c] = struct{}{}
	r.wg.Add(1)
	r.mu.Unlock()

	for _, m := range muertas {
		m.cerrar()
	}
	if vieja != nil && vieja != c {
		vieja.cerrar()
	}

	go func() {
		defer r.wg.Done()
		c.leer()
	}()
	return c, nil
}

// contarPPorIP cuenta las P vivas con esa IP remota, sin contar excluir (la
// conexión del mismo usuario que se va a sustituir). Se llama con r.mu tomado.
func (r *Red) contarPPorIP(ip string, excluir *conexion) int {
	n := 0
	for c := range r.conexiones {
		if c == excluir {
			continue
		}
		if ipDe(c.conn) == ip {
			n++
		}
	}
	return n
}

// hacerHuecoP cierra las conexiones P inactivas más viejas si se llegó al tope,
// contando que la P sustituida (vieja, si no es nil) ya libera su sitio. Se
// llama con r.mu tomado; las elegidas se sacan de los registros y se apuntan en
// muertas para cerrarlas fuera del cerrojo. Devuelve false si aun así no hay
// hueco (ninguna inactiva) y hay que rechazar la nueva.
func (r *Red) hacerHuecoP(vieja *conexion, muertas *[]*conexion) bool {
	ocupados := len(r.conexiones)
	if vieja != nil {
		ocupados-- // su sitio se libera al sustituirla
	}
	if ocupados < r.o.MaxConexionesP {
		return true
	}
	limite := time.Now().Add(-r.o.Inactividad).UnixNano()
	candidatas := make([]*conexion, 0, len(r.conexiones))
	for c := range r.conexiones {
		if c == vieja {
			continue
		}
		if c.ultimoUso.Load() < limite {
			candidatas = append(candidatas, c)
		}
	}
	sort.Slice(candidatas, func(i, j int) bool {
		return candidatas[i].ultimoUso.Load() < candidatas[j].ultimoUso.Load()
	})
	for _, c := range candidatas {
		if ocupados < r.o.MaxConexionesP {
			break
		}
		delete(r.conexiones, c)
		if r.pConns[c.usuario] == c {
			delete(r.pConns, c.usuario)
		}
		*muertas = append(*muertas, c)
		ocupados--
	}
	return ocupados < r.o.MaxConexionesP
}

// avisarRechazoP cuenta una P rechazada por tope y deja, como mucho una vez por
// intervaloAvisoRechazo, una línea con los rechazos acumulados desde el aviso
// anterior.
func (r *Red) avisarRechazoP(err error) {
	r.mu.Lock()
	r.rechazosP++
	n := r.rechazosP
	if time.Since(r.ultimoAvisoP) < intervaloAvisoRechazo {
		r.mu.Unlock()
		return
	}
	r.rechazosP = 0
	r.ultimoAvisoP = time.Now()
	r.mu.Unlock()
	log.Printf("[soulseek/red] %d conexiones P rechazadas por el tope: %v", n, err)
}

// recibirPierce entrega la conexión a un intento saliente pendiente con ese
// token (mitad indirecta). Sin intento, se cierra.
func (r *Red) recibirPierce(token uint32, conn net.Conn) {
	r.mu.Lock()
	it := r.intentosPorToken[token]
	r.mu.Unlock()
	if it == nil {
		conn.Close()
		return
	}
	it.anotarConn(conn)
	if !it.enviar(eventoIntento{tipo: evPierce, conn: conn}) {
		conn.Close()
	}
}

// ipDe identifica la IP remota de una conexión para el cupo por IP.
func ipDe(conn net.Conn) string {
	if a, ok := conn.RemoteAddr().(*net.TCPAddr); ok {
		return a.IP.String()
	}
	return conn.RemoteAddr().String()
}

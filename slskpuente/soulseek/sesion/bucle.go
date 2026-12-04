// Bucle de conexión: marcar, login, secuencia de arranque, lectura, vigilante
// de silencio y esperas entre reintentos. Cada conexión vive en este bucle;
// las órdenes externas lo despiertan con señales o cierran la conexión.
package sesion

import (
	"context"
	"errors"
	"log"
	"math"
	"net"
	"sync"
	"sync/atomic"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
)

// Mensajes literales que guarda Estado y devuelve ProbarLogin.
const (
	msgRelogged     = "Se ha abierto la cuenta en otro cliente de Soulseek: pulsa Conectar para recuperarla"
	msgTimeoutLogin = "El servidor de Soulseek no contestó al login en 30 s"
	msgNoResponde   = "El servidor no responde"
)

// corteTipo describe cómo terminó un intento de conexión.
type corteTipo int

const (
	corteFallo        corteTipo = iota // marcar, login o lectura fallaron: cuenta como fallo
	corteLleno                         // SVRFULL: espera con tope lleno
	corteVersion                       // INVALIDVERSION: pasa a Caido
	corteCredenciales                  // rechazo de cuenta: espera manual
	corteExpulsado                     // Relogged: espera manual
	corteDesconectado                  // Desconectar: espera manual
	corteParado                        // contexto cancelado
)

// Arrancar lanza el bucle de conexión en su gorrutina y vuelve al momento.
// Termina al cancelar ctx o con Parar. Llamarlo dos veces no hace nada.
func (s *Sesion) Arrancar(ctx context.Context) {
	s.mu.Lock()
	if s.arrancada {
		s.mu.Unlock()
		return
	}
	ctxBucle, cancelar := context.WithCancel(ctx)
	s.arrancada = true
	s.cancelar = cancelar
	s.terminado = make(chan struct{})
	s.fallos = 0
	s.reiniciar = false
	if s.o.EmpezarDesconectada {
		// Empieza quieta, como tras Desconectar: el bucle no marca hasta que
		// llegue Reconectar.
		s.conexion = Desconectado
	}
	s.mu.Unlock()
	go s.bucle(ctxBucle)
}

// Parar cierra la conexión, espera a que el bucle acabe y deja Apagado.
func (s *Sesion) Parar() {
	s.mu.Lock()
	arrancada := s.arrancada
	cancelar := s.cancelar
	conn := s.conn
	terminado := s.terminado
	s.mu.Unlock()

	if !arrancada {
		s.cambiarEstado(Apagado, "")
		return
	}
	if cancelar != nil {
		cancelar()
	}
	if conn != nil {
		conn.Close()
	}
	if terminado != nil {
		<-terminado
	}
}

// Reconectar sale de Expulsado, Credenciales, Desconectado, Caido o
// Reintentando: pone a cero los fallos y marca ya. En Conectado o Conectando no
// hace nada.
func (s *Sesion) Reconectar() {
	s.mu.Lock()
	if !s.arrancada {
		s.mu.Unlock()
		return
	}
	if s.conexion == Conectado || s.conexion == Conectando {
		s.mu.Unlock()
		return
	}
	s.fallos = 0
	s.mu.Unlock()
	s.despertar()
}

// Desconectar cierra la conexión actual y deja la sesión quieta en
// Desconectado: no reintenta hasta Reconectar o CambiarCuenta. Si ya estaba
// Desconectado, o no está arrancada, no hace nada.
func (s *Sesion) Desconectar() {
	s.mu.Lock()
	if !s.arrancada || s.conexion == Desconectado {
		s.mu.Unlock()
		return
	}
	estado := s.conexion
	s.desconectar = true
	conn := s.conn
	s.mu.Unlock()
	if conn != nil {
		conn.Close()
	}
	s.cambiarEstado(Desconectado, "")
	// Solo hay que despertar al bucle si duerme una espera (Reintentando o
	// Caido); en Conectado/Conectando basta cerrar la conexión, y en
	// Expulsado/Credenciales ya está parado. Señalar siempre dejaría una
	// señal pendiente que reconectaría al instante.
	if estado == Reintentando || estado == Caido {
		s.despertar()
	}
}

// estaDesconectando dice si Desconectar pidió parar el intento en curso.
func (s *Sesion) estaDesconectando() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.desconectar
}

// olvidarDesconexion limpia el indicador una vez atendido: la sesión se queda
// en Desconectado y un Reconectar/CambiarCuenta posterior debe poder arrancar.
func (s *Sesion) olvidarDesconexion() {
	s.mu.Lock()
	s.desconectar = false
	s.mu.Unlock()
}

// prepararIntento cancela las órdenes ya atendidas y, si toca, pasa a
// Conectando, todo bajo un mismo cerrojo. Devuelve false si Desconectar pidió
// parar antes de empezar: entonces hay que quedarse en Desconectado.
func (s *Sesion) prepararIntento(ponerConectando bool) bool {
	s.mu.Lock()
	if s.desconectar {
		s.desconectar = false
		s.mu.Unlock()
		return false
	}
	s.reiniciar = false
	s.desconectar = false
	cambio := false
	var cb func(Conexion, string)
	if ponerConectando {
		cambio = s.conexion != Conectando
		s.conexion = Conectando
		s.ultimoError = ""
		cb = s.o.AlCambiar
	}
	s.mu.Unlock()
	if cambio && cb != nil {
		cb(Conectando, "")
	}
	return true
}

// CambiarCuenta guarda la cuenta nueva; si estaba arrancada, cierra la
// conexión actual (si la hay) y vuelve a conectar con fallos a cero.
func (s *Sesion) CambiarCuenta(usuario, contrasena string) {
	s.mu.Lock()
	s.usuario = usuario
	s.contrasena = contrasena
	arrancada := s.arrancada
	conn := s.conn
	s.fallos = 0
	if arrancada {
		s.reiniciar = true
	}
	s.mu.Unlock()

	if arrancada {
		if conn != nil {
			conn.Close()
		}
		s.despertar()
	}
}

// bucle es la gorrutina que mantiene viva la conexión hasta que se para.
func (s *Sesion) bucle(ctx context.Context) {
	defer s.terminarBucle()
	for {
		if ctx.Err() != nil {
			return
		}
		estado, _ := s.Estado()
		if estado == Expulsado || estado == Credenciales || estado == Desconectado {
			if !s.esperarSenal(ctx) {
				return
			}
		}
		// Una orden anterior (señal, reinicio o desconexión) ya está atendida:
		// se limpia y, si toca, se pasa a Conectando todo bajo un mismo
		// cerrojo, para que un Desconectar concurrente no se pierda.
		if !s.prepararIntento(estado != Caido) {
			s.cambiarEstado(Desconectado, "")
			continue
		}
		select {
		case <-s.senal:
		default:
		}
		tipo, msg := s.conectar(ctx)

		s.mu.Lock()
		reiniciar := s.reiniciar
		s.reiniciar = false
		s.mu.Unlock()
		if tipo == corteParado {
			return
		}
		if reiniciar {
			// CambiarCuenta manda: se descarta cualquier desconexión anterior.
			s.olvidarDesconexion()
			continue
		}
		// Si Desconectar llegó entre el intento y esta decisión, manda él: no
		// hay que pisar Desconectado con Reintentando.
		if s.estaDesconectando() {
			tipo, msg = corteDesconectado, ""
		}
		switch tipo {
		case corteExpulsado:
			s.cambiarEstado(Expulsado, msg)
			continue
		case corteCredenciales:
			s.cambiarEstado(Credenciales, msg)
			continue
		case corteDesconectado:
			s.olvidarDesconexion()
			s.cambiarEstado(Desconectado, "")
			continue
		case corteVersion:
			s.marcarFallido()
			s.cambiarEstado(Caido, msg)
			if !s.esperar(ctx, s.o.EsperaCaido) {
				return
			}
			continue
		}
		fallos := s.marcarFallido()
		if fallos >= s.o.IntentosCaido {
			s.cambiarEstado(Caido, msg)
			if !s.esperar(ctx, s.o.EsperaCaido) {
				return
			}
			continue
		}
		cambio := s.cambiarEstado(Reintentando, msg)
		espera := s.calcularEspera(fallos, tipo == corteLleno)
		if cambio {
			log.Printf("[soulseek/sesion] reintento en %.0f s", espera.Seconds())
		}
		if !s.esperar(ctx, espera) {
			return
		}
	}
}

// terminarBucle deja la sesión Apagado y cierra el canal de terminación.
func (s *Sesion) terminarBucle() {
	s.cambiarEstado(Apagado, "")
	s.mu.Lock()
	s.arrancada = false
	conn := s.conn
	s.conn = nil
	terminado := s.terminado
	s.mu.Unlock()
	if conn != nil {
		conn.Close()
	}
	if terminado != nil {
		close(terminado)
	}
}

// conectar hace un intento completo: marcar, login, secuencia y lectura hasta
// que la conexión muere o el contexto se cancela.
func (s *Sesion) conectar(ctx context.Context) (corteTipo, string) {
	ctxLogin, cancelar := context.WithTimeout(ctx, s.o.TiempoLogin)
	defer cancelar()
	limite := time.Now().Add(s.o.TiempoLogin)

	conn, err := s.o.Marcar(ctxLogin, s.o.Direccion)
	if err != nil {
		if ctx.Err() != nil {
			return corteParado, ""
		}
		if s.estaDesconectando() {
			return corteDesconectado, ""
		}
		return corteFallo, "No se pudo conectar con " + s.o.Direccion + ": " + err.Error()
	}
	s.mu.Lock()
	s.conn = conn
	s.mu.Unlock()
	defer func() {
		conn.Close()
		s.mu.Lock()
		if s.conn == conn {
			s.conn = nil
		}
		s.mu.Unlock()
	}()
	// Desconectar pudo llegar mientras se marcaba (sin conexión todavía): el
	// intento se descarta en cuanto vuelve Marcar.
	if s.estaDesconectando() {
		return corteDesconectado, ""
	}

	usuario := s.Usuario()
	peticion := protocolo.Login{Usuario: usuario, Contrasena: s.clave()}
	if err := s.escribirHasta(conn, peticion, limite); err != nil {
		if ctx.Err() != nil {
			return corteParado, ""
		}
		if s.estaDesconectando() {
			return corteDesconectado, ""
		}
		return corteFallo, "No se pudo enviar al servidor de Soulseek: " + err.Error()
	}

	login := false
	for !login {
		if err := conn.SetReadDeadline(limite); err != nil {
			return corteFallo, "Se cortó la conexión con el servidor de Soulseek: " + err.Error()
		}
		codigo, carga, err := protocolo.LeerTrama(conn, protocolo.DialectoServidor)
		if err != nil {
			if ctx.Err() != nil {
				return corteParado, ""
			}
			if s.estaDesconectando() {
				return corteDesconectado, ""
			}
			if esTimeout(err) {
				return corteFallo, msgTimeoutLogin
			}
			return corteFallo, "Se cortó la conexión con el servidor de Soulseek: " + err.Error()
		}
		m, derr := protocolo.DecodificarServidor(codigo, carga)
		if derr != nil {
			registrar("mensaje de servidor con error: %v", derr)
			continue
		}
		switch v := m.(type) {
		case protocolo.Relogged:
			return corteExpulsado, msgRelogged
		case protocolo.LoginRecibido:
			if !v.Ok {
				return rechazoLogin(v.Motivo, v.Detalle, usuario)
			}
			registrar("saludo del servidor: %q (nos ve como %s)", v.Saludo, v.IP)
			login = true
		default:
			s.repartir(m)
		}
	}

	if err := conn.SetReadDeadline(time.Time{}); err != nil {
		if s.estaDesconectando() {
			return corteDesconectado, ""
		}
		return corteFallo, "Se cortó la conexión con el servidor de Soulseek: " + err.Error()
	}
	secuencia := []protocolo.Mensaje{
		protocolo.SetWaitPort{Puerto: s.o.PuertoEscucha()},
		protocolo.SetStatus{Estado: 2},
		protocolo.SharedFoldersFiles{},
		protocolo.HaveNoParent{SinPadre: true},
		protocolo.BranchLevel{},
		protocolo.BranchRoot{Raiz: usuario},
		protocolo.AcceptChildren{Acepta: false},
	}
	for _, m := range secuencia {
		if err := s.escribir(conn, m); err != nil {
			if ctx.Err() != nil {
				return corteParado, ""
			}
			if s.estaDesconectando() {
				return corteDesconectado, ""
			}
			return corteFallo, "Se cortó la conexión con el servidor de Soulseek: " + err.Error()
		}
	}
	s.cambiarEstado(Conectado, "")
	return s.conexionViva(ctx, conn)
}

// rechazoLogin traduce el motivo de rechazo a un corte y su mensaje.
func rechazoLogin(motivo, detalle, usuario string) (corteTipo, string) {
	switch motivo {
	case "INVALIDPASS":
		return corteCredenciales, "Contraseña incorrecta para " + usuario + ": corrígela en Configuración › Módulos › Soulseek"
	case "INVALIDUSERNAME":
		return corteCredenciales, "Nombre de usuario no válido para Soulseek (" + detalle + "): cámbialo en Configuración › Módulos › Soulseek"
	case "EMPTYPASSWORD":
		return corteCredenciales, "Falta la contraseña de Soulseek: escríbela en Configuración › Módulos › Soulseek"
	case "SVRPRIVATE":
		return corteCredenciales, "El servidor de Soulseek no admite cuentas nuevas ahora: usa una cuenta que ya exista"
	case "SVRFULL":
		return corteLleno, "El servidor de Soulseek está lleno: se reintenta solo"
	case "INVALIDVERSION":
		return corteVersion, "El servidor de Soulseek rechaza la versión de joseante (177/1): hay que actualizar joseante"
	default:
		return corteFallo, "El servidor de Soulseek rechazó el login (" + motivo + ")"
	}
}

// conexionViva lee y reparte mensajes mientras vigila el silencio del
// servidor. Vuelve cuando la conexión muere o se cancela el contexto.
func (s *Sesion) conexionViva(ctx context.Context, conn net.Conn) (corteTipo, string) {
	conectadoEn := time.Now()
	var ultimoNs atomic.Int64 // instante de la última trama leída, aunque no decodifique
	ultimoNs.Store(conectadoEn.UnixNano())
	pingEnviado := false

	revision := s.o.SilencioPing / 4
	if revision > 5*time.Second {
		revision = 5 * time.Second
	}
	if revision <= 0 {
		revision = time.Second
	}

	mensajes := make(chan protocolo.Mensaje, 16)
	errores := make(chan error, 1)
	pararLector := make(chan struct{})
	var lector sync.WaitGroup
	lector.Add(1)
	go func() {
		defer lector.Done()
		defer close(mensajes)
		rastro := nuevoRastroLogin(conectadoEn)
		defer rastro.cerrar()
		for {
			codigo, carga, err := protocolo.LeerTrama(conn, protocolo.DialectoServidor)
			if err != nil {
				select {
				case errores <- err:
				case <-pararLector:
				}
				return
			}
			ultimoNs.Store(time.Now().UnixNano())
			rastro.anotar(time.Now(), codigo, carga)
			m, derr := protocolo.DecodificarServidor(codigo, carga)
			if derr != nil {
				registrar("mensaje de servidor con error: %v", derr)
				continue
			}
			select {
			case mensajes <- m:
			case <-pararLector:
				return
			}
		}
	}()
	defer func() {
		close(pararLector)
		conn.Close() // desbloquea la lectura pendiente
		lector.Wait()
	}()

	temporizador := time.NewTicker(revision)
	defer temporizador.Stop()

	for {
		select {
		case m, abierto := <-mensajes:
			if !abierto {
				return s.corteLectura(ctx, conectadoEn, <-errores)
			}
			if _, relog := m.(protocolo.Relogged); relog {
				return corteExpulsado, msgRelogged
			}
			s.repartir(m)
		case err := <-errores:
			return s.corteLectura(ctx, conectadoEn, err)
		case <-temporizador.C:
			inactivo := time.Since(time.Unix(0, ultimoNs.Load()))
			if inactivo < s.o.SilencioPing {
				pingEnviado = false // llegó algo tras el ping: el vigilante se rearma
			}
			if !pingEnviado && inactivo >= s.o.SilencioPing {
				if err := s.escribir(conn, protocolo.ServerPing{}); err != nil {
					return s.corteLectura(ctx, conectadoEn, err)
				}
				pingEnviado = true
			}
			if inactivo >= s.o.SilencioPing+s.o.SilencioMuerte {
				conn.Close()
				s.resetSiEstable(conectadoEn)
				if s.estaDesconectando() {
					return corteDesconectado, ""
				}
				return corteFallo, msgNoResponde
			}
		case <-ctx.Done():
			return corteParado, ""
		}
	}
}

// corteLectura decide el corte tras un error de lectura y, si la conexión
// estuvo Estable, pone los fallos a cero.
func (s *Sesion) corteLectura(ctx context.Context, conectadoEn time.Time, err error) (corteTipo, string) {
	s.resetSiEstable(conectadoEn)
	if ctx.Err() != nil {
		return corteParado, ""
	}
	if s.estaDesconectando() {
		return corteDesconectado, ""
	}
	return corteFallo, "Se cortó la conexión con el servidor de Soulseek: " + err.Error()
}

// resetSiEstable pone los fallos a cero si la conexión duró al menos Estable.
func (s *Sesion) resetSiEstable(conectadoEn time.Time) {
	if time.Since(conectadoEn) >= s.o.Estable {
		s.resetFallos()
	}
}

// marcarFallido suma un fallo seguido y devuelve el total.
func (s *Sesion) marcarFallido() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.fallos++
	return s.fallos
}

// resetFallos pone a cero el contador de fallos seguidos.
func (s *Sesion) resetFallos() {
	s.mu.Lock()
	s.fallos = 0
	s.mu.Unlock()
}

// calcularEspera aplica la espera exponencial con tope y variación aleatoria.
func (s *Sesion) calcularEspera(fallos int, lleno bool) time.Duration {
	tope := s.o.EsperaTope
	if lleno {
		tope = s.o.EsperaTopeLleno
	}
	d := float64(s.o.EsperaBase) * math.Pow(s.o.FactorEspera, float64(fallos))
	if d > float64(tope) {
		d = float64(tope)
	}
	d *= 1 + s.o.Variacion*(2*s.o.Azar()-1)
	return time.Duration(d)
}

// esperar duerme hasta el plazo, una señal de reconexión o la cancelación.
func (s *Sesion) esperar(ctx context.Context, d time.Duration) bool {
	if d <= 0 {
		select {
		case <-ctx.Done():
			return false
		default:
			return true
		}
	}
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-t.C:
		return true
	case <-s.senal:
		return true
	}
}

// esperarSenal espera indefinidamente a Reconectar/CambiarCuenta o al cierre.
func (s *Sesion) esperarSenal(ctx context.Context) bool {
	select {
	case <-ctx.Done():
		return false
	case <-s.senal:
		return true
	}
}

// esTimeout dice si un error de red es un vencimiento de plazo.
func esTimeout(err error) bool {
	var ne net.Error
	return errors.As(err, &ne) && ne.Timeout()
}

// Login de prueba en una conexión aparte, para el botón «Probar» de la
// configuración. No toca la sesión principal.
package sesion

import (
	"context"
	"errors"
	"fmt"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
)

// topePrueba es el plazo máximo del login de prueba.
const topePrueba = 15 * time.Second

// Probar hace un login de prueba con esa cuenta. Si es la misma cuenta
// (usuario y contraseña) de esta sesión y está Conectado, devuelve nil sin
// abrir nada: un segundo login con éxito echaría a esta sesión (Relogged).
func (s *Sesion) Probar(ctx context.Context, usuario, contrasena string) error {
	s.mu.Lock()
	estado := s.conexion
	mismo := usuario == s.usuario && contrasena == s.contrasena
	dir := s.o.Direccion
	marcar := s.o.Marcar
	s.mu.Unlock()
	if mismo && estado == Conectado {
		return nil
	}
	return ProbarLogin(ctx, dir, marcar, usuario, contrasena)
}

// ProbarLogin abre una conexión aparte, manda Login, espera la respuesta y
// cierra. Tope de 15 s aunque ctx dure más. nil = credenciales aceptadas.
func ProbarLogin(ctx context.Context, direccion string, marcar Marcador, usuario, contrasena string) error {
	if direccion == "" {
		direccion = direccionPorDefecto
	}
	if marcar == nil {
		marcar = marcadorPorDefecto
	}
	plazo := topePrueba
	if fin, ok := ctx.Deadline(); ok {
		if restante := time.Until(fin); restante < plazo {
			plazo = restante
		}
	}
	ctx, cancelar := context.WithTimeout(ctx, plazo)
	defer cancelar()
	limite := time.Now().Add(plazo)

	conn, err := marcar(ctx, direccion)
	if err != nil {
		return fmt.Errorf("No se pudo conectar con %s: %w", direccion, err)
	}
	defer conn.Close()
	// Al cancelar ctx se cierra la conexión y la lectura bloqueada se libera.
	defer context.AfterFunc(ctx, func() { conn.Close() })()

	if err := conn.SetWriteDeadline(limite); err != nil {
		return fmt.Errorf("No se pudo enviar al servidor de Soulseek: %w", err)
	}
	if err := escribirTodo(conn, protocolo.Login{Usuario: usuario, Contrasena: contrasena}.Trama()); err != nil {
		return fmt.Errorf("No se pudo enviar al servidor de Soulseek: %w", err)
	}
	for {
		if err := conn.SetReadDeadline(limite); err != nil {
			return fmt.Errorf("Se cortó la conexión con el servidor de Soulseek: %w", err)
		}
		codigo, carga, err := protocolo.LeerTrama(conn, protocolo.DialectoServidor)
		if err != nil {
			if errors.Is(ctx.Err(), context.DeadlineExceeded) || esTimeout(err) {
				return errors.New("El servidor de Soulseek no contestó al login")
			}
			if ctx.Err() != nil {
				return fmt.Errorf("Se canceló la prueba de login: %w", ctx.Err())
			}
			return fmt.Errorf("Se cortó la conexión con el servidor de Soulseek: %w", err)
		}
		m, derr := protocolo.DecodificarServidor(codigo, carga)
		if derr != nil {
			registrar("mensaje de servidor con error: %v", derr)
			continue
		}
		switch v := m.(type) {
		case protocolo.Relogged:
			return errors.New(msgRelogged)
		case protocolo.LoginRecibido:
			if v.Ok {
				return nil
			}
			_, msg := rechazoLogin(v.Motivo, v.Detalle, usuario)
			return errors.New(msg)
		}
	}
}

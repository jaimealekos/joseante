// Petición del contenido de una carpeta de un usuario: se manda un
// FolderContentsRequest con token propio y se espera la respuesta casándola por
// token o por carpeta (hay clientes que contestan con otro token).
package descargas

import (
	"context"
	"fmt"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
)

// esperaCarpeta es una FolderContents pendiente de respuesta.
type esperaCarpeta struct {
	usuario string
	token   uint32
	carpeta string
	ch      chan []protocolo.Carpeta
}

// FolderContents pide la lista de una carpeta (ruta de red, con '\') y espera
// la respuesta como mucho EsperaCarpeta o lo que dure ctx.
func (g *Gestor) FolderContents(ctx context.Context, usuario, carpeta string) ([]protocolo.Carpeta, error) {
	g.mu.Lock()
	if g.cerrado {
		g.mu.Unlock()
		return nil, ErrCerrado
	}
	e := &esperaCarpeta{
		usuario: usuario,
		token:   protocolo.NuevoToken(),
		carpeta: carpeta,
		ch:      make(chan []protocolo.Carpeta, 1),
	}
	g.carpetas = append(g.carpetas, e)
	g.mu.Unlock()

	if err := g.o.Red.Enviar(ctx, usuario, protocolo.FolderContentsRequest{Token: e.token, Carpeta: carpeta}); err != nil {
		g.quitarCarpeta(e)
		return nil, fmt.Errorf("No se pudo pedir la carpeta a %s: %v", usuario, err)
	}

	timer := time.NewTimer(g.o.EsperaCarpeta)
	defer timer.Stop()
	select {
	case carpetas := <-e.ch:
		return carpetas, nil
	case <-timer.C:
		g.quitarCarpeta(e)
		return nil, fmt.Errorf("%w: %s no mandó la lista de %s en %s",
			ErrSinRespuesta, usuario, carpeta, segundos(g.o.EsperaCarpeta))
	case <-ctx.Done():
		g.quitarCarpeta(e)
		return nil, ctx.Err()
	case <-g.hecho:
		g.quitarCarpeta(e)
		return nil, ErrCerrado
	}
}

// entregarCarpeta casa una FolderContentsResponse con su espera: mismo usuario
// y mismo token, o (con clientes que contestan con otro token, incluido 0) la
// misma carpeta.
func (g *Gestor) entregarCarpeta(usuario string, resp protocolo.FolderContentsResponse) {
	g.mu.Lock()
	var elegida *esperaCarpeta
	for i, e := range g.carpetas {
		if e.usuario == usuario && (e.token == resp.Token || e.carpeta == resp.Carpeta) {
			elegida = e
			g.carpetas = append(g.carpetas[:i], g.carpetas[i+1:]...)
			break
		}
	}
	g.mu.Unlock()
	if elegida != nil {
		elegida.ch <- resp.Carpetas
	}
}

// quitarCarpeta retira una espera pendiente.
func (g *Gestor) quitarCarpeta(e *esperaCarpeta) {
	g.mu.Lock()
	for i, w := range g.carpetas {
		if w == e {
			g.carpetas = append(g.carpetas[:i], g.carpetas[i+1:]...)
			break
		}
	}
	g.mu.Unlock()
}

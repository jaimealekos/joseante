// Recepción de un fichero por la conexión F: escribe en .part con reanudación,
// comprueba el tamaño, detecta atascos y desplazamientos ignorados, y renombra
// al terminar. La F la cierra quien baja.
package descargas

import (
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"os"
	"path/filepath"
	"time"

	"joseante/slskpuente/soulseek/protocolo"
)

// recepcion es el desenlace de recibirFichero.
type recepcion struct {
	completa  bool  // fichero renombrado a RutaLocal
	cancelada bool  // la cortó Cancelar o su contexto
	terminal  bool  // el peer la rechazó de forma definitiva (ya fijado el estado)
	disco     bool  // fallo local definitivo (Disco)
	causa     Causa // fallo temporal reintentable
	mensaje   string
}

// lectura es el resultado de una lectura de la F.
type lectura struct {
	datos []byte
	err   error
}

// recibirFichero lee la conexión F hasta el tamaño anunciado (o el EOF si el
// tamaño es desconocido), guardando los bytes en .part. No fija la instantánea
// salvo el progreso: el estado final lo decide quien la llama.
func recibirFichero(d *Descarga, conn net.Conn) recepcion {
	o := d.g.o
	// La F se cierra siempre al salir, sea cual sea el desenlace.
	defer conn.Close()

	if err := os.MkdirAll(filepath.Dir(d.rutaLocal), 0o755); err != nil {
		return recepcion{disco: true, mensaje: fmt.Sprintf("No se pudo escribir %s: %v", d.rutaLocal, err)}
	}
	part := d.rutaLocal + ".part"
	var desde int64
	if info, err := os.Stat(part); err == nil {
		desde = info.Size()
	} else if !os.IsNotExist(err) {
		return recepcion{disco: true, mensaje: fmt.Sprintf("No se pudo escribir %s: %v", part, err)}
	}
	total := d.total()
	if total >= 0 && desde > total {
		if err := os.Remove(part); err != nil && !os.IsNotExist(err) {
			return recepcion{disco: true, mensaje: fmt.Sprintf("No se pudo escribir %s: %v", part, err)}
		}
		desde = 0
	}
	if total >= 0 {
		carpeta := filepath.Dir(d.rutaLocal)
		libre, err := o.EspacioLibre(carpeta)
		if err != nil {
			// Sin saber el espacio se sigue: si falta, fallará la escritura.
			log.Printf("soulseek/descargas: no se pudo medir el espacio libre de %s: %v", carpeta, err)
		} else if uint64(total-desde) > libre {
			return recepcion{disco: true, mensaje: fmt.Sprintf("No hay espacio en %s: faltan %d bytes y quedan %d", carpeta, total-desde, libre)}
		}
	}

	// Escribir el desplazamiento de reanudación.
	_ = conn.SetWriteDeadline(time.Now().Add(o.Atasco))
	if _, err := conn.Write(protocolo.CodificarDesplazamiento(desde)); err != nil {
		return recepcion{causa: Corto, mensaje: fmt.Sprintf("No se pudo escribir en la conexión de %s: %v", d.usuario, err)}
	}
	d.fijar(func(e *Instantanea) { e.Fase = Descargando; e.Espera, e.Motivo = EsperaNinguna, ""; e.Bytes = desde })
	d.mu.Lock()
	d.muestras = nil
	d.mu.Unlock()

	f, err := os.OpenFile(part, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		return recepcion{disco: true, mensaje: fmt.Sprintf("No se pudo escribir %s: %v", part, err)}
	}
	defer func() {
		if f != nil {
			f.Close()
		}
	}()
	// borrarPart cierra el fichero antes de borrarlo: en Windows no se puede
	// quitar un fichero abierto.
	borrarPart := func() {
		if f != nil {
			f.Close()
			f = nil
		}
		os.Remove(part)
	}

	resultados := make(chan lectura, 1)
	leer := func() {
		buf := make([]byte, o.Trozo)
		_ = conn.SetReadDeadline(time.Now().Add(o.Atasco))
		n, err := conn.Read(buf)
		resultados <- lectura{datos: buf[:n], err: err}
	}
	go leer()

	escritos := desde
bucle:
	for {
		select {
		case <-d.ctx.Done():
			conn.Close()
			return recepcion{cancelada: true}
		case m := <-d.bufer:
			switch msg := m.Mensaje.(type) {
			case protocolo.UploadFailed:
				conn.Close()
				return recepcion{causa: SubidaFallida, mensaje: fmt.Sprintf("%s canceló la subida", d.usuario)}
			case protocolo.UploadDenied:
				conn.Close()
				terminal, mensaje := d.denegar(msg.Motivo)
				if terminal {
					return recepcion{terminal: true, mensaje: mensaje}
				}
				return recepcion{causa: RechazoTemporal, mensaje: mensaje}
			}
		case r := <-resultados:
			if len(r.datos) > 0 {
				if total >= 0 && int64(len(r.datos)) > total-escritos {
					conn.Close()
					if desde > 0 {
						borrarPart()
						return recepcion{causa: DesplazamientoIgnorado, mensaje: d.mensajeDesplazamiento()}
					}
					borrarPart()
					return recepcion{causa: Corto, mensaje: fmt.Sprintf("%s mandó más bytes de los anunciados", d.usuario)}
				}
				// Sin tamaño anunciado (falta o no cabe en int64) el único freno
				// a un par que manda sin fin es este tope.
				if escritos+int64(len(r.datos)) > o.MaxTamanoFichero {
					conn.Close()
					borrarPart()
					d.terminar(Rechazada, TamanoExcesivo, d.mensajeTope())
					return recepcion{terminal: true}
				}
				if _, err := f.Write(r.datos); err != nil {
					return recepcion{disco: true, mensaje: fmt.Sprintf("No se pudo escribir %s: %v", part, err)}
				}
				escritos += int64(len(r.datos))
				d.anotarBytes(int64(len(r.datos)))
			}

			if total >= 0 && escritos >= total {
				// Verificación de reanudación: al llegar al total, si partíamos
				// de un .part, el peer no debe mandar nada más.
				if desde > 0 {
					_ = conn.SetReadDeadline(time.Now().Add(o.SondeoReanudar))
					var sobra [1]byte
					n, _ := conn.Read(sobra[:])
					if d.ctx.Err() != nil {
						conn.Close()
						return recepcion{cancelada: true}
					}
					if n > 0 {
						conn.Close()
						borrarPart()
						return recepcion{causa: DesplazamientoIgnorado, mensaje: d.mensajeDesplazamiento()}
					}
				}
				break bucle
			}
			if r.err != nil {
				if esTimeout(r.err) {
					return recepcion{causa: Atasco, mensaje: fmt.Sprintf("Sin datos de %s durante %s", d.usuario, segundos(o.Atasco))}
				}
				if r.err == io.EOF && (total < 0 || escritos >= total) {
					break bucle
				}
				conn.Close()
				return recepcion{causa: Corto, mensaje: fmt.Sprintf("La conexión se cerró a los %d de %d bytes", escritos, total)}
			}
			go leer()
		}
	}

	if err := f.Sync(); err != nil {
		return recepcion{disco: true, mensaje: fmt.Sprintf("No se pudo escribir %s: %v", part, err)}
	}
	if err := f.Close(); err != nil {
		f = nil
		return recepcion{disco: true, mensaje: fmt.Sprintf("No se pudo escribir %s: %v", part, err)}
	}
	f = nil
	if err := os.Rename(part, d.rutaLocal); err != nil {
		return recepcion{disco: true, mensaje: fmt.Sprintf("No se pudo escribir %s: %v", d.rutaLocal, err)}
	}
	conn.Close()
	return recepcion{completa: true}
}

// mensajeDesplazamiento es el error del peer que ignora la reanudación.
func (d *Descarga) mensajeDesplazamiento() string {
	return fmt.Sprintf("%s ignoró la reanudación y mandó el fichero desde el principio: se empieza de cero", d.usuario)
}

// mensajeTope es el error del fichero que pasa de MaxTamanoFichero.
func (d *Descarga) mensajeTope() string {
	return fmt.Sprintf("%s ofrece un fichero que pasa del tope de %d bytes", d.usuario, d.g.o.MaxTamanoFichero)
}

// esTimeout dice si un error de lectura es el vencimiento del plazo.
func esTimeout(err error) bool {
	var ne net.Error
	if errors.As(err, &ne) {
		return ne.Timeout()
	}
	return false
}

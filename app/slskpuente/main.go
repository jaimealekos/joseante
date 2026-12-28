// Ejecutable auxiliar joseante-slsk: expone a joseante, por JSON línea a línea
// en stdin y stdout, el cliente Soulseek de los paquetes de soulseek/. No contiene
// protocolo: solo los pega. stdout lleva únicamente este protocolo; los registros
// del cliente van a stderr.
package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"io"
	"log"
	"os"
	"sync"
)

// escritor serializa las líneas de stdout: cada una sale entera, nunca mezclada.
type escritor struct {
	mu      sync.Mutex
	destino io.Writer
}

// escribir manda v como una línea JSON. Un fallo de escritura solo se registra:
// si joseante ha muerto, el fin de stdin es quien cierra el proceso.
func (e *escritor) escribir(v any) {
	linea, err := json.Marshal(v)
	if err != nil {
		log.Printf("[slskpuente] no se pudo convertir a JSON una línea de salida: %v", err)
		return
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	if _, err := e.destino.Write(append(linea, '\n')); err != nil {
		log.Printf("[slskpuente] no se pudo escribir en stdout: %v", err)
	}
}

// servir atiende órdenes de entrada hasta `quit` o su fin, y luego cierra todo.
func (p *puente) servir(entrada io.Reader) {
	lector := bufio.NewReader(entrada)
	for {
		linea, err := lector.ReadBytes('\n')
		if len(linea) > 0 && !p.atender(linea) {
			break
		}
		if err != nil {
			if !errors.Is(err, io.EOF) {
				log.Printf("[slskpuente] fallo al leer stdin, se cierra: %v", err)
			}
			break
		}
	}
	p.cerrar()
}

// motorConEventos crea el motor real, que publica sus estados en salida.
func motorConEventos(salida *escritor) *motorReal {
	return &motorReal{avisarEstado: func(estado, texto string) {
		salida.escribir(eventoEstado{Evento: "state", Estado: estado, Error: texto})
	}}
}

func main() {
	salida := &escritor{destino: os.Stdout}
	nuevoPuente(motorConEventos(salida), salida).servir(os.Stdin)
}

package red

import (
	"bytes"
	"log"
	"net"
	"os"
	"strings"
	"testing"
	"time"
)

// conexionDePrueba arma una conexión P sin arrancar nada, con el último uso
// dado, para probar las decisiones internas sin red.
func conexionDePrueba(t *testing.T, r *Red, usuario string, uso time.Time) *conexion {
	t.Helper()
	uno, otro := net.Pipe()
	t.Cleanup(func() { uno.Close(); otro.Close() })
	c := nuevaConexion(r, usuario, uno)
	c.ultimoUso.Store(uso.UnixNano())
	return c
}

func insertarConexion(r *Red, c *conexion) {
	r.conexiones[c] = struct{}{}
	r.pConns[c.usuario] = c
}

// TestHacerHuecoPExpulsaLaInactivaMasVieja cubre el arreglo 4: con el tope
// lleno y sin sustitución, se cierra la inactiva más vieja.
func TestHacerHuecoPExpulsaLaInactivaMasVieja(t *testing.T) {
	r := Nueva(Opciones{MaxConexionesP: 2, Inactividad: time.Minute})
	menosVieja := conexionDePrueba(t, r, "u1", time.Now().Add(-3*time.Second))
	masVieja := conexionDePrueba(t, r, "u2", time.Now().Add(-2*time.Minute))

	r.mu.Lock()
	insertarConexion(r, menosVieja)
	insertarConexion(r, masVieja)
	var muertas []*conexion
	ok := r.hacerHuecoP(nil, &muertas)
	vivas := len(r.conexiones)
	_, sigueU2 := r.pConns["u2"]
	r.mu.Unlock()

	if !ok {
		t.Fatal("hacerHuecoP no encontró hueco con una inactiva")
	}
	if len(muertas) != 1 || muertas[0] != masVieja {
		t.Fatalf("muertas = %#v, se esperaba la inactiva más vieja", muertas)
	}
	if vivas != 1 || sigueU2 {
		t.Fatalf("tras expulsar quedan %d conexiones (u2 presente=%v)", vivas, sigueU2)
	}
}

// TestHacerHuecoPDescuentaLaVieja cubre el arreglo 4: con el tope lleno, la P
// que sustituye a la del mismo usuario libera su sitio y no expulsa a nadie.
func TestHacerHuecoPDescuentaLaVieja(t *testing.T) {
	r := Nueva(Opciones{MaxConexionesP: 2, Inactividad: time.Hour})
	vieja := conexionDePrueba(t, r, "u1", time.Now())
	otra := conexionDePrueba(t, r, "u2", time.Now())

	r.mu.Lock()
	insertarConexion(r, vieja)
	insertarConexion(r, otra)
	var muertas []*conexion
	ok := r.hacerHuecoP(vieja, &muertas)
	r.mu.Unlock()

	if !ok {
		t.Fatal("con el tope lleno y sustitución, hacerHuecoP no dio hueco")
	}
	if len(muertas) != 0 {
		t.Fatalf("no debía expulsar a nadie, expulsó %d", len(muertas))
	}
}

// TestAvisarRechazoPAcumula cubre el arreglo 5: como mucho una línea por
// intervalo, con los rechazos acumulados desde el aviso anterior.
func TestAvisarRechazoPAcumula(t *testing.T) {
	r := Nueva(Opciones{})

	var buf bytes.Buffer
	log.SetOutput(&buf)
	defer log.SetOutput(os.Stderr)

	r.avisarRechazoP(errDemasiadasConexiones) // primera: avisa
	r.avisarRechazoP(errDemasiadasConexiones) // dentro del intervalo: calla
	r.avisarRechazoP(errDemasiadasConexiones) // dentro del intervalo: calla

	r.mu.Lock()
	r.ultimoAvisoP = time.Now().Add(-2 * intervaloAvisoRechazo)
	r.mu.Unlock()
	r.avisarRechazoP(errDemasiadasConexiones) // pasa el intervalo: avisa el acumulado

	salida := buf.String()
	if n := strings.Count(salida, "conexiones P rechazadas por el tope"); n != 2 {
		t.Fatalf("avisos = %d, se esperaban 2\n%s", n, salida)
	}
	if !strings.Contains(salida, "3 conexiones P rechazadas por el tope") {
		t.Fatalf("el segundo aviso no llevaba el acumulado\n%s", salida)
	}
}

// TestRegistrarDiagnostico cubre el arreglo 6: la línea de diagnóstico resume
// P, el máximo por IP, los saludos en curso y las esperas de F.
func TestRegistrarDiagnostico(t *testing.T) {
	r := Nueva(Opciones{})
	una := conexionDePrueba(t, r, "u1", time.Now())
	dos := conexionDePrueba(t, r, "u2", time.Now())

	r.mu.Lock()
	insertarConexion(r, una)
	insertarConexion(r, dos)
	r.saludosTotales = 3
	r.esperas[1] = &espera{}
	r.mu.Unlock()

	var buf bytes.Buffer
	log.SetOutput(&buf)
	defer log.SetOutput(os.Stderr)

	r.registrarDiagnostico()

	salida := buf.String()
	for _, trozo := range []string{"conexiones P=2", "por IP máx 2", "esperando saludo=3", "F=1"} {
		if !strings.Contains(salida, trozo) {
			t.Fatalf("la línea de diagnóstico no contiene %q\n%s", trozo, salida)
		}
	}
}

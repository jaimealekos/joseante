package sesion

import (
	"bytes"
	"os"
	"strings"
	"testing"
	"time"
)

func TestTextoLegibleCambiaControlesPorPuntos(t *testing.T) {
	carga := append([]byte{0x05, 0, 0, 0}, []byte("Hola, ñu")...)
	if got, want := textoLegible(carga), "....Hola, ñu"; got != want {
		t.Fatalf("textoLegible = %q, quería %q", got, want)
	}
}

func TestTextoLegibleAcotaElLargo(t *testing.T) {
	carga := []byte(strings.Repeat("a", maxTextoRastro+50))
	if got := len(textoLegible(carga)); got != maxTextoRastro {
		t.Fatalf("largo = %d, quería %d", got, maxTextoRastro)
	}
}

func TestRastroLoginCuentaSinAnotarCadaMensaje(t *testing.T) {
	inicio := time.Unix(1000, 0)
	r := nuevoRastroLogin(inicio)
	for i := 0; i < 3; i++ {
		r.anotar(inicio.Add(time.Second), 18, nil)
	}
	r.anotar(inicio.Add(time.Second), 102, nil)
	if got, want := r.resumen(), "18×3 102×1"; got != want {
		t.Fatalf("resumen = %q, quería %q", got, want)
	}
}

func TestRastroLoginSeCierraPasadoElMinuto(t *testing.T) {
	inicio := time.Unix(1000, 0)
	r := nuevoRastroLogin(inicio)
	r.anotar(inicio.Add(time.Second), 18, nil)
	r.anotar(inicio.Add(rastroTrasLogin), 18, nil)
	r.anotar(inicio.Add(rastroTrasLogin+time.Second), 18, nil)
	if !r.cerrado {
		t.Fatal("el rastro sigue abierto pasado el minuto")
	}
	if got, want := r.resumen(), "18×1"; got != want {
		t.Fatalf("resumen = %q, quería %q", got, want)
	}
}

func TestRastroLoginNoAnotaElTextoDeUnMensajePrivado(t *testing.T) {
	var salida bytes.Buffer
	registro.SetOutput(&salida)
	defer registro.SetOutput(os.Stderr)

	inicio := time.Unix(1000, 0)
	r := nuevoRastroLogin(inicio)
	r.anotar(inicio.Add(time.Second), codigoMensajePrivado, []byte("secreto"))
	if got := salida.String(); strings.Contains(got, "secreto") || !strings.Contains(got, "mensaje 22 del servidor: 7 bytes") {
		t.Fatalf("registro = %q", got)
	}

	salida.Reset()
	r.anotar(inicio.Add(time.Second), codigoAvisoAdmin, []byte("aviso"))
	if !strings.Contains(salida.String(), "aviso") {
		t.Fatalf("el aviso de administración debe seguir anotándose: %q", salida.String())
	}
}

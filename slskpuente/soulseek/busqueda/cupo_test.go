package busqueda

import (
	"testing"
	"time"
)

func TestCupoPorUsuario(t *testing.T) {
	agilizar(t)
	b, srv, prs := montar(t, Opciones{Duracion: time.Hour, MaxPorUsuario: 2})
	id, err := b.Lanzar("x y")
	if err != nil {
		t.Fatalf("Lanzar: %v", err)
	}
	esperarA(t, "el FileSearch llega", func() bool { return srv.total() == 1 })
	token := srv.lista()[0].Token

	prs.responder(t, respuesta("u1", token, `@@x\a.flac`, `@@x\b.flac`, `@@x\c.flac`))
	prs.responder(t, respuesta("u1", token, `@@x\d.flac`))
	prs.responder(t, respuesta("u2", token, `@@y\a.flac`, `@@y\b.flac`))
	esperarA(t, "entra el segundo usuario", func() bool {
		inst, err := b.Ver(id)
		return err == nil && totalFicheros(inst) == 4
	})
	if inst, _ := b.Ver(id); inst.Descartados != 2 {
		t.Errorf("Descartados = %d, se esperaban 2", inst.Descartados)
	}
}

package busqueda

import (
	"reflect"
	"testing"
)

func TestPlegar(t *testing.T) {
	casos := []struct {
		entrada string
		quiero  string
	}{
		{"Björk – Homogénic (1997)", "bjork homogenic 1997"},
		{"$uicideboy$", "$uicideboy$"},
		{"AC/DC", "ac dc"},
		{"Ærøskøbing Straße", "aeroskobing strasse"},
		{"  ...  ", ""},
		{"", ""},
		{"The Beatles", "the beatles"},
		{"  Radiohead   OK   Computer  ", "radiohead ok computer"},
	}
	for _, caso := range casos {
		if obtenido := Plegar(caso.entrada); obtenido != caso.quiero {
			t.Errorf("Plegar(%q) = %q, se esperaba %q", caso.entrada, obtenido, caso.quiero)
		}
	}
}

func TestVariantes(t *testing.T) {
	casos := []struct {
		nombre   string
		consulta string
		quiero   []string
	}{
		{
			nombre:   "remaster con año",
			consulta: "Björk - Homogenic (1997 Remaster)",
			quiero: []string{
				"bjork homogenic 1997 remaster",
				"bjork homogenic",
				"Björk - Homogenic (1997 Remaster)",
				"bjork homogenic 1997",
			},
		},
		{
			nombre:   "ampersand",
			consulta: "Simon & Garfunkel Bookends",
			quiero: []string{
				"simon & garfunkel bookends",
				"simon and garfunkel bookends",
				"simon & garfunkel",
			},
		},
		{
			nombre:   "artículo",
			consulta: "The Beatles Abbey Road",
			quiero:   []string{"the beatles abbey road", "beatles abbey road"},
		},
		{
			nombre:   "volumen y diacrítico",
			consulta: "Café Tacvba Vol. 3",
			quiero: []string{
				"cafe tacvba vol 3",
				"cafe tacvba volume 3",
				"Café Tacvba Vol. 3",
				"cafe tacvba vol",
			},
		},
		{
			nombre:   "feat",
			consulta: "Daft Punk Get Lucky feat Pharrell",
			quiero: []string{
				"daft punk get lucky feat pharrell",
				"daft punk get lucky",
				"daft punk get lucky feat",
			},
		},
	}
	for _, caso := range casos {
		t.Run(caso.nombre, func(t *testing.T) {
			if obtenido := Variantes(caso.consulta); !reflect.DeepEqual(obtenido, caso.quiero) {
				t.Errorf("Variantes(%q) = %q, se esperaba %q", caso.consulta, obtenido, caso.quiero)
			}
		})
	}
}

func TestVariantesPartContiene(t *testing.T) {
	obtenido := Variantes("Pink Floyd Part 2")
	for _, esperado := range []string{"pink floyd pt 2", "pink floyd pt ii", "pink floyd part ii"} {
		if !contiene(obtenido, esperado) {
			t.Errorf("Variantes(\"Pink Floyd Part 2\") = %q, no contiene %q", obtenido, esperado)
		}
	}
	// La grafía original no se repite.
	veces := 0
	for _, v := range obtenido {
		if v == "pink floyd part 2" {
			veces++
		}
	}
	if veces != 1 {
		t.Errorf("la grafía original aparece %d veces, se esperaba 1", veces)
	}
	if len(obtenido) > 8 {
		t.Errorf("Variantes devolvió %d variantes, el tope es 8", len(obtenido))
	}
}

func TestVariantesVacia(t *testing.T) {
	if obtenido := Variantes("  ...  "); len(obtenido) != 0 {
		t.Errorf("Variantes(\"  ...  \") = %q, se esperaba vacío", obtenido)
	}
}

func TestEsEco(t *testing.T) {
	q := "radiohead ok computer"
	casos := []struct {
		nombre string
		ruta   string
		q      string
		quiero bool
	}{
		{"raíz exacta", `@@x\Radiohead - OK Computer.mp3`, q, true},
		{"reclamo", `@@x\radiohead ok computer flac.flac`, q, true},
		{"otro disco", `@@x\Radiohead\01 Airbag.flac`, q, false},
		{"consulta vacía", `@@x\Radiohead - OK Computer.mp3`, "", false},
		{"un token de más que no es reclamo", `@@x\radiohead ok computer bonus.flac`, q, false},
	}
	for _, caso := range casos {
		t.Run(caso.nombre, func(t *testing.T) {
			if obtenido := EsEco(caso.ruta, caso.q); obtenido != caso.quiero {
				t.Errorf("EsEco(%q, %q) = %v, se esperaba %v", caso.ruta, caso.q, obtenido, caso.quiero)
			}
		})
	}
}

func TestVariantesRomanos(t *testing.T) {
	obtenido := Variantes("Pink Floyd Part II")
	for _, esperado := range []string{"pink floyd part 2", "pink floyd pt 2", "pink floyd pt ii"} {
		if !contiene(obtenido, esperado) {
			t.Errorf("Variantes(\"Pink Floyd Part II\") = %q, no contiene %q", obtenido, esperado)
		}
	}
}

func TestVariantesTope(t *testing.T) {
	obtenido := Variantes("a b part 1 part 2 vol 3 vol 4")
	if len(obtenido) != 8 {
		t.Fatalf("Variantes = %q, se esperaban 8", obtenido)
	}
	v7 := "b part 1 part 2 vol 3 vol 4" // quita el artículo «a»
	if obtenido[len(obtenido)-1] != v7 {
		t.Errorf("la última variante = %q, se esperaba V7 %q", obtenido[len(obtenido)-1], v7)
	}
}

// contiene dice si la lista incluye el valor.
func contiene(lista []string, valor string) bool {
	for _, v := range lista {
		if v == valor {
			return true
		}
	}
	return false
}

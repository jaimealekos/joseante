package puntuacion

import (
	"reflect"
	"testing"

	"joseante/slskpuente/soulseek/protocolo"
)

func ficheroPista(ruta string) Fichero {
	return Fichero{Nombre: protocolo.NombreDe(ruta), Ruta: ruta, Tamano: -1}
}

func TestCasarTracklist(t *testing.T) {
	esps := []PistaEsperada{
		{Disco: 1, Numero: 1, Titulo: "Speak to Me"},
		{Disco: 1, Numero: 2, Titulo: "Breathe"},
		{Disco: 1, Numero: 3, Titulo: "On the Run"},
	}
	fs := []Fichero{
		ficheroPista("@@a\\M\\D\\01 - Speak to Me.flac"),
		ficheroPista("@@a\\M\\D\\02 Breathe (In the Air).flac"),
		ficheroPista("@@a\\M\\D\\07 - On The Run.flac"),
	}
	faltan, sobran := casarTracklist(fs, "@@a\\M\\D", esps)
	if len(faltan) != 0 || sobran != 0 {
		t.Errorf("criterio 10: faltan=%v sobran=%d, se esperaba [] y 0", faltan, sobran)
	}
}

func TestCasarTracklistConHueco(t *testing.T) {
	esps := []PistaEsperada{
		{Disco: 1, Numero: 1, Titulo: "Speak to Me"},
		{Disco: 1, Numero: 2, Titulo: "Breathe"},
		{Disco: 1, Numero: 3, Titulo: "On the Run"},
		{Disco: 1, Numero: 4, Titulo: "Time"},
	}
	conBonus := []Fichero{
		ficheroPista("@@a\\M\\D\\01 Speak to Me.flac"),
		ficheroPista("@@a\\M\\D\\02 Breathe.flac"),
		ficheroPista("@@a\\M\\D\\04 Time.flac"),
		ficheroPista("@@a\\M\\D\\05 Bonus.flac"),
	}
	faltan, sobran := casarTracklist(conBonus, "@@a\\M\\D", esps)
	if !reflect.DeepEqual(faltan, []string{"On the Run"}) || sobran != 1 {
		t.Errorf("con bonus: faltan=%v sobran=%d", faltan, sobran)
	}

	conNumero := []Fichero{
		ficheroPista("@@a\\M\\D\\01 Speak to Me.flac"),
		ficheroPista("@@a\\M\\D\\02 Breathe.flac"),
		ficheroPista("@@a\\M\\D\\04 Time.flac"),
		ficheroPista("@@a\\M\\D\\03.flac"),
	}
	faltan, sobran = casarTracklist(conNumero, "@@a\\M\\D", esps)
	if len(faltan) != 0 || sobran != 0 {
		t.Errorf("con 03.flac: faltan=%v sobran=%d", faltan, sobran)
	}
}

func TestCasarTracklistMultidisco(t *testing.T) {
	esps := []PistaEsperada{
		{Disco: 1, Numero: 1, Titulo: "A"},
		{Disco: 2, Numero: 1, Titulo: "B"},
	}
	conCarpetas := []Fichero{
		ficheroPista("@@a\\M\\Wall\\CD1\\01 A.flac"),
		ficheroPista("@@a\\M\\Wall\\CD2\\01 B.flac"),
	}
	if faltan, _ := casarTracklist(conCarpetas, "@@a\\M\\Wall", esps); len(faltan) != 0 {
		t.Errorf("multidisco con carpetas: faltan=%v", faltan)
	}
	sueltos := []Fichero{
		ficheroPista("@@a\\M\\Wall\\101 A.flac"),
		ficheroPista("@@a\\M\\Wall\\201 B.flac"),
	}
	if faltan, _ := casarTracklist(sueltos, "@@a\\M\\Wall", esps); len(faltan) != 0 {
		t.Errorf("multidisco suelto: faltan=%v", faltan)
	}
}

func TestIncompletoSinTracklist(t *testing.T) {
	conHueco := []Fichero{
		ficheroPista("@@a\\M\\D\\01.flac"),
		ficheroPista("@@a\\M\\D\\02.flac"),
		ficheroPista("@@a\\M\\D\\04.flac"),
	}
	if !incompletoSinTracklist(conHueco) {
		t.Error("01,02,04 debería ser incompleto")
	}
	completos := []Fichero{
		ficheroPista("@@a\\M\\D\\01.flac"),
		ficheroPista("@@a\\M\\D\\02.flac"),
	}
	if incompletoSinTracklist(completos) {
		t.Error("con menos de 3 números no se sabe")
	}
}

package puntuacion

import "testing"

const mb = 1_000_000

func TestFormatoDe(t *testing.T) {
	casos := []struct {
		nombre   string
		ficheros []Fichero
		quiero   string
	}{
		{"solo flac", []Fichero{{Nombre: "a.flac"}, {Nombre: "b.FLAC"}}, "flac"},
		{"solo mp3", []Fichero{{Nombre: "a.mp3"}, {Nombre: "b.mp3"}}, "mp3"},
		{"flac y mp3", []Fichero{{Nombre: "a.flac"}, {Nombre: "b.mp3"}}, "mixto"},
		{"otro", []Fichero{{Nombre: "a.m4a"}, {Nombre: "cover.jpg"}}, "otro"},
	}
	for _, caso := range casos {
		if got := formatoDe(caso.ficheros); got != caso.quiero {
			t.Errorf("%s: formatoDe = %q, se esperaba %q", caso.nombre, got, caso.quiero)
		}
	}
}

func TestCalidadDe(t *testing.T) {
	flac := func(bits, muestreo int) Fichero {
		return Fichero{Nombre: "x.flac", Bits: bits, Muestreo: muestreo}
	}
	mp3 := func(bitrate int, vbr bool) Fichero {
		return Fichero{Nombre: "x.mp3", Bitrate: bitrate, VBR: vbr}
	}
	diez := func(bits, muestreo int) []Fichero {
		ficheros := make([]Fichero, 10)
		for i := range ficheros {
			ficheros[i] = flac(bits, muestreo)
		}
		return ficheros
	}
	casos := []struct {
		nombre   string
		formato  string
		ficheros []Fichero
		quiero   string
	}{
		{"flac 24/96", "flac", diez(24, 96000), "FLAC 24/96"},
		{"flac 16/44", "flac", diez(16, 44100), "FLAC 16/44"},
		{"flac sin atributos", "flac", []Fichero{{Nombre: "x.flac"}}, "FLAC"},
		{"mp3 cbr 320", "mp3", []Fichero{mp3(320, false)}, "MP3 320"},
		{"mp3 vbr v0", "mp3", []Fichero{mp3(245, true), mp3(260, true)}, "MP3 V0"},
		{"mp3 vbr bajo", "mp3", []Fichero{mp3(190, true)}, "MP3 VBR"},
		{"mp3 cbr minimo", "mp3", []Fichero{mp3(192, false), mp3(320, false)}, "MP3 192"},
		{"mixto", "mixto", []Fichero{{Nombre: "a.flac"}, {Nombre: "b.mp3"}}, "Mixto"},
		{"otro m4a", "otro", []Fichero{{Nombre: "a.m4a"}}, "M4A"},
		{"otro ape", "otro", []Fichero{{Nombre: "a.ape"}}, "APE"},
	}
	for _, caso := range casos {
		if got := calidadDe(caso.formato, caso.ficheros); got != caso.quiero {
			t.Errorf("%s: calidadDe = %q, se esperaba %q", caso.nombre, got, caso.quiero)
		}
	}
}

func TestTieneSospecha(t *testing.T) {
	casos := []struct {
		nombre  string
		fichero Fichero
		quiero  bool
	}{
		{"16 bits corto", Fichero{Nombre: "x.flac", Tamano: 10 * mb, Duracion: 300, Bits: 16}, true},
		{"16 bits sano", Fichero{Nombre: "x.flac", Tamano: 30 * mb, Duracion: 300, Bits: 16}, false},
		{"24 bits corto", Fichero{Nombre: "x.flac", Tamano: 30 * mb, Duracion: 300, Bits: 24, Muestreo: 96000}, true},
		{"24 bits sano", Fichero{Nombre: "x.flac", Tamano: 40 * mb, Duracion: 300, Bits: 24}, false},
		{"16 bits 96k", Fichero{Nombre: "x.flac", Tamano: 20 * mb, Duracion: 300, Bits: 16, Muestreo: 96000}, true},
		{"mp3 no se aplica", Fichero{Nombre: "x.mp3", Tamano: 1 * mb, Duracion: 300}, false},
	}
	for _, caso := range casos {
		if got := tieneSospecha(caso.fichero); got != caso.quiero {
			t.Errorf("%s: tieneSospecha = %v, se esperaba %v", caso.nombre, got, caso.quiero)
		}
	}
}

func TestRangoDe(t *testing.T) {
	casos := []struct {
		nombre  string
		fichero Fichero
		quiero  int
	}{
		{"flac sano", Fichero{Nombre: "x.flac", Tamano: 30 * mb, Duracion: 300, Bits: 16}, 3},
		{"flac sospechoso", Fichero{Nombre: "x.flac", Tamano: 10 * mb, Duracion: 300, Bits: 16}, 0},
		{"mp3 320", Fichero{Nombre: "x.mp3", Bitrate: 320}, 2},
		{"mp3 vbr 256", Fichero{Nombre: "x.mp3", Bitrate: 256, VBR: true}, 2},
		{"mp3 bajo", Fichero{Nombre: "x.mp3", Bitrate: 128}, 0},
		{"mp3 medio", Fichero{Nombre: "x.mp3", Bitrate: 192}, 1},
		{"mp3 desconocido", Fichero{Nombre: "x.mp3"}, 1},
	}
	for _, caso := range casos {
		if got := rangoDe(caso.fichero); got != caso.quiero {
			t.Errorf("%s: rangoDe = %d, se esperaba %d", caso.nombre, got, caso.quiero)
		}
	}
}

func TestTieneMuestra(t *testing.T) {
	preview := []Fichero{{Nombre: "01 Track (preview).mp3", Tamano: 5 * mb}}
	if !tieneMuestra(preview) {
		t.Error("un nombre con preview debería dar muestra?")
	}
	dosCortos := []Fichero{
		{Nombre: "01.flac", Tamano: 500_000},
		{Nombre: "02.flac", Tamano: 500_000},
		{Nombre: "03.flac", Tamano: 5 * mb},
		{Nombre: "04.flac", Tamano: 5 * mb},
	}
	if !tieneMuestra(dosCortos) {
		t.Error("2 de 4 cortos debería dar muestra?")
	}
	unCorto := []Fichero{
		{Nombre: "01.flac", Tamano: 500_000},
		{Nombre: "02.flac", Tamano: 5 * mb},
		{Nombre: "03.flac", Tamano: 5 * mb},
		{Nombre: "04.flac", Tamano: 5 * mb},
	}
	if tieneMuestra(unCorto) {
		t.Error("1 de 4 cortos no debería dar muestra?")
	}
}

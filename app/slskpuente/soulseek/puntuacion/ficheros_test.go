package puntuacion

import "testing"

func TestExtension(t *testing.T) {
	casos := []struct {
		nombre string
		quiero string
	}{
		{"a.FLAC", "flac"},
		{"sinext", ""},
		{"a.extensionlarga", ""},
		{"a.", ""},
		{"", ""},
		{"a.tar.gz", "gz"},
	}
	for _, caso := range casos {
		if got := Extension(caso.nombre); got != caso.quiero {
			t.Errorf("Extension(%q) = %q, se esperaba %q", caso.nombre, got, caso.quiero)
		}
	}
}

func TestEsCarpetaDeDisco(t *testing.T) {
	si := []string{"CD1", "cd 2", "Disc 10", "disco 3", "d1"}
	for _, nombre := range si {
		if !EsCarpetaDeDisco(nombre) {
			t.Errorf("EsCarpetaDeDisco(%q) = false, se esperaba true", nombre)
		}
	}
	no := []string{"cd0", "cd100", "CD1 bonus", "Disco"}
	for _, nombre := range no {
		if EsCarpetaDeDisco(nombre) {
			t.Errorf("EsCarpetaDeDisco(%q) = true, se esperaba false", nombre)
		}
	}
}

func TestNumeroDePista(t *testing.T) {
	casos := []struct {
		nombre string
		quiero int
	}{
		{"01 - x.flac", 1},
		{"1.flac", 1},
		{"105 x.mp3", 105},
		{"2001 A Space.flac", 0},
		{"Track 05.flac", 0},
		{"", 0},
	}
	for _, caso := range casos {
		if got := NumeroDePista(caso.nombre); got != caso.quiero {
			t.Errorf("NumeroDePista(%q) = %d, se esperaba %d", caso.nombre, got, caso.quiero)
		}
	}
}

func TestCarpetaDeDisco(t *testing.T) {
	casos := []struct {
		entrada string
		quiero  string
	}{
		{"@@a\\Musica\\Pink Floyd - The Wall\\CD1", "@@a\\Musica\\Pink Floyd - The Wall"},
		{"@@a\\CD1", "@@a\\CD1"},
	}
	for _, caso := range casos {
		if got := CarpetaDeDisco(caso.entrada); got != caso.quiero {
			t.Errorf("CarpetaDeDisco(%q) = %q, se esperaba %q", caso.entrada, got, caso.quiero)
		}
	}
}

func TestClasificacionExtensiones(t *testing.T) {
	if !EsAudio("flac") || EsAudio("txt") {
		t.Error("EsAudio no distingue flac de txt")
	}
	if !EsSinPerdida("flac") || EsSinPerdida("mp3") {
		t.Error("EsSinPerdida no distingue flac de mp3")
	}
	if !EsImagen("jpg") || EsImagen("nfo") {
		t.Error("EsImagen no distingue jpg de nfo")
	}
	if !EsAcompanante("cue") || EsAcompanante("exe") {
		t.Error("EsAcompanante no distingue cue de exe")
	}
	if !EsMalicioso("exe") || EsMalicioso("flac") {
		t.Error("EsMalicioso no distingue exe de flac")
	}
}

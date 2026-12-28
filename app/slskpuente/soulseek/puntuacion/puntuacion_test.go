package puntuacion

import (
	"encoding/json"
	"reflect"
	"sort"
	"strconv"
	"strings"
	"testing"

	"joseante/slskpuente/soulseek/protocolo"
)

func pf(ruta string, tamano int64, a protocolo.Atributos) protocolo.Fichero {
	return protocolo.Fichero{Ruta: ruta, Tamano: tamano, Atributos: a}
}

func resultado(usuario string, libre bool, velocidad, cola int, ficheros ...protocolo.Fichero) protocolo.Resultado {
	return protocolo.Resultado{
		Usuario:   usuario,
		Ficheros:  ficheros,
		SlotLibre: libre,
		Velocidad: velocidad,
		Cola:      cola,
	}
}

func fuenteDe(lista Lista, carpeta string) *Fuente {
	for i := range lista.Fuentes {
		if lista.Fuentes[i].Carpeta == carpeta {
			return &lista.Fuentes[i]
		}
	}
	return nil
}

func TestAgrupadoMultidisco(t *testing.T) {
	r := []protocolo.Resultado{resultado("u", true, 0, 0,
		pf("@@a\\M\\Wall\\CD1\\01 In the Flesh.flac", 30*mb, protocolo.Atributos{}),
		pf("@@a\\M\\Wall\\CD2\\01 Hey You.flac", 30*mb, protocolo.Atributos{}),
	)}
	lista := Puntuar(r, Opciones{})
	if len(lista.Fuentes) != 1 {
		t.Fatalf("fuentes = %d, se esperaba 1", len(lista.Fuentes))
	}
	f := lista.Fuentes[0]
	if f.Carpeta != "@@a\\M\\Wall" || f.Pistas != 2 || f.Tamano != 60*mb {
		t.Errorf("fuente = {carpeta:%q pistas:%d tamano:%d}", f.Carpeta, f.Pistas, f.Tamano)
	}
}

func TestIDsPorUsuarioYCarpeta(t *testing.T) {
	r := []protocolo.Resultado{
		resultado("u1", true, 0, 0, pf("@@a\\M\\D\\01.flac", -1, protocolo.Atributos{})),
		resultado("u2", true, 0, 0, pf("@@a\\M\\D\\01.flac", -1, protocolo.Atributos{})),
	}
	lista := Puntuar(r, Opciones{})
	if len(lista.Fuentes) != 2 || lista.Fuentes[0].ID == lista.Fuentes[1].ID {
		t.Fatalf("dos usuarios deben dar dos IDs distintos: %+v", lista.Fuentes)
	}
	for _, f := range lista.Fuentes {
		if len(f.ID) != 16 {
			t.Errorf("ID %q no tiene 16 hex", f.ID)
		}
	}
	otra := Puntuar(r, Opciones{})
	if otra.Fuentes[0].ID != lista.Fuentes[0].ID || otra.Fuentes[1].ID != lista.Fuentes[1].ID {
		t.Error("misma entrada debe dar los mismos ID")
	}
}

func TestDescartes(t *testing.T) {
	r := []protocolo.Resultado{resultado("u", true, 0, 0,
		pf("@@a\\M\\D\\x.exe", 1000, protocolo.Atributos{}),
		pf("@@a\\M\\D\\y.url", 1000, protocolo.Atributos{}),
		pf("@@a\\M\\D\\small.flac", 100000, protocolo.Atributos{}),
		pf("@@a\\M\\D\\big.flac", -1, protocolo.Atributos{}),
		pf("@@a\\M\\D\\info.nfo", 5, protocolo.Atributos{}),
	)}
	lista := Puntuar(r, Opciones{})
	if len(lista.Fuentes) != 1 || lista.Fuentes[0].Pistas != 1 {
		t.Fatalf("se esperaba una fuente con 1 pista: %+v", lista.Fuentes)
	}
	if len(lista.Fuentes[0].Ficheros) != 2 {
		t.Errorf("ficheros = %d, se esperaban 2 (big.flac e info.nfo)", len(lista.Fuentes[0].Ficheros))
	}
	if lista.Ocultas != 0 {
		t.Errorf("Ocultas = %d, se esperaba 0", lista.Ocultas)
	}

	soloExe := []protocolo.Resultado{resultado("u", true, 0, 0,
		pf("@@a\\M\\E\\setup.exe", 1000, protocolo.Atributos{}),
	)}
	if lista := Puntuar(soloExe, Opciones{}); len(lista.Fuentes) != 0 || lista.Ocultas != 0 {
		t.Errorf("solo setup.exe: fuentes=%d ocultas=%d", len(lista.Fuentes), lista.Ocultas)
	}
}

func TestPuntos(t *testing.T) {
	casos := []struct {
		nombre    string
		libre     bool
		velocidad int
		cola      int
		historial map[string]Historial
		quiero    int
	}{
		{"libre 2.5MB/s sin historial", true, 2_500_000, 0, nil, 90},
		{"parado con cola", false, 50_000, 25, map[string]Historial{"u": {Ok: 3, Fallos: 1}}, 8},
		{"libre 10MB/s", true, 10_000_000, 0, map[string]Historial{"u": {Ok: 1, Fallos: 0}}, 100},
	}
	for _, caso := range casos {
		r := []protocolo.Resultado{resultado("u", caso.libre, caso.velocidad, caso.cola,
			pf("@@a\\M\\D\\01.flac", 30*mb, protocolo.Atributos{Bits: 16, Muestreo: 44100, Duracion: 300}),
		)}
		lista := Puntuar(r, Opciones{Historial: caso.historial})
		if got := lista.Fuentes[0].Puntos; got != caso.quiero {
			t.Errorf("%s: puntos = %d, se esperaba %d", caso.nombre, got, caso.quiero)
		}
	}
}

func TestIncompletoSinTracklistFuente(t *testing.T) {
	conHueco := []protocolo.Resultado{resultado("u", true, 0, 0,
		pf("@@a\\M\\D\\01.flac", -1, protocolo.Atributos{}),
		pf("@@a\\M\\D\\02.flac", -1, protocolo.Atributos{}),
		pf("@@a\\M\\D\\04.flac", -1, protocolo.Atributos{}),
	)}
	lista := Puntuar(conHueco, Opciones{})
	if len(lista.Fuentes[0].Avisos) != 1 || lista.Fuentes[0].Avisos[0] != AvisoIncompleto {
		t.Errorf("avisos = %v, se esperaba [incompleto]", lista.Fuentes[0].Avisos)
	}
	if lista.Fuentes[0].Esperadas != 0 || len(lista.Fuentes[0].Faltan) != 0 {
		t.Errorf("sin tracklist: esperadas=%d faltan=%v", lista.Fuentes[0].Esperadas, lista.Fuentes[0].Faltan)
	}

	sinHueco := []protocolo.Resultado{resultado("u", true, 0, 0,
		pf("@@a\\M\\D\\01.flac", -1, protocolo.Atributos{}),
		pf("@@a\\M\\D\\02.flac", -1, protocolo.Atributos{}),
	)}
	if lista := Puntuar(sinHueco, Opciones{}); len(lista.Fuentes[0].Avisos) != 0 {
		t.Errorf("con menos de 3 números no debe haber aviso: %v", lista.Fuentes[0].Avisos)
	}
}

func TestFiltroCalidad(t *testing.T) {
	a := resultado("a", true, 0, 0, pf("@@a\\M\\A\\01.flac", -1, protocolo.Atributos{}))
	b := resultado("b", true, 0, 0, pf("@@a\\M\\B\\01.mp3", -1, protocolo.Atributos{Bitrate: 320}))

	lista := Puntuar([]protocolo.Resultado{a, b}, Opciones{Calidad: "flac"})
	if len(lista.Fuentes) != 1 || lista.Fuentes[0].Formato != "flac" || lista.Ocultas != 1 {
		t.Errorf("flac: fuentes=%+v ocultas=%d", lista.Fuentes, lista.Ocultas)
	}

	lista = Puntuar([]protocolo.Resultado{a, b}, Opciones{Calidad: "flacPreferido"})
	if len(lista.Fuentes) != 1 || lista.Fuentes[0].Formato != "flac" || lista.Ocultas != 1 {
		t.Errorf("flacPreferido: fuentes=%+v ocultas=%d", lista.Fuentes, lista.Ocultas)
	}

	lista = Puntuar([]protocolo.Resultado{a, b}, Opciones{Calidad: "cualquiera"})
	if len(lista.Fuentes) != 2 || lista.Ocultas != 0 {
		t.Errorf("cualquiera: fuentes=%d ocultas=%d", len(lista.Fuentes), lista.Ocultas)
	}

	lista = Puntuar([]protocolo.Resultado{b}, Opciones{Calidad: "flacPreferido"})
	if len(lista.Fuentes) != 1 || lista.Ocultas != 0 {
		t.Errorf("flacPreferido solo con MP3: fuentes=%d ocultas=%d", len(lista.Fuentes), lista.Ocultas)
	}

	lista = Puntuar([]protocolo.Resultado{a, b}, Opciones{Calidad: ""})
	if len(lista.Fuentes) != 1 || lista.Fuentes[0].Formato != "flac" {
		t.Errorf("vacío debe comportarse como flacPreferido: %+v", lista.Fuentes)
	}
}

func TestOrden(t *testing.T) {
	esps := []PistaEsperada{
		{Disco: 1, Numero: 1, Titulo: "A"},
		{Disco: 1, Numero: 2, Titulo: "B"},
		{Disco: 1, Numero: 3, Titulo: "C"},
	}
	mp3 := resultado("m", false, 0, 0,
		pf("@@m\\D\\01 A.mp3", -1, protocolo.Atributos{Bitrate: 320}),
		pf("@@m\\D\\02 B.mp3", -1, protocolo.Atributos{Bitrate: 320}),
		pf("@@m\\D\\03 C.mp3", -1, protocolo.Atributos{Bitrate: 320}),
	)
	flac := resultado("f", true, 0, 0,
		pf("@@f\\D\\01 A.flac", -1, protocolo.Atributos{Bits: 16}),
		pf("@@f\\D\\02 B.flac", -1, protocolo.Atributos{Bits: 16}),
	)
	lista := Puntuar([]protocolo.Resultado{flac, mp3}, Opciones{Esperadas: esps, Calidad: "cualquiera"})
	if lista.Fuentes[0].Usuario != "m" {
		t.Errorf("el MP3 completo debe ir antes que el FLAC incompleto: %+v", lista.Fuentes[0])
	}
	if lista.Fuentes[0].Puntos != 25 {
		t.Errorf("puntos del MP3 no libre = %d, se esperaba 25", lista.Fuentes[0].Puntos)
	}

	// Empate total: decide el ID.
	uno := resultado("a", true, 0, 0, pf("@@a\\M\\X\\01.flac", -1, protocolo.Atributos{Bits: 16}))
	dos := resultado("b", true, 0, 0, pf("@@b\\M\\X\\01.flac", -1, protocolo.Atributos{Bits: 16}))
	lista = Puntuar([]protocolo.Resultado{uno, dos}, Opciones{})
	ids := []string{lista.Fuentes[0].ID, lista.Fuentes[1].ID}
	sort.Strings(ids)
	if lista.Fuentes[0].ID != ids[0] {
		t.Errorf("empate total debe ordenar por ID asc: %q, %q", lista.Fuentes[0].ID, lista.Fuentes[1].ID)
	}
}

func TestTopeFuentes(t *testing.T) {
	var r []protocolo.Resultado
	for i := 0; i < 60; i++ {
		usuario := "u" + string(rune('A'+i/26)) + string(rune('a'+i%26))
		carpeta := "@@a\\M\\D" + string(rune('A'+i/26)) + string(rune('a'+i%26))
		r = append(r, resultado(usuario, true, 0, 0, pf(carpeta+"\\01.flac", -1, protocolo.Atributos{Bits: 16})))
	}
	lista := Puntuar(r, Opciones{Calidad: "cualquiera"})
	if len(lista.Fuentes) != TopeFuentes || lista.Ocultas != 0 {
		t.Errorf("fuentes=%d ocultas=%d, se esperaban %d y 0", len(lista.Fuentes), lista.Ocultas, TopeFuentes)
	}
}

func TestTopeConfigurable(t *testing.T) {
	var r []protocolo.Resultado
	for i := 0; i < 60; i++ {
		usuario := "u" + string(rune('A'+i/26)) + string(rune('a'+i%26))
		carpeta := "@@a\\M\\D" + string(rune('A'+i/26)) + string(rune('a'+i%26))
		r = append(r, resultado(usuario, true, 0, 0, pf(carpeta+"\\01.flac", -1, protocolo.Atributos{Bits: 16})))
	}
	lista := Puntuar(r, Opciones{Calidad: "cualquiera", Tope: 200})
	if len(lista.Fuentes) != 60 {
		t.Errorf("con Tope 200 salieron %d fuentes, se esperaban las 60", len(lista.Fuentes))
	}
	lista = Puntuar(r, Opciones{Calidad: "cualquiera", Tope: 10})
	if len(lista.Fuentes) != 10 {
		t.Errorf("con Tope 10 salieron %d fuentes, se esperaban 10", len(lista.Fuentes))
	}
}

func TestRecomendada(t *testing.T) {
	buena := resultado("a", true, 2_500_000, 0,
		pf("@@a\\M\\A\\01.flac", 30*mb, protocolo.Atributos{Bits: 16, Muestreo: 44100, Duracion: 300}),
	)
	mala := resultado("b", false, 0, 0,
		pf("@@b\\M\\B\\01.mp3", -1, protocolo.Atributos{Bitrate: 128}),
	)
	lista := Puntuar([]protocolo.Resultado{buena, mala}, Opciones{Calidad: "cualquiera"})
	if !lista.Fuentes[0].Recomendada || lista.Fuentes[1].Recomendada {
		t.Errorf("se esperaba la primera recomendada y la segunda no: %+v", lista.Fuentes)
	}

	parada := resultado("c", false, 0, 20,
		pf("@@c\\M\\C\\01.flac", 30*mb, protocolo.Atributos{Bits: 16, Muestreo: 44100, Duracion: 300}),
	)
	if lista := Puntuar([]protocolo.Resultado{parada}, Opciones{}); lista.Fuentes[0].Recomendada {
		t.Error("una fuente con puntos 5 no debe ser recomendada")
	}

	muestra := resultado("d", true, 2_500_000, 0,
		pf("@@d\\M\\D\\01 Track (preview).flac", 30*mb, protocolo.Atributos{Bits: 16, Muestreo: 44100, Duracion: 300}),
	)
	if lista := Puntuar([]protocolo.Resultado{muestra}, Opciones{}); lista.Fuentes[0].Recomendada {
		t.Error("una fuente con muestra? no debe ser recomendada")
	}
}

func TestAlternativas(t *testing.T) {
	actual := Fuente{ID: "actual", Esperadas: 12, Faltan: make([]string, 2)}
	x := Fuente{ID: "X", Esperadas: 12, Faltan: []string{}}
	y := Fuente{ID: "Y", Esperadas: 12, Faltan: make([]string, 3)}
	z := Fuente{ID: "Z", Esperadas: 12, Faltan: make([]string, 2)}
	got := Alternativas([]Fuente{x, y, actual, z}, actual, []string{"Z"})
	if len(got) != 1 || got[0].ID != "X" {
		t.Errorf("alternativas = %+v, se esperaba [X]", got)
	}

	actualCorto := Fuente{ID: "actual2", Pistas: 8}
	p := Fuente{ID: "P", Pistas: 8}
	q := Fuente{ID: "Q", Pistas: 7}
	got = Alternativas([]Fuente{p, q}, actualCorto, nil)
	if len(got) != 1 || got[0].ID != "P" {
		t.Errorf("sin tracklist: %+v, se esperaba [P]", got)
	}

	if got := Alternativas(nil, actualCorto, nil); got == nil || len(got) != 0 {
		t.Errorf("sin candidatas debe devolver lista vacía no nil: %#v", got)
	}
}

func TestJSON(t *testing.T) {
	r := []protocolo.Resultado{resultado("u", true, 0, 0,
		pf("@@a\\M\\D\\01.flac", -1, protocolo.Atributos{}),
		pf("@@a\\M\\D\\02.flac", -1, protocolo.Atributos{}),
		pf("@@a\\M\\D\\03.flac", -1, protocolo.Atributos{}),
	)}
	lista := Puntuar(r, Opciones{})
	datos, err := json.Marshal(lista.Fuentes[0])
	if err != nil {
		t.Fatalf("json.Marshal: %v", err)
	}
	s := string(datos)
	if !strings.Contains(s, `"faltan":[]`) || !strings.Contains(s, `"avisos":[]`) {
		t.Errorf("faltan/avisos deben ser [] : %s", s)
	}
	for _, clave := range []string{`"rango"`, `"vbr"`, `"bitrate"`, `"duracion"`, `"bits"`, `"muestreo"`} {
		if strings.Contains(s, clave) {
			t.Errorf("el JSON no debería llevar %s: %s", clave, s)
		}
	}
}

func TestRobustez(t *testing.T) {
	lista := Puntuar(nil, Opciones{})
	if lista.Fuentes == nil || len(lista.Fuentes) != 0 || lista.Ocultas != 0 {
		t.Errorf("Puntuar(nil) = %#v", lista)
	}
	r := []protocolo.Resultado{
		resultado("u", true, 0, 0,
			pf("@@a\\M\\D\\sinpunto", -1, protocolo.Atributos{}),
			pf("@@a\\M\\D\\01.flac", -1, protocolo.Atributos{Duracion: 0}),
			pf("@@a\\M\\D\\02.flac", 0, protocolo.Atributos{}),
		),
	}
	if lista := Puntuar(r, Opciones{}); len(lista.Fuentes) != 1 {
		t.Errorf("entradas raras no deben dar pánico: %+v", lista)
	}
}

// comprobarGanadora verifica que gana va antes que pierde con cualquier orden
// de entrada y con varios usuarios (para que el desempate por ID no acierte
// por casualidad).
func comprobarGanadora(t *testing.T, nombre string, o Opciones, gana, pierde func(usuario string) protocolo.Resultado) {
	t.Helper()
	for i := 0; i < 8; i++ {
		sufijo := strconv.Itoa(i)
		g, p := gana("g"+sufijo), pierde("p"+sufijo)
		for _, entrada := range [][]protocolo.Resultado{{g, p}, {p, g}} {
			lista := Puntuar(entrada, o)
			if len(lista.Fuentes) != 2 || lista.Fuentes[0].Usuario != g.Usuario {
				t.Fatalf("%s: debía ir primero %s: %+v", nombre, g.Usuario, lista.Fuentes)
			}
		}
	}
}

func TestOrdenClaves(t *testing.T) {
	limpio := func(usuario string, libre bool, carpeta string, ficheros ...string) protocolo.Resultado {
		var pfs []protocolo.Fichero
		for _, nombre := range ficheros {
			pfs = append(pfs, pf("@@"+usuario+"\\"+carpeta+"\\"+nombre, -1, protocolo.Atributos{Bits: 16}))
		}
		return resultado(usuario, libre, 0, 0, pfs...)
	}
	cualquiera := Opciones{Calidad: "cualquiera"}
	esp := Opciones{Calidad: "cualquiera", Esperadas: []PistaEsperada{{Disco: 1, Numero: 1, Titulo: "A"}}}

	comprobarGanadora(t, "dos FLAC completos: más puntos primero", cualquiera,
		func(u string) protocolo.Resultado { return limpio(u, true, "D", "01 A.flac") },
		func(u string) protocolo.Resultado { return limpio(u, false, "D", "01 A.flac") })
	comprobarGanadora(t, "menos avisos antes que más puntos", cualquiera,
		func(u string) protocolo.Resultado { return limpio(u, false, "D", "01 A.flac") },
		func(u string) protocolo.Resultado { return limpio(u, true, "D", "01 A (preview).flac") })
	comprobarGanadora(t, "menos sobran antes que carpeta corta", esp,
		func(u string) protocolo.Resultado { return limpio(u, true, "Disco largo", "01 A.flac") },
		func(u string) protocolo.Resultado { return limpio(u, true, "D", "01 A.flac", "02 Z.flac") })
	comprobarGanadora(t, "carpeta más corta primero", cualquiera,
		func(u string) protocolo.Resultado { return limpio(u, true, "D", "01 A.flac") },
		func(u string) protocolo.Resultado { return limpio(u, true, "Disco largo", "01 A.flac") })
}

func TestAvisosIncompletoConTracklist(t *testing.T) {
	esps := []PistaEsperada{
		{Disco: 1, Numero: 1, Titulo: "Speak to Me"},
		{Disco: 1, Numero: 2, Titulo: "Breathe"},
		{Disco: 1, Numero: 3, Titulo: "On the Run"},
		{Disco: 1, Numero: 4, Titulo: "Time"},
	}
	r := []protocolo.Resultado{resultado("u", true, 0, 0,
		pf("@@a\\M\\D\\01 Speak to Me.flac", -1, protocolo.Atributos{}),
		pf("@@a\\M\\D\\02 Breathe.flac", -1, protocolo.Atributos{}),
		pf("@@a\\M\\D\\04 Time.flac", -1, protocolo.Atributos{}),
		pf("@@a\\M\\D\\05 Bonus.flac", -1, protocolo.Atributos{}),
	)}
	f := Puntuar(r, Opciones{Esperadas: esps}).Fuentes[0]
	if !reflect.DeepEqual(f.Avisos, []string{AvisoIncompleto}) {
		t.Errorf("avisos = %v, se esperaba [incompleto]", f.Avisos)
	}
	if !reflect.DeepEqual(f.Faltan, []string{"On the Run"}) || f.Sobran != 1 {
		t.Errorf("faltan=%v sobran=%d", f.Faltan, f.Sobran)
	}
}

func TestAvisosLosTresEnOrden(t *testing.T) {
	esps := []PistaEsperada{
		{Disco: 1, Numero: 1, Titulo: "A"},
		{Disco: 1, Numero: 2, Titulo: "B"},
	}
	r := []protocolo.Resultado{resultado("u", true, 0, 0,
		pf("@@a\\M\\D\\01 A (preview).flac", 10*mb, protocolo.Atributos{Bits: 16, Duracion: 300}),
	)}
	f := Puntuar(r, Opciones{Esperadas: esps}).Fuentes[0]
	quiero := []string{AvisoTranscodificado, AvisoMuestra, AvisoIncompleto}
	if !reflect.DeepEqual(f.Avisos, quiero) {
		t.Errorf("avisos = %v, se esperaba %v", f.Avisos, quiero)
	}
}

func TestRepetidosCuentaElPrimero(t *testing.T) {
	r := []protocolo.Resultado{
		resultado("u", true, 0, 0, pf("@@a\\M\\D\\01.flac", 5*mb, protocolo.Atributos{})),
		resultado("u", true, 0, 0, pf("@@a\\M\\D\\01.flac", 9*mb, protocolo.Atributos{})),
	}
	f := Puntuar(r, Opciones{}).Fuentes[0]
	if len(f.Ficheros) != 1 || f.Tamano != 5*mb {
		t.Errorf("ficheros=%d tamano=%d, se esperaba 1 y %d", len(f.Ficheros), f.Tamano, 5*mb)
	}

	otroUsuario := []protocolo.Resultado{
		resultado("u1", true, 0, 0, pf("@@a\\M\\D\\01.flac", 5*mb, protocolo.Atributos{})),
		resultado("u2", true, 0, 0, pf("@@a\\M\\D\\01.flac", 5*mb, protocolo.Atributos{})),
	}
	if lista := Puntuar(otroUsuario, Opciones{}); len(lista.Fuentes) != 2 {
		t.Errorf("la misma ruta de dos usuarios son dos fuentes: %d", len(lista.Fuentes))
	}
}

func TestUltimoResultadoFijaLibreVelocidadCola(t *testing.T) {
	r := []protocolo.Resultado{
		resultado("u", true, 100, 1, pf("@@a\\M\\D\\01.flac", -1, protocolo.Atributos{})),
		resultado("u", false, 200, 3, pf("@@a\\M\\D\\02.flac", -1, protocolo.Atributos{})),
		resultado("u", true, 999, 9, pf("@@a\\M\\Otro\\01.flac", -1, protocolo.Atributos{})),
	}
	f := fuenteDe(Puntuar(r, Opciones{Calidad: "cualquiera"}), "@@a\\M\\D")
	if f == nil {
		t.Fatal("falta la fuente de @@a\\M\\D")
	}
	if f.Libre || f.Velocidad != 200 || f.Cola != 3 {
		t.Errorf("libre=%v velocidad=%d cola=%d, se esperaba false 200 3", f.Libre, f.Velocidad, f.Cola)
	}
}

func TestFicherosOrdenadosPorRuta(t *testing.T) {
	r := []protocolo.Resultado{resultado("u", true, 0, 0,
		pf("@@a\\M\\D\\03.flac", -1, protocolo.Atributos{}),
		pf("@@a\\M\\D\\01.flac", -1, protocolo.Atributos{}),
		pf("@@a\\M\\D\\02.flac", -1, protocolo.Atributos{}),
	)}
	var rutas []string
	for _, f := range Puntuar(r, Opciones{}).Fuentes[0].Ficheros {
		rutas = append(rutas, f.Ruta)
	}
	if !sort.StringsAreSorted(rutas) || len(rutas) != 3 {
		t.Errorf("ficheros sin ordenar por Ruta: %v", rutas)
	}
}

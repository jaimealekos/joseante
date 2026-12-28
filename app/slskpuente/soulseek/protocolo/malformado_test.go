package protocolo_test

import (
	"bytes"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"io"
	"runtime"
	"strings"
	"testing"

	proto "joseante/slskpuente/soulseek/protocolo"
)

// TestListaFicherosGrande (criterio 8): un contador de ficheros 0xFFFFFFFF con
// diez bytes detrás se rechaza sin reservar de más.
func TestListaFicherosGrande(t *testing.T) {
	carga := concatenar(campoCadena([]byte("u")), u32Prueba(1), u32Prueba(0xFFFFFFFF), make([]byte, 10))
	_, err := proto.DecodificarPeer(proto.PeerFileSearchResponse, comprimirPrueba(t, carga))
	if !errors.Is(err, proto.ErrListaLarga) && !errors.Is(err, proto.ErrTruncado) {
		t.Fatalf("error = %v, se esperaba ErrListaLarga o ErrTruncado", err)
	}
}

// TestPresupuestoElementos (criterio 9): un contador de carpetas que supera el
// presupuesto MaxElementos da ErrListaLarga; mil carpetas declaradas de mil
// ficheros cada una, recortadas, dan un error controlado sin pánico.
func TestPresupuestoElementos(t *testing.T) {
	exceso := concatenar(u32Prueba(9), campoCadena([]byte("c")), u32Prueba(proto.MaxElementos+1))
	if _, err := proto.DecodificarPeer(proto.PeerFolderContentsResponse, comprimirPrueba(t, exceso)); !errors.Is(err, proto.ErrListaLarga) {
		t.Fatalf("exceso: error = %v, se esperaba ErrListaLarga", err)
	}

	carga := concatenar(u32Prueba(9), campoCadena([]byte("c")), u32Prueba(1000), campoCadena(nil), u32Prueba(1000))
	if _, err := proto.DecodificarPeer(proto.PeerFolderContentsResponse, comprimirPrueba(t, carga)); !errors.Is(err, proto.ErrListaLarga) && !errors.Is(err, proto.ErrTruncado) {
		t.Fatalf("1000x1000: error = %v, se esperaba ErrListaLarga o ErrTruncado", err)
	}
}

// TestZlib (criterio 10): una bomba que infla a 9 MiB y un zlib corrupto dan
// ErrZlib.
func TestZlib(t *testing.T) {
	bomba := comprimirPrueba(t, make([]byte, 9<<20))
	if _, err := proto.DecodificarPeer(proto.PeerFileSearchResponse, bomba); !errors.Is(err, proto.ErrZlib) {
		t.Fatalf("bomba: error = %v, se esperaba ErrZlib", err)
	}
	if _, err := proto.DecodificarPeer(proto.PeerFileSearchResponse, []byte("no es zlib")); !errors.Is(err, proto.ErrZlib) {
		t.Fatalf("corrupto: error = %v, se esperaba ErrZlib", err)
	}
}

// TestCadenaLarga (criterio 11): una cadena de 65 537 bytes se rechaza antes
// de consumirla.
func TestCadenaLarga(t *testing.T) {
	carga := concatenar([]byte{0}, u32Prueba(65537))
	datos := cargaTrama(t, proto.SrvLogin, carga)
	codigo, cargaLeida, err := proto.LeerTrama(bytes.NewReader(datos), proto.DialectoServidor)
	if err != nil {
		t.Fatalf("LeerTrama: %v", err)
	}
	if _, err := proto.DecodificarServidor(codigo, cargaLeida); !errors.Is(err, proto.ErrCadenaLarga) {
		t.Fatalf("error = %v, se esperaba ErrCadenaLarga", err)
	}
}

// TestLimitesTrama cubre los criterios 5, 6 y 7.
func TestLimitesTrama(t *testing.T) {
	// 32 MiB + 1 en peer: trama demasiado grande.
	if _, _, err := proto.LeerTrama(bytes.NewReader(hexa(t, "01 00 00 02")), proto.DialectoPeer); !errors.Is(err, proto.ErrTramaGrande) {
		t.Errorf("peer 32 MiB + 1: error = %v, se esperaba ErrTramaGrande", err)
	}

	// Init: 4096 se acepta, 4097 se rechaza.
	aceptada := append(u32Prueba(4096), make([]byte, 4096)...)
	if _, _, err := proto.LeerTrama(bytes.NewReader(aceptada), proto.DialectoInit); err != nil {
		t.Errorf("init 4096: error = %v, se esperaba nil", err)
	}
	if _, _, err := proto.LeerTrama(bytes.NewReader(hexa(t, "01 10 00 00")), proto.DialectoInit); !errors.Is(err, proto.ErrTramaGrande) {
		t.Errorf("init 4097: error = %v, se esperaba ErrTramaGrande", err)
	}

	// Longitudes menores que el código.
	if _, _, err := proto.LeerTrama(bytes.NewReader(u32Prueba(0)), proto.DialectoServidor); !errors.Is(err, proto.ErrTramaCorta) {
		t.Errorf("servidor longitud 0: error = %v, se esperaba ErrTramaCorta", err)
	}
	if _, _, err := proto.LeerTrama(bytes.NewReader(u32Prueba(2)), proto.DialectoPeer); !errors.Is(err, proto.ErrTramaCorta) {
		t.Errorf("peer longitud 2: error = %v, se esperaba ErrTramaCorta", err)
	}
}

// TestReservaTramaAcotada (criterio 6): una trama que declara 32 MiB y solo
// trae 10 bytes detrás da io.ErrUnexpectedEOF y no reserva la longitud
// declarada de golpe.
func TestReservaTramaAcotada(t *testing.T) {
	datos := make([]byte, 14)
	binary.LittleEndian.PutUint32(datos, 32<<20)
	var antes, despues runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&antes)
	for i := 0; i < 50; i++ {
		_, _, err := proto.LeerTrama(bytes.NewReader(datos), proto.DialectoPeer)
		if !errors.Is(err, io.ErrUnexpectedEOF) {
			t.Fatalf("error = %v, se esperaba io.ErrUnexpectedEOF", err)
		}
	}
	runtime.ReadMemStats(&despues)
	if usado := despues.TotalAlloc - antes.TotalAlloc; usado > 12<<20 {
		t.Fatalf("reserva excesiva: %d bytes para 50 tramas truncadas", usado)
	}
}

// decodificar llama al decodificador del dialecto.
func decodificar(d proto.Dialecto, codigo uint32, carga []byte) (proto.Mensaje, error) {
	switch d {
	case proto.DialectoServidor:
		return proto.DecodificarServidor(codigo, carga)
	case proto.DialectoPeer:
		return proto.DecodificarPeer(codigo, carga)
	default:
		return proto.DecodificarInit(codigo, carga)
	}
}

// TestTruncados (criterio 12): la carga de cada vector recortada byte a byte
// pasa al decodificador y da error, nunca pánico.
func TestTruncados(t *testing.T) {
	vectores := []struct {
		nombre   string
		dialecto proto.Dialecto
		hex      string
	}{
		{"LoginInvalidPass", proto.DialectoServidor, "14 00 00 00 01 00 00 00 00 0b 00 00 00 49 4e 56 41 4c 49 44 50 41 53 53"},
		{"CantConnectToPeer", proto.DialectoServidor, "08 00 00 00 e9 03 00 00 07 00 00 00"},
		{"PossibleParents", proto.DialectoServidor, "15 00 00 00 66 00 00 00 01 00 00 00 01 00 00 00 70 01 00 00 7f ba 08 00 00"},
		{"QueueUpload", proto.DialectoPeer, "1b 00 00 00 2b 00 00 00 13 00 00 00 40 40 61 62 63 5c 44 69 73 63 6f 5c 30 31 2e 66 6c 61 63"},
		{"TransferResponseOk", proto.DialectoPeer, "09 00 00 00 29 00 00 00 05 00 00 00 01"},
		{"PlaceInQueueResponse", proto.DialectoPeer, "1f 00 00 00 2c 00 00 00 13 00 00 00 40 40 61 62 63 5c 44 69 73 63 6f 5c 30 31 2e 66 6c 61 63 03 00 00 00"},
		{"UploadDenied", proto.DialectoPeer, "2f 00 00 00 32 00 00 00 13 00 00 00 40 40 61 62 63 5c 44 69 73 63 6f 5c 30 31 2e 66 6c 61 63 10 00 00 00 46 69 6c 65 20 6e 6f 74 20 73 68 61 72 65 64 2e"},
		{"UploadFailed", proto.DialectoPeer, "1b 00 00 00 2e 00 00 00 13 00 00 00 40 40 61 62 63 5c 44 69 73 63 6f 5c 30 31 2e 66 6c 61 63"},
		{"PlaceInQueueRequest", proto.DialectoPeer, "1b 00 00 00 33 00 00 00 13 00 00 00 40 40 61 62 63 5c 44 69 73 63 6f 5c 30 31 2e 66 6c 61 63"},
		{"FolderContentsRequest", proto.DialectoPeer, "17 00 00 00 24 00 00 00 09 00 00 00 0b 00 00 00 40 40 61 62 63 5c 44 69 73 63 6f"},
		{"PierceFireWall", proto.DialectoInit, "05 00 00 00 00 07 00 00 00"},
	}
	for _, vector := range vectores {
		datos := hexa(t, vector.hex)
		codigo, carga, err := proto.LeerTrama(bytes.NewReader(datos), vector.dialecto)
		if err != nil {
			t.Fatalf("%s: LeerTrama: %v", vector.nombre, err)
		}
		if _, err := decodificar(vector.dialecto, codigo, carga); err != nil {
			t.Fatalf("%s: el vector completo no decodifica: %v", vector.nombre, err)
		}
		for i := 0; i < len(carga); i++ {
			if _, err := decodificar(vector.dialecto, codigo, carga[:i]); err == nil {
				t.Fatalf("%s: recorte de %d bytes de la carga no dio error", vector.nombre, i)
			}
		}
	}

	// Peer 9 y 37: la carga comprimida recortada también da error.
	comprimidos := []struct {
		nombre string
		codigo uint32
		plain  []byte
	}{
		{"FileSearchResponse comprimido", proto.PeerFileSearchResponse, plainFileSearch(t)},
		{"FolderContentsResponse comprimido", proto.PeerFolderContentsResponse, plainFolderContents(t)},
	}
	for _, caso := range comprimidos {
		frame := cargaTrama(t, caso.codigo, comprimirPrueba(t, caso.plain))
		codigo, carga, err := proto.LeerTrama(bytes.NewReader(frame), proto.DialectoPeer)
		if err != nil {
			t.Fatalf("%s: LeerTrama: %v", caso.nombre, err)
		}
		for i := 0; i < len(carga); i++ {
			if _, err := proto.DecodificarPeer(codigo, carga[:i]); err == nil {
				t.Fatalf("%s: recorte de %d bytes de la carga no dio error", caso.nombre, i)
			}
		}
	}

	// Peer 9 y 37: recortar el texto plano antes de comprimir. En 9 se quita la
	// cola opcional (desconocido + privados) para que todo recorte estricto
	// sea un error.
	busqueda := plainFileSearch(t)
	planos := []struct {
		nombre string
		codigo uint32
		plain  []byte
	}{
		{"FileSearchResponse plano", proto.PeerFileSearchResponse, busqueda[:len(busqueda)-8]},
		{"FolderContentsResponse plano", proto.PeerFolderContentsResponse, plainFolderContents(t)},
	}
	for _, caso := range planos {
		for i := 0; i < len(caso.plain); i++ {
			comprimido := comprimirPrueba(t, caso.plain[:i])
			if _, err := proto.DecodificarPeer(caso.codigo, comprimido); err == nil {
				t.Fatalf("%s: recorte de %d bytes del texto plano no dio error", caso.nombre, i)
			}
		}
	}
}

// FuzzDecodificar (criterio 20): LeerTrama y los tres decodificadores sobre
// bytes arbitrarios no entran en pánico.
func FuzzDecodificar(f *testing.F) {
	semillas := []string{
		"48 00 00 00 01 00 00 00 08 00 00 00 75 73 65 72 6e 61 6d 65 08 00 00 00 70 61 73 73 77 6f 72 64 b1 00 00 00 20 00 00 00 64 35 31 63 39 61 37 65 39 33 35 33 37 34 36 61 36 30 32 30 66 39 36 30 32 64 34 35 32 39 32 39 01 00 00 00",
		"15 00 00 00 01 00 00 00 01 02 00 00 00 68 69 01 00 00 7f 01 00 00 00 78 00",
		"25 00 00 00 12 00 00 00 03 00 00 00 62 6f 62 01 00 00 00 46 01 00 00 7f ba 08 00 00 07 00 00 00 00 00 00 00 00 00 00 00 00",
		"13 00 00 00 01 05 00 00 00 61 6c 69 63 65 01 00 00 00 50 00 00 00 00",
		"1b 00 00 00 2b 00 00 00 13 00 00 00 40 40 61 62 63 5c 44 69 73 63 6f 5c 30 31 2e 66 6c 61 63",
		"08 00 00 00 40 00 00 00 aa bb cc dd",
	}
	for _, s := range semillas {
		crudo, err := hex.DecodeString(strings.ReplaceAll(s, " ", ""))
		if err != nil {
			f.Fatalf("semilla inválida %q: %v", s, err)
		}
		f.Add(crudo)
	}
	f.Fuzz(func(t *testing.T, datos []byte) {
		dialectos := []proto.Dialecto{proto.DialectoServidor, proto.DialectoPeer, proto.DialectoInit}
		for _, d := range dialectos {
			codigo, carga, err := proto.LeerTrama(bytes.NewReader(datos), d)
			if err != nil {
				continue
			}
			switch d {
			case proto.DialectoServidor:
				_, _ = proto.DecodificarServidor(codigo, carga)
			case proto.DialectoPeer:
				_, _ = proto.DecodificarPeer(codigo, carga)
			default:
				_, _ = proto.DecodificarInit(codigo, carga)
			}
		}
	})
}

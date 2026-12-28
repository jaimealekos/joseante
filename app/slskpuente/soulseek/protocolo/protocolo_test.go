package protocolo_test

import (
	"bytes"
	"compress/zlib"
	"encoding/binary"
	"encoding/hex"
	"net/netip"
	"reflect"
	"strings"
	"sync"
	"testing"

	proto "joseante/slskpuente/soulseek/protocolo"
)

// rutaF es la ruta de red de ejemplo de los vectores dorados.
const rutaF = "@@abc\\Disco\\01.flac"

// rutaCarpeta es la carpeta de ejemplo de los vectores dorados.
const rutaCarpeta = "@@abc\\Disco"

// hexa descodifica una cadena hex con espacios opcionales.
func hexa(t testing.TB, s string) []byte {
	t.Helper()
	b, err := hex.DecodeString(strings.ReplaceAll(s, " ", ""))
	if err != nil {
		t.Fatalf("hex inválido %q: %v", s, err)
	}
	return b
}

// concatenar une trozos de bytes.
func concatenar(trozos ...[]byte) []byte {
	var salida []byte
	for _, tr := range trozos {
		salida = append(salida, tr...)
	}
	return salida
}

// campoCadena arma u32 longitud + bytes, como el campo cadena del protocolo.
func campoCadena(b []byte) []byte {
	salida := make([]byte, 4, 4+len(b))
	binary.LittleEndian.PutUint32(salida, uint32(len(b)))
	return append(salida, b...)
}

// cargaTrama arma la carga de un mensaje de servidor/peer a partir del hex.
func cargaTrama(t *testing.T, codigo uint32, carga []byte) []byte {
	t.Helper()
	salida := make([]byte, 8, 8+len(carga))
	binary.LittleEndian.PutUint32(salida, uint32(4+len(carga)))
	binary.LittleEndian.PutUint32(salida[4:], codigo)
	return append(salida, carga...)
}

// ip4 construye un netip.Addr IPv4.
func ip4(a, b, c, d byte) netip.Addr {
	return netip.AddrFrom4([4]byte{a, b, c, d})
}

// --- Vectores de envío ---

func TestVectoresEnvioServidor(t *testing.T) {
	casos := []struct {
		nombre   string
		mensaje  proto.Mensaje
		esperado []byte
	}{
		{
			"Login",
			proto.Login{Usuario: "username", Contrasena: "password"},
			hexa(t, "48 00 00 00 01 00 00 00 08 00 00 00 75 73 65 72 6e 61 6d 65 08 00 00 00 70 61 73 73 77 6f 72 64 b1 00 00 00 20 00 00 00 64 35 31 63 39 61 37 65 39 33 35 33 37 34 36 61 36 30 32 30 66 39 36 30 32 64 34 35 32 39 32 39 01 00 00 00"),
		},
		{"SetWaitPort", proto.SetWaitPort{Puerto: 2234}, hexa(t, "08 00 00 00 02 00 00 00 ba 08 00 00")},
		{"SetStatus", proto.SetStatus{Estado: 2}, hexa(t, "08 00 00 00 1c 00 00 00 02 00 00 00")},
		{"SharedFoldersFiles", proto.SharedFoldersFiles{}, hexa(t, "0c 00 00 00 23 00 00 00 00 00 00 00 00 00 00 00")},
		{"HaveNoParent", proto.HaveNoParent{SinPadre: true}, hexa(t, "05 00 00 00 47 00 00 00 01")},
		{"BranchLevel", proto.BranchLevel{Nivel: 0}, hexa(t, "08 00 00 00 7e 00 00 00 00 00 00 00")},
		{"BranchRoot", proto.BranchRoot{Raiz: "alice"}, hexa(t, "0d 00 00 00 7f 00 00 00 05 00 00 00 61 6c 69 63 65")},
		{"AcceptChildren", proto.AcceptChildren{Acepta: false}, hexa(t, "05 00 00 00 64 00 00 00 00")},
		{"ServerPing", proto.ServerPing{}, hexa(t, "04 00 00 00 20 00 00 00")},
		{"FileSearch", proto.FileSearch{Token: 0x01020304, Consulta: "abc"}, hexa(t, "0f 00 00 00 1a 00 00 00 04 03 02 01 03 00 00 00 61 62 63")},
		{"GetPeerAddress", proto.GetPeerAddress{Usuario: "bob"}, hexa(t, "0b 00 00 00 03 00 00 00 03 00 00 00 62 6f 62")},
		{"ConnectToPeer", proto.ConnectToPeer{Token: 7, Usuario: "bob", Tipo: "P"}, hexa(t, "14 00 00 00 12 00 00 00 07 00 00 00 03 00 00 00 62 6f 62 01 00 00 00 50")},
		{"CantConnectToPeer", proto.CantConnectToPeer{Token: 7, Usuario: "bob"}, hexa(t, "0f 00 00 00 e9 03 00 00 07 00 00 00 03 00 00 00 62 6f 62")},
	}
	for _, caso := range casos {
		obtenido := caso.mensaje.Trama()
		if !bytes.Equal(obtenido, caso.esperado) {
			t.Errorf("%s: Trama() = % x, se esperaba % x", caso.nombre, obtenido, caso.esperado)
		}
	}
}

func TestVectoresEnvioInit(t *testing.T) {
	casos := []struct {
		nombre   string
		mensaje  proto.Mensaje
		esperado []byte
	}{
		{"PeerInit", proto.PeerInit{Usuario: "alice", Tipo: "P", Token: 0}, hexa(t, "13 00 00 00 01 05 00 00 00 61 6c 69 63 65 01 00 00 00 50 00 00 00 00")},
		{"PierceFireWall", proto.PierceFireWall{Token: 7}, hexa(t, "05 00 00 00 00 07 00 00 00")},
	}
	for _, caso := range casos {
		if obtenido := caso.mensaje.Trama(); !bytes.Equal(obtenido, caso.esperado) {
			t.Errorf("%s: Trama() = % x, se esperaba % x", caso.nombre, obtenido, caso.esperado)
		}
	}
}

func TestVectoresEnvioPeerClaro(t *testing.T) {
	f := hexa(t, "40 40 61 62 63 5c 44 69 73 63 6f 5c 30 31 2e 66 6c 61 63")
	casos := []struct {
		nombre   string
		mensaje  proto.Mensaje
		esperado []byte
	}{
		{"QueueUpload", proto.QueueUpload{Fichero: rutaF}, concatenar(hexa(t, "1b 00 00 00 2b 00 00 00 13 00 00 00"), f)},
		{"TransferRequest", proto.TransferRequest{Direccion: 1, Token: 5, Fichero: rutaF, Tamano: 1000}, concatenar(hexa(t, "2b 00 00 00 28 00 00 00 01 00 00 00 05 00 00 00 13 00 00 00"), f, hexa(t, "e8 03 00 00 00 00 00 00"))},
		{"TransferResponseOk", proto.TransferResponse{Token: 5, Permitido: true, Tamano: -1}, hexa(t, "09 00 00 00 29 00 00 00 05 00 00 00 01")},
		{"TransferResponseNo", proto.TransferResponse{Token: 5, Permitido: false, Tamano: -1, Motivo: "Cancelled"}, hexa(t, "16 00 00 00 29 00 00 00 05 00 00 00 00 09 00 00 00 43 61 6e 63 65 6c 6c 65 64")},
		{"PlaceInQueueRequest", proto.PlaceInQueueRequest{Fichero: rutaF}, concatenar(hexa(t, "1b 00 00 00 33 00 00 00 13 00 00 00"), f)},
		{"PlaceInQueueResponse", proto.PlaceInQueueResponse{Fichero: rutaF, Puesto: 3}, concatenar(hexa(t, "1f 00 00 00 2c 00 00 00 13 00 00 00"), f, hexa(t, "03 00 00 00"))},
		{"UploadDenied", proto.UploadDenied{Fichero: rutaF, Motivo: "File not shared."}, concatenar(hexa(t, "2f 00 00 00 32 00 00 00 13 00 00 00"), f, hexa(t, "10 00 00 00 46 69 6c 65 20 6e 6f 74 20 73 68 61 72 65 64 2e"))},
		{"UploadFailed", proto.UploadFailed{Fichero: rutaF}, concatenar(hexa(t, "1b 00 00 00 2e 00 00 00 13 00 00 00"), f)},
		{"UserInfoRequest", proto.UserInfoRequest{}, hexa(t, "04 00 00 00 0f 00 00 00")},
		{"UserInfoResponse", proto.UserInfoResponse{}, hexa(t, "16 00 00 00 10 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00")},
		{"FolderContentsRequest", proto.FolderContentsRequest{Token: 9, Carpeta: rutaCarpeta}, hexa(t, "17 00 00 00 24 00 00 00 09 00 00 00 0b 00 00 00 40 40 61 62 63 5c 44 69 73 63 6f")},
	}
	for _, caso := range casos {
		if obtenido := caso.mensaje.Trama(); !bytes.Equal(obtenido, caso.esperado) {
			t.Errorf("%s: Trama() = % x, se esperaba % x", caso.nombre, obtenido, caso.esperado)
		}
	}
}

// --- Vectores recibidos ---

func TestVectoresRecibidosServidor(t *testing.T) {
	ip := ip4(127, 0, 0, 1)
	casos := []struct {
		nombre   string
		hex      string
		esperado proto.Mensaje
	}{
		{"LoginOk", "15 00 00 00 01 00 00 00 01 02 00 00 00 68 69 01 00 00 7f 01 00 00 00 78 00", proto.LoginRecibido{Ok: true, Saludo: "hi", IP: ip}},
		{"LoginInvalidPass", "14 00 00 00 01 00 00 00 00 0b 00 00 00 49 4e 56 41 4c 49 44 50 41 53 53", proto.LoginRecibido{Motivo: "INVALIDPASS"}},
		{"GetPeerAddress", "19 00 00 00 03 00 00 00 03 00 00 00 62 6f 62 01 00 00 7f ba 08 00 00 00 00 00 00 00 00", proto.GetPeerAddressRecibido{Usuario: "bob", IP: ip, Puerto: 2234}},
		{"ConnectToPeer", "25 00 00 00 12 00 00 00 03 00 00 00 62 6f 62 01 00 00 00 46 01 00 00 7f ba 08 00 00 07 00 00 00 00 00 00 00 00 00 00 00 00", proto.ConnectToPeerRecibido{Usuario: "bob", Tipo: "F", IP: ip, Puerto: 2234, Token: 7}},
		{"CantConnectToPeer", "08 00 00 00 e9 03 00 00 07 00 00 00", proto.CantConnectToPeerRecibido{Token: 7}},
		{"Relogged", "04 00 00 00 29 00 00 00", proto.Relogged{}},
		{"PossibleParents", "15 00 00 00 66 00 00 00 01 00 00 00 01 00 00 00 70 01 00 00 7f ba 08 00 00", proto.PossibleParents{Cantidad: 1}},
		{"Ignorado", "08 00 00 00 40 00 00 00 aa bb cc dd", proto.Ignorado{Numero: 64, Carga: hexa(t, "aa bb cc dd")}},
	}
	for _, caso := range casos {
		datos := hexa(t, caso.hex)
		codigo, carga, err := proto.LeerTrama(bytes.NewReader(datos), proto.DialectoServidor)
		if err != nil {
			t.Errorf("%s: LeerTrama: %v", caso.nombre, err)
			continue
		}
		obtenido, err := proto.DecodificarServidor(codigo, carga)
		if err != nil {
			t.Errorf("%s: DecodificarServidor: %v", caso.nombre, err)
			continue
		}
		if !reflect.DeepEqual(obtenido, caso.esperado) {
			t.Errorf("%s: obtenido %#v, se esperaba %#v", caso.nombre, obtenido, caso.esperado)
		}
		if obtenido.Codigo() != caso.esperado.Codigo() {
			t.Errorf("%s: Codigo() = %d, se esperaba %d", caso.nombre, obtenido.Codigo(), caso.esperado.Codigo())
		}
	}
}

func TestVectoresRecibidosInit(t *testing.T) {
	datos := hexa(t, "0f 00 00 00 01 05 00 00 00 61 6c 69 63 65 01 00 00 00 50")
	codigo, carga, err := proto.LeerTrama(bytes.NewReader(datos), proto.DialectoInit)
	if err != nil {
		t.Fatalf("LeerTrama: %v", err)
	}
	obtenido, err := proto.DecodificarInit(codigo, carga)
	if err != nil {
		t.Fatalf("DecodificarInit: %v", err)
	}
	esperado := proto.PeerInit{Usuario: "alice", Tipo: "P", Token: 0}
	if !reflect.DeepEqual(obtenido, esperado) {
		t.Fatalf("PeerInit sin token: obtenido %#v, se esperaba %#v", obtenido, esperado)
	}
}

// --- Ida y vuelta ---

func TestIdaYVuelta(t *testing.T) {
	ip := ip4(127, 0, 0, 1)
	servidor := []struct {
		nombre  string
		mensaje proto.Mensaje
	}{
		{"LoginRecibidoOk", proto.LoginRecibido{Ok: true, Saludo: "hi", IP: ip}},
		{"LoginRecibidoNo", proto.LoginRecibido{Motivo: "SVRFULL"}},
		{"GetPeerAddressRecibido", proto.GetPeerAddressRecibido{Usuario: "bob", IP: ip, Puerto: 2234}},
		{"ConnectToPeerRecibido", proto.ConnectToPeerRecibido{Usuario: "bob", Tipo: "F", IP: ip, Puerto: 2234, Token: 7, Privilegiado: true}},
		{"CantConnectToPeerRecibido", proto.CantConnectToPeerRecibido{Token: 7}},
		{"Relogged", proto.Relogged{}},
		{"PossibleParents", proto.PossibleParents{Cantidad: 3}},
		{"Ignorado", proto.Ignorado{Numero: 64, Carga: []byte{0xaa, 0xbb}}},
	}
	for _, caso := range servidor {
		codigo, carga, err := proto.LeerTrama(bytes.NewReader(caso.mensaje.Trama()), proto.DialectoServidor)
		if err != nil {
			t.Errorf("%s: LeerTrama: %v", caso.nombre, err)
			continue
		}
		obtenido, err := proto.DecodificarServidor(codigo, carga)
		if err != nil {
			t.Errorf("%s: DecodificarServidor: %v", caso.nombre, err)
			continue
		}
		if !reflect.DeepEqual(obtenido, caso.mensaje) {
			t.Errorf("%s: ida y vuelta %#v, se esperaba %#v", caso.nombre, obtenido, caso.mensaje)
		}
	}

	peer := []proto.Mensaje{
		proto.UserInfoRequest{},
		proto.UserInfoResponse{Descripcion: "d", TotalSubidas: 1, Cola: 2, SlotsLibres: true, Permiso: 3},
		proto.FolderContentsRequest{Token: 9, Carpeta: rutaCarpeta},
		proto.TransferRequest{Direccion: 1, Token: 5, Fichero: rutaF, Tamano: 1000},
		proto.TransferResponse{Token: 5, Permitido: true, Tamano: 1000},
		proto.TransferResponse{Token: 5, Permitido: false, Tamano: -1, Motivo: "Cancelled"},
		proto.QueueUpload{Fichero: rutaF},
		proto.PlaceInQueueResponse{Fichero: rutaF, Puesto: 3},
		proto.UploadFailed{Fichero: rutaF},
		proto.UploadDenied{Fichero: rutaF, Motivo: "File not shared."},
		proto.PlaceInQueueRequest{Fichero: rutaF},
		proto.Ignorado{Numero: 5, Carga: []byte{0x01, 0x02}},
	}
	for _, mensaje := range peer {
		codigo, carga, err := proto.LeerTrama(bytes.NewReader(mensaje.Trama()), proto.DialectoPeer)
		if err != nil {
			t.Errorf("peer %T: LeerTrama: %v", mensaje, err)
			continue
		}
		obtenido, err := proto.DecodificarPeer(codigo, carga)
		if err != nil {
			t.Errorf("peer %T: DecodificarPeer: %v", mensaje, err)
			continue
		}
		if !reflect.DeepEqual(obtenido, mensaje) {
			t.Errorf("peer %T: ida y vuelta %#v, se esperaba %#v", mensaje, obtenido, mensaje)
		}
	}

	inits := []proto.Mensaje{
		proto.PeerInit{Usuario: "alice", Tipo: "P", Token: 0},
		proto.PierceFireWall{Token: 7},
	}
	for _, mensaje := range inits {
		codigo, carga, err := proto.LeerTrama(bytes.NewReader(mensaje.Trama()), proto.DialectoInit)
		if err != nil {
			t.Errorf("init %T: LeerTrama: %v", mensaje, err)
			continue
		}
		obtenido, err := proto.DecodificarInit(codigo, carga)
		if err != nil {
			t.Errorf("init %T: DecodificarInit: %v", mensaje, err)
			continue
		}
		if !reflect.DeepEqual(obtenido, mensaje) {
			t.Errorf("init %T: ida y vuelta %#v, se esperaba %#v", mensaje, obtenido, mensaje)
		}
	}
}

// --- Peer comprimidos ---

func TestPeerComprimidos(t *testing.T) {
	fichero := proto.Fichero{
		Ruta: rutaF, Tamano: 1000,
		Atributos: proto.Atributos{Duracion: 200, Muestreo: 44100},
	}
	plainBusqueda := plainFileSearch(t)
	plainCarpetas := plainFolderContents(t)

	busquedaEsperada := proto.FileSearchResponse{
		Usuario: "bob", Token: 0x01020304,
		Ficheros:  []proto.Fichero{fichero},
		SlotLibre: true, Velocidad: 50000, Cola: 0,
	}
	carpetasEsperada := proto.FolderContentsResponse{
		Token: 9, Carpeta: rutaCarpeta,
		Carpetas: []proto.Carpeta{{Nombre: rutaCarpeta, Ficheros: []proto.Fichero{fichero}}},
	}

	casos := []struct {
		nombre   string
		codigo   uint32
		plain    []byte
		esperado proto.Mensaje
	}{
		{"FileSearchResponse", proto.PeerFileSearchResponse, plainBusqueda, busquedaEsperada},
		{"FolderContentsResponse", proto.PeerFolderContentsResponse, plainCarpetas, carpetasEsperada},
	}
	for _, caso := range casos {
		comprimido := comprimirPrueba(t, caso.plain)
		datos := cargaTrama(t, caso.codigo, comprimido)
		codigo, carga, err := proto.LeerTrama(bytes.NewReader(datos), proto.DialectoPeer)
		if err != nil {
			t.Errorf("%s: LeerTrama: %v", caso.nombre, err)
			continue
		}
		obtenido, err := proto.DecodificarPeer(codigo, carga)
		if err != nil {
			t.Errorf("%s: DecodificarPeer: %v", caso.nombre, err)
			continue
		}
		if !reflect.DeepEqual(obtenido, caso.esperado) {
			t.Errorf("%s: obtenido %#v, se esperaba %#v", caso.nombre, obtenido, caso.esperado)
		}

		// Trama() -> LeerTrama -> DecodificarPeer.
		codigo2, carga2, err := proto.LeerTrama(bytes.NewReader(caso.esperado.Trama()), proto.DialectoPeer)
		if err != nil {
			t.Errorf("%s: ida y vuelta LeerTrama: %v", caso.nombre, err)
			continue
		}
		obtenido2, err := proto.DecodificarPeer(codigo2, carga2)
		if err != nil {
			t.Errorf("%s: ida y vuelta DecodificarPeer: %v", caso.nombre, err)
			continue
		}
		if !reflect.DeepEqual(obtenido2, caso.esperado) {
			t.Errorf("%s: ida y vuelta %#v, se esperaba %#v", caso.nombre, obtenido2, caso.esperado)
		}
	}
}

func comprimirPrueba(t *testing.T, plano []byte) []byte {
	t.Helper()
	var b bytes.Buffer
	w := zlib.NewWriter(&b)
	if _, err := w.Write(plano); err != nil {
		t.Fatalf("comprimir: %v", err)
	}
	if err := w.Close(); err != nil {
		t.Fatalf("comprimir: %v", err)
	}
	return b.Bytes()
}

// plainFileSearch arma la carga en claro de FileSearchResponse de los vectores.
func plainFileSearch(t testing.TB) []byte {
	f := hexa(t, "40 40 61 62 63 5c 44 69 73 63 6f 5c 30 31 2e 66 6c 61 63")
	return concatenar(
		hexa(t, "03 00 00 00 62 6f 62 04 03 02 01 01 00 00 00 01 13 00 00 00"),
		f,
		hexa(t, "e8 03 00 00 00 00 00 00 00 00 00 00 02 00 00 00 01 00 00 00 c8 00 00 00 04 00 00 00 44 ac 00 00 01 50 c3 00 00 00 00 00 00 00 00 00 00 00 00 00 00"),
	)
}

// plainFolderContents arma la carga en claro de FolderContentsResponse.
func plainFolderContents(t testing.TB) []byte {
	f := hexa(t, "40 40 61 62 63 5c 44 69 73 63 6f 5c 30 31 2e 66 6c 61 63")
	return concatenar(
		hexa(t, "09 00 00 00 0b 00 00 00 40 40 61 62 63 5c 44 69 73 63 6f 01 00 00 00 0b 00 00 00 40 40 61 62 63 5c 44 69 73 63 6f 01 00 00 00 01 13 00 00 00"),
		f,
		hexa(t, "e8 03 00 00 00 00 00 00 00 00 00 00 02 00 00 00 01 00 00 00 c8 00 00 00 04 00 00 00 44 ac 00 00"),
	)
}

// --- Cadenas (criterio 4) ---

func TestCadenasWindows1252YUTF8(t *testing.T) {
	casos := []struct {
		nombre   string
		campoHex string
		esperado string
	}{
		{"cp1252", "04 00 00 00 63 61 66 e9", "café"},
		{"utf8", "05 00 00 00 63 61 66 c3 a9", "café"},
		{"euro", "01 00 00 00 80", "€"},
		{"controlC1", "01 00 00 00 81", "\u0081"},
	}
	for _, caso := range casos {
		carga := append([]byte{0}, hexa(t, caso.campoHex)...)
		datos := cargaTrama(t, proto.SrvLogin, carga)
		codigo, cargaLeida, err := proto.LeerTrama(bytes.NewReader(datos), proto.DialectoServidor)
		if err != nil {
			t.Fatalf("%s: LeerTrama: %v", caso.nombre, err)
		}
		mensaje, err := proto.DecodificarServidor(codigo, cargaLeida)
		if err != nil {
			t.Fatalf("%s: DecodificarServidor: %v", caso.nombre, err)
		}
		login, ok := mensaje.(proto.LoginRecibido)
		if !ok {
			t.Fatalf("%s: tipo %T", caso.nombre, mensaje)
		}
		if login.Motivo != caso.esperado {
			t.Errorf("%s: Motivo = %q, se esperaba %q", caso.nombre, login.Motivo, caso.esperado)
		}
	}
}

// --- Atributos (criterio 16) ---

func TestAtributos(t *testing.T) {
	var carga []byte
	carga = append(carga, campoCadena([]byte("u"))...)
	carga = append(carga, u32Prueba(1)...)
	carga = append(carga, u32Prueba(1)...) // 1 fichero
	carga = append(carga, 1)               // marca
	carga = append(carga, campoCadena([]byte("a"))...)
	carga = append(carga, u64Prueba(1)...)
	carga = append(carga, campoCadena(nil)...)
	carga = append(carga, u32Prueba(5)...) // 5 atributos
	for _, par := range [][2]uint32{{0, 320}, {1, 200}, {2, 1}, {3, 99}, {99, 5}} {
		carga = append(carga, u32Prueba(par[0])...)
		carga = append(carga, u32Prueba(par[1])...)
	}
	carga = append(carga, 0)               // slot libre
	carga = append(carga, u32Prueba(0)...) // velocidad
	carga = append(carga, u32Prueba(0)...) // cola
	carga = append(carga, u32Prueba(0)...) // desconocido
	carga = append(carga, u32Prueba(0)...) // privados

	mensaje, err := proto.DecodificarPeer(proto.PeerFileSearchResponse, comprimirPrueba(t, carga))
	if err != nil {
		t.Fatalf("DecodificarPeer: %v", err)
	}
	respuesta := mensaje.(proto.FileSearchResponse)
	if len(respuesta.Ficheros) != 1 {
		t.Fatalf("ficheros = %d, se esperaba 1", len(respuesta.Ficheros))
	}
	atributos := respuesta.Ficheros[0].Atributos
	esperado := proto.Atributos{Bitrate: 320, Duracion: 200, VBR: true}
	if atributos != esperado {
		t.Fatalf("Atributos = %#v, se esperaba %#v", atributos, esperado)
	}
}

func u32Prueba(v uint32) []byte {
	salida := make([]byte, 4)
	binary.LittleEndian.PutUint32(salida, v)
	return salida
}

func u64Prueba(v uint64) []byte {
	salida := make([]byte, 8)
	binary.LittleEndian.PutUint64(salida, v)
	return salida
}

// --- Transferencia (criterios 14 y 15) ---

func TestTransferResponseOpcionales(t *testing.T) {
	// Permitido con 8 bytes de tamaño.
	carga := concatenar(u32Prueba(5), []byte{1}, u64Prueba(1234))
	mensaje, err := proto.DecodificarPeer(proto.PeerTransferResponse, carga)
	if err != nil {
		t.Fatalf("permitido con tamaño: %v", err)
	}
	resp := mensaje.(proto.TransferResponse)
	if resp.Tamano != 1234 {
		t.Errorf("Tamano = %d, se esperaba 1234", resp.Tamano)
	}

	// Permitido sin tamaño.
	mensaje, err = proto.DecodificarPeer(proto.PeerTransferResponse, concatenar(u32Prueba(5), []byte{1}))
	if err != nil {
		t.Fatalf("permitido sin tamaño: %v", err)
	}
	if resp := mensaje.(proto.TransferResponse); resp.Tamano != -1 {
		t.Errorf("Tamano = %d, se esperaba -1", resp.Tamano)
	}

	// Rechazado sin motivo.
	mensaje, err = proto.DecodificarPeer(proto.PeerTransferResponse, concatenar(u32Prueba(5), []byte{0}))
	if err != nil {
		t.Fatalf("rechazado sin motivo: %v", err)
	}
	if resp := mensaje.(proto.TransferResponse); resp.Motivo != "" {
		t.Errorf("Motivo = %q, se esperaba vacío", resp.Motivo)
	}
}

func TestTransferRequestOpcionales(t *testing.T) {
	// Dirección 0: no lee tamaño.
	carga := concatenar(u32Prueba(0), u32Prueba(5), campoCadena([]byte("f")))
	mensaje, err := proto.DecodificarPeer(proto.PeerTransferRequest, carga)
	if err != nil {
		t.Fatalf("dirección 0: %v", err)
	}
	if req := mensaje.(proto.TransferRequest); req.Tamano != -1 {
		t.Errorf("dirección 0: Tamano = %d, se esperaba -1", req.Tamano)
	}

	// Dirección 1 con tamaño −1 (todos los bits a 1).
	carga = concatenar(u32Prueba(1), u32Prueba(5), campoCadena([]byte("f")), u64Prueba(^uint64(0)))
	mensaje, err = proto.DecodificarPeer(proto.PeerTransferRequest, carga)
	if err != nil {
		t.Fatalf("dirección 1 sentinela: %v", err)
	}
	if req := mensaje.(proto.TransferRequest); req.Tamano != -1 {
		t.Errorf("dirección 1 sentinela: Tamano = %d, se esperaba -1", req.Tamano)
	}
}

// --- Login con detalle (criterio 13) ---

func TestLoginSinSupporterYConDetalle(t *testing.T) {
	// Ok sin el byte final de supporter.
	datos := hexa(t, "14 00 00 00 01 00 00 00 01 02 00 00 00 68 69 01 00 00 7f 01 00 00 00 78")
	codigo, carga, err := proto.LeerTrama(bytes.NewReader(datos), proto.DialectoServidor)
	if err != nil {
		t.Fatalf("LeerTrama: %v", err)
	}
	mensaje, err := proto.DecodificarServidor(codigo, carga)
	if err != nil {
		t.Fatalf("DecodificarServidor: %v", err)
	}
	if login := mensaje.(proto.LoginRecibido); !login.Ok {
		t.Fatalf("Ok = false, se esperaba true")
	}

	// Rechazo con detalle.
	detalle := "Nick too long."
	carga = concatenar(
		[]byte{0},
		campoCadena([]byte("INVALIDUSERNAME")),
		campoCadena([]byte(detalle)),
	)
	datos = cargaTrama(t, proto.SrvLogin, carga)
	codigo, carga, err = proto.LeerTrama(bytes.NewReader(datos), proto.DialectoServidor)
	if err != nil {
		t.Fatalf("LeerTrama detalle: %v", err)
	}
	mensaje, err = proto.DecodificarServidor(codigo, carga)
	if err != nil {
		t.Fatalf("DecodificarServidor detalle: %v", err)
	}
	login := mensaje.(proto.LoginRecibido)
	if login.Motivo != "INVALIDUSERNAME" || login.Detalle != detalle {
		t.Fatalf("rechazo con detalle: %#v", login)
	}
}

// --- Fichero F (vectores) ---

func TestFicheroF(t *testing.T) {
	if obtenido := proto.CodificarInicioFichero(5); !bytes.Equal(obtenido, hexa(t, "05 00 00 00")) {
		t.Errorf("CodificarInicioFichero = % x", obtenido)
	}
	if obtenido := proto.CodificarDesplazamiento(0x0102030405060708); !bytes.Equal(obtenido, hexa(t, "08 07 06 05 04 03 02 01")) {
		t.Errorf("CodificarDesplazamiento = % x", obtenido)
	}
	token, err := proto.LeerInicioFichero(bytes.NewReader(hexa(t, "05 00 00 00")))
	if err != nil || token != 5 {
		t.Errorf("LeerInicioFichero = %d, %v", token, err)
	}
	desde, err := proto.LeerDesplazamiento(bytes.NewReader(hexa(t, "ff ff ff ff ff ff ff ff")))
	if err != nil || desde != 0 {
		t.Errorf("LeerDesplazamiento sentinela = %d, %v", desde, err)
	}
}

// --- Utilidades (criterios 17 y 18) ---

func TestHashLogin(t *testing.T) {
	if obtenido := proto.HashLogin("username", "password"); obtenido != "d51c9a7e9353746a6020f9602d452929" {
		t.Fatalf("HashLogin = %q", obtenido)
	}
}

func TestRutas(t *testing.T) {
	if obtenido := proto.CarpetaDe(rutaF); obtenido != rutaCarpeta {
		t.Errorf("CarpetaDe = %q, se esperaba %q", obtenido, rutaCarpeta)
	}
	if obtenido := proto.NombreDe(rutaF); obtenido != "01.flac" {
		t.Errorf("NombreDe = %q", obtenido)
	}
	if obtenido := proto.CarpetaDe("x"); obtenido != "" {
		t.Errorf("CarpetaDe(\"x\") = %q, se esperaba vacío", obtenido)
	}
}

// TestNuevoTokenConcurrente (criterio 19): 100 000 llamadas desde 8 gorrutinas
// no repiten token y ninguna es 0.
func TestNuevoTokenConcurrente(t *testing.T) {
	const total = 100000
	const gorutinas = 8
	salida := make(chan uint32, total)
	var wg sync.WaitGroup
	for g := 0; g < gorutinas; g++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for i := 0; i < total/gorutinas; i++ {
				salida <- proto.NuevoToken()
			}
		}()
	}
	wg.Wait()
	close(salida)
	vistos := make(map[uint32]struct{}, total)
	for token := range salida {
		if token == 0 {
			t.Fatalf("NuevoToken devolvió 0")
		}
		if _, repetido := vistos[token]; repetido {
			t.Fatalf("token repetido: %d", token)
		}
		vistos[token] = struct{}{}
	}
	if len(vistos) != total {
		t.Fatalf("tokens únicos = %d, se esperaban %d", len(vistos), total)
	}
}

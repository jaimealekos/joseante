package protocolo_test

import (
	"bytes"
	"errors"
	"testing"

	proto "joseante/slskpuente/soulseek/protocolo"
)

// respuestaConRuta arma un FileSearchResponse de un fichero, cortado tras la ruta.
func respuestaConRuta(t *testing.T, largo int) []byte {
	t.Helper()
	carga := concatenar(campoCadena([]byte("u")), u32Prueba(1), u32Prueba(1), []byte{1},
		campoCadena(bytes.Repeat([]byte("a"), largo)))
	return comprimirPrueba(t, carga)
}

func TestRutaDeFicheroLarga(t *testing.T) {
	if _, err := proto.DecodificarPeer(proto.PeerFileSearchResponse, respuestaConRuta(t, proto.MaxRutaFichero+1)); !errors.Is(err, proto.ErrCadenaLarga) {
		t.Fatalf("sobre el tope: error = %v, se esperaba ErrCadenaLarga", err)
	}
	if _, err := proto.DecodificarPeer(proto.PeerFileSearchResponse, respuestaConRuta(t, proto.MaxRutaFichero)); errors.Is(err, proto.ErrCadenaLarga) {
		t.Fatalf("en el tope: error = %v", err)
	}
}

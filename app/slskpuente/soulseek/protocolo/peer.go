package protocolo

import "math"

// Códigos de mensaje de peer.
const (
	PeerFileSearchResponse     = 9
	PeerUserInfoRequest        = 15
	PeerUserInfoResponse       = 16
	PeerFolderContentsRequest  = 36
	PeerFolderContentsResponse = 37
	PeerTransferRequest        = 40
	PeerTransferResponse       = 41
	PeerQueueUpload            = 43
	PeerPlaceInQueueResponse   = 44
	PeerUploadFailed           = 46
	PeerUploadDenied           = 50
	PeerPlaceInQueueRequest    = 51
)

// Direcciones de TransferRequest.
const (
	DireccionBajada = 0
	DireccionSubida = 1
)

// Atributos de audio de un fichero; 0 = desconocido.
type Atributos struct {
	Bitrate  int
	Duracion int
	VBR      bool
	Muestreo int
	Bits     int
}

// Fichero de 9 y 37: marca, nombre, tamaño, extensión y atributos.
type Fichero struct {
	Ruta      string // en 9: ruta de red completa; en 37: solo el nombre
	Tamano    int64  // u64 en el cable; > math.MaxInt64 se lee como -1
	Extension string
	Atributos Atributos
}

// Carpeta de 9 y 37.
type Carpeta struct {
	Nombre   string
	Ficheros []Fichero
}

// FileSearchResponse (9, zlib).
type FileSearchResponse struct {
	Usuario   string
	Token     uint32
	Ficheros  []Fichero
	SlotLibre bool
	Velocidad uint32
	Cola      uint32
	Privados  []Fichero
}

// UserInfoRequest (15, vacío).
type UserInfoRequest struct{}

// UserInfoResponse (16).
type UserInfoResponse struct {
	Descripcion  string
	TotalSubidas uint32
	Cola         uint32
	SlotsLibres  bool
	Permiso      uint32 // opcional al leer; al escribir siempre
}

// FolderContentsRequest (36).
type FolderContentsRequest struct {
	Token   uint32
	Carpeta string
}

// FolderContentsResponse (37, zlib).
type FolderContentsResponse struct {
	Token    uint32
	Carpeta  string
	Carpetas []Carpeta
}

// TransferRequest (40).
type TransferRequest struct {
	Direccion uint32
	Token     uint32
	Fichero   string
	Tamano    int64 // solo si Direccion == 1; -1 si falta o desborda
}

// TransferResponse (41).
type TransferResponse struct {
	Token     uint32
	Permitido bool
	Tamano    int64  // -1 = no va
	Motivo    string // si !Permitido
}

// QueueUpload (43).
type QueueUpload struct{ Fichero string }

// PlaceInQueueResponse (44).
type PlaceInQueueResponse struct {
	Fichero string
	Puesto  uint32
}

// UploadFailed (46).
type UploadFailed struct{ Fichero string }

// UploadDenied (50).
type UploadDenied struct{ Fichero, Motivo string }

// PlaceInQueueRequest (51).
type PlaceInQueueRequest struct{ Fichero string }

// tamAInt64 convierte un u64 del cable: por encima de math.MaxInt64 es -1.
func tamAInt64(v uint64) int64 {
	if v > math.MaxInt64 {
		return -1
	}
	return int64(v)
}

// leerFichero lee una entrada de fichero con su marca, sin descontar del
// presupuesto común (el contador de la lista ya lo hizo).
func leerFichero(l *lector) (Fichero, error) {
	l.campo = "marca"
	if _, err := l.u8(); err != nil { // marca, se ignora
		return Fichero{}, err
	}
	l.campo = "nombre"
	ruta, err := l.cadenaCorta(MaxRutaFichero)
	if err != nil {
		return Fichero{}, err
	}
	l.campo = "tamano"
	tam, err := l.u64()
	if err != nil {
		return Fichero{}, err
	}
	l.campo = "extension"
	ext, err := l.cadenaCorta(MaxRutaFichero)
	if err != nil {
		return Fichero{}, err
	}
	l.campo = "atributos"
	pares, err := lista(l, 8, func(l *lector) ([2]uint32, error) {
		l.campo = "atributo codigo"
		codigo, err := l.u32()
		if err != nil {
			return [2]uint32{}, err
		}
		l.campo = "atributo valor"
		valor, err := l.u32()
		if err != nil {
			return [2]uint32{}, err
		}
		return [2]uint32{codigo, valor}, nil
	})
	if err != nil {
		return Fichero{}, err
	}
	f := Fichero{Ruta: decodificarCadena(ruta), Tamano: tamAInt64(tam), Extension: decodificarCadena(ext)}
	aplicarAtributos(&f.Atributos, pares)
	return f, nil
}

// aplicarAtributos rellena los atributos conocidos; si un código se repite,
// gana el primero, y el 3 y cualquier otro se ignoran.
func aplicarAtributos(a *Atributos, pares [][2]uint32) {
	var bitrate, duracion, vbr, muestreo, bits bool
	for _, p := range pares {
		switch p[0] {
		case 0:
			if !bitrate {
				a.Bitrate, bitrate = int(p[1]), true
			}
		case 1:
			if !duracion {
				a.Duracion, duracion = int(p[1]), true
			}
		case 2:
			if !vbr {
				a.VBR, vbr = p[1] != 0, true
			}
		case 4:
			if !muestreo {
				a.Muestreo, muestreo = int(p[1]), true
			}
		case 5:
			if !bits {
				a.Bits, bits = int(p[1]), true
			}
		}
	}
}

// escribirFichero escribe marca, nombre, tamaño, extensión y atributos.
func escribirFichero(e *escritor, f Fichero) {
	e.u8(1)
	e.cadena(f.Ruta)
	e.u64(uint64(f.Tamano))
	e.cadena(f.Extension)
	var pares [][2]uint32
	if f.Atributos.Bitrate != 0 {
		pares = append(pares, [2]uint32{0, uint32(f.Atributos.Bitrate)})
	}
	if f.Atributos.Duracion != 0 {
		pares = append(pares, [2]uint32{1, uint32(f.Atributos.Duracion)})
	}
	if f.Atributos.VBR {
		pares = append(pares, [2]uint32{2, 1})
	}
	if f.Atributos.Muestreo != 0 {
		pares = append(pares, [2]uint32{4, uint32(f.Atributos.Muestreo)})
	}
	if f.Atributos.Bits != 0 {
		pares = append(pares, [2]uint32{5, uint32(f.Atributos.Bits)})
	}
	e.u32(uint32(len(pares)))
	for _, p := range pares {
		e.u32(p[0])
		e.u32(p[1])
	}
}

// leerCarpeta lee una carpeta y descuenta sus ficheros del presupuesto común.
func leerCarpeta(l *lector, presupuesto *int) (Carpeta, error) {
	l.campo = "nombre de carpeta"
	nombre, err := l.cadena()
	if err != nil {
		return Carpeta{}, err
	}
	l.campo = "ficheros"
	ficheros, err := listaConPresupuesto(l, presupuesto, 21, leerFichero)
	if err != nil {
		return Carpeta{}, err
	}
	return Carpeta{Nombre: nombre, Ficheros: ficheros}, nil
}

// escribirCarpeta escribe nombre y lista de ficheros.
func escribirCarpeta(e *escritor, c Carpeta) {
	e.cadena(c.Nombre)
	e.u32(uint32(len(c.Ficheros)))
	for _, f := range c.Ficheros {
		escribirFichero(e, f)
	}
}

// codigoComprimido dice si la carga del código va en zlib.
func codigoComprimido(codigo uint32) bool {
	return codigo == PeerFileSearchResponse || codigo == PeerFolderContentsResponse
}

func (m FileSearchResponse) Codigo() uint32 { return PeerFileSearchResponse }
func (m FileSearchResponse) Trama() []byte {
	e := nuevoEscritor()
	e.cadena(m.Usuario)
	e.u32(m.Token)
	e.u32(uint32(len(m.Ficheros)))
	for _, f := range m.Ficheros {
		escribirFichero(e, f)
	}
	e.booleano(m.SlotLibre)
	e.u32(m.Velocidad)
	e.u32(m.Cola)
	e.u32(0) // campo desconocido
	e.u32(uint32(len(m.Privados)))
	for _, f := range m.Privados {
		escribirFichero(e, f)
	}
	return tramaU32(PeerFileSearchResponse, func(e2 *escritor) { e2.bruto(comprimir(e.datos())) })
}

func (m UserInfoRequest) Codigo() uint32 { return PeerUserInfoRequest }
func (m UserInfoRequest) Trama() []byte {
	return tramaU32(PeerUserInfoRequest, func(*escritor) {})
}

func (m UserInfoResponse) Codigo() uint32 { return PeerUserInfoResponse }
func (m UserInfoResponse) Trama() []byte {
	return tramaU32(PeerUserInfoResponse, func(e *escritor) {
		e.cadena(m.Descripcion)
		e.booleano(false) // sin imagen
		e.u32(m.TotalSubidas)
		e.u32(m.Cola)
		e.booleano(m.SlotsLibres)
		e.u32(m.Permiso)
	})
}

func (m FolderContentsRequest) Codigo() uint32 { return PeerFolderContentsRequest }
func (m FolderContentsRequest) Trama() []byte {
	return tramaU32(PeerFolderContentsRequest, func(e *escritor) {
		e.u32(m.Token)
		e.cadena(m.Carpeta)
	})
}

func (m FolderContentsResponse) Codigo() uint32 { return PeerFolderContentsResponse }
func (m FolderContentsResponse) Trama() []byte {
	e := nuevoEscritor()
	e.u32(m.Token)
	e.cadena(m.Carpeta)
	e.u32(uint32(len(m.Carpetas)))
	for _, c := range m.Carpetas {
		escribirCarpeta(e, c)
	}
	return tramaU32(PeerFolderContentsResponse, func(e2 *escritor) { e2.bruto(comprimir(e.datos())) })
}

func (m TransferRequest) Codigo() uint32 { return PeerTransferRequest }
func (m TransferRequest) Trama() []byte {
	return tramaU32(PeerTransferRequest, func(e *escritor) {
		e.u32(m.Direccion)
		e.u32(m.Token)
		e.cadena(m.Fichero)
		if m.Direccion == DireccionSubida {
			e.u64(uint64(m.Tamano))
		}
	})
}

func (m TransferResponse) Codigo() uint32 { return PeerTransferResponse }
func (m TransferResponse) Trama() []byte {
	return tramaU32(PeerTransferResponse, func(e *escritor) {
		e.u32(m.Token)
		e.booleano(m.Permitido)
		if m.Permitido {
			if m.Tamano >= 0 {
				e.u64(uint64(m.Tamano))
			}
			return
		}
		e.cadena(m.Motivo)
	})
}

func (m QueueUpload) Codigo() uint32 { return PeerQueueUpload }
func (m QueueUpload) Trama() []byte {
	return tramaU32(PeerQueueUpload, func(e *escritor) { e.cadena(m.Fichero) })
}

func (m PlaceInQueueResponse) Codigo() uint32 { return PeerPlaceInQueueResponse }
func (m PlaceInQueueResponse) Trama() []byte {
	return tramaU32(PeerPlaceInQueueResponse, func(e *escritor) {
		e.cadena(m.Fichero)
		e.u32(m.Puesto)
	})
}

func (m UploadFailed) Codigo() uint32 { return PeerUploadFailed }
func (m UploadFailed) Trama() []byte {
	return tramaU32(PeerUploadFailed, func(e *escritor) { e.cadena(m.Fichero) })
}

func (m UploadDenied) Codigo() uint32 { return PeerUploadDenied }
func (m UploadDenied) Trama() []byte {
	return tramaU32(PeerUploadDenied, func(e *escritor) {
		e.cadena(m.Fichero)
		e.cadena(m.Motivo)
	})
}

func (m PlaceInQueueRequest) Codigo() uint32 { return PeerPlaceInQueueRequest }
func (m PlaceInQueueRequest) Trama() []byte {
	return tramaU32(PeerPlaceInQueueRequest, func(e *escritor) { e.cadena(m.Fichero) })
}

// DecodificarPeer decodifica la carga de un mensaje de peer, inflando 9 y 37.
// Nunca entra en pánico; un código desconocido devuelve Ignorado sin error.
func DecodificarPeer(codigo uint32, carga []byte) (Mensaje, error) {
	plano := carga
	if codigoComprimido(codigo) {
		var err error
		plano, err = descomprimir(carga, codigo)
		if err != nil {
			return nil, err
		}
	}
	return decodificarPeerPlano(codigo, plano)
}

// decodificarPeerPlano decodifica una carga de peer ya descomprimida.
func decodificarPeerPlano(codigo uint32, carga []byte) (Mensaje, error) {
	l := nuevoLector(carga, codigo)
	switch codigo {
	case PeerFileSearchResponse:
		l.campo = "usuario"
		usuario, err := l.cadena()
		if err != nil {
			return nil, err
		}
		l.campo = "token"
		token, err := l.u32()
		if err != nil {
			return nil, err
		}
		l.campo = "ficheros"
		presupuesto := MaxElementos
		ficheros, err := listaConPresupuesto(l, &presupuesto, 21, leerFichero)
		if err != nil {
			return nil, err
		}
		l.campo = "slot libre"
		slot, err := l.booleano()
		if err != nil {
			return nil, err
		}
		l.campo = "velocidad"
		velocidad, err := l.u32()
		if err != nil {
			return nil, err
		}
		l.campo = "cola"
		cola, err := l.u32()
		if err != nil {
			return nil, err
		}
		if l.quedan() >= 4 { // campo desconocido, se descarta
			l.campo = "desconocido"
			if _, err := l.u32(); err != nil {
				return nil, err
			}
		}
		var privados []Fichero
		if l.quedan() >= 4 {
			l.campo = "privados"
			privados, err = listaConPresupuesto(l, &presupuesto, 21, leerFichero)
			if err != nil {
				return nil, err
			}
		}
		return FileSearchResponse{
			Usuario: usuario, Token: token, Ficheros: ficheros,
			SlotLibre: slot, Velocidad: velocidad, Cola: cola, Privados: privados,
		}, nil
	case PeerUserInfoRequest:
		return UserInfoRequest{}, nil
	case PeerUserInfoResponse:
		l.campo = "descripcion"
		descripcion, err := l.cadena()
		if err != nil {
			return nil, err
		}
		l.campo = "hay imagen"
		hayImagen, err := l.booleano()
		if err != nil {
			return nil, err
		}
		if hayImagen { // imagen, se descarta
			l.campo = "imagen"
			if _, err := l.cadenaCorta(maxImagen); err != nil {
				return nil, err
			}
		}
		l.campo = "total subidas"
		total, err := l.u32()
		if err != nil {
			return nil, err
		}
		l.campo = "cola"
		cola, err := l.u32()
		if err != nil {
			return nil, err
		}
		l.campo = "slots libres"
		slots, err := l.booleano()
		if err != nil {
			return nil, err
		}
		var permiso uint32
		if l.quedan() >= 4 {
			l.campo = "permiso"
			permiso, err = l.u32()
			if err != nil {
				return nil, err
			}
		}
		return UserInfoResponse{
			Descripcion: descripcion, TotalSubidas: total, Cola: cola,
			SlotsLibres: slots, Permiso: permiso,
		}, nil
	case PeerFolderContentsRequest:
		l.campo = "token"
		token, err := l.u32()
		if err != nil {
			return nil, err
		}
		l.campo = "carpeta"
		carpeta, err := l.cadena()
		if err != nil {
			return nil, err
		}
		return FolderContentsRequest{Token: token, Carpeta: carpeta}, nil
	case PeerFolderContentsResponse:
		l.campo = "token"
		token, err := l.u32()
		if err != nil {
			return nil, err
		}
		l.campo = "carpeta"
		carpeta, err := l.cadena()
		if err != nil {
			return nil, err
		}
		l.campo = "carpetas"
		presupuesto := MaxElementos
		carpetas, err := listaConPresupuesto(l, &presupuesto, 8, func(l *lector) (Carpeta, error) {
			return leerCarpeta(l, &presupuesto)
		})
		if err != nil {
			return nil, err
		}
		return FolderContentsResponse{Token: token, Carpeta: carpeta, Carpetas: carpetas}, nil
	case PeerTransferRequest:
		l.campo = "direccion"
		direccion, err := l.u32()
		if err != nil {
			return nil, err
		}
		l.campo = "token"
		token, err := l.u32()
		if err != nil {
			return nil, err
		}
		l.campo = "fichero"
		fichero, err := l.cadena()
		if err != nil {
			return nil, err
		}
		tamano := int64(-1)
		if direccion == DireccionSubida && l.quedan() >= 8 {
			l.campo = "tamano"
			v, err := l.u64()
			if err != nil {
				return nil, err
			}
			tamano = tamAInt64(v)
		}
		return TransferRequest{Direccion: direccion, Token: token, Fichero: fichero, Tamano: tamano}, nil
	case PeerTransferResponse:
		l.campo = "token"
		token, err := l.u32()
		if err != nil {
			return nil, err
		}
		l.campo = "permitido"
		permitido, err := l.booleano()
		if err != nil {
			return nil, err
		}
		respuesta := TransferResponse{Token: token, Permitido: permitido, Tamano: -1}
		if permitido {
			if l.quedan() >= 8 {
				l.campo = "tamano"
				v, err := l.u64()
				if err != nil {
					return nil, err
				}
				respuesta.Tamano = tamAInt64(v)
			}
		} else if l.quedan() >= 4 {
			l.campo = "motivo"
			respuesta.Motivo, err = l.cadena()
			if err != nil {
				return nil, err
			}
		}
		return respuesta, nil
	case PeerQueueUpload:
		l.campo = "fichero"
		fichero, err := l.cadena()
		if err != nil {
			return nil, err
		}
		return QueueUpload{Fichero: fichero}, nil
	case PeerPlaceInQueueResponse:
		l.campo = "fichero"
		fichero, err := l.cadena()
		if err != nil {
			return nil, err
		}
		l.campo = "puesto"
		puesto, err := l.u32()
		if err != nil {
			return nil, err
		}
		return PlaceInQueueResponse{Fichero: fichero, Puesto: puesto}, nil
	case PeerUploadFailed:
		l.campo = "fichero"
		fichero, err := l.cadena()
		if err != nil {
			return nil, err
		}
		return UploadFailed{Fichero: fichero}, nil
	case PeerUploadDenied:
		l.campo = "fichero"
		fichero, err := l.cadena()
		if err != nil {
			return nil, err
		}
		l.campo = "motivo"
		motivo, err := l.cadena()
		if err != nil {
			return nil, err
		}
		return UploadDenied{Fichero: fichero, Motivo: motivo}, nil
	case PeerPlaceInQueueRequest:
		l.campo = "fichero"
		fichero, err := l.cadena()
		if err != nil {
			return nil, err
		}
		return PlaceInQueueRequest{Fichero: fichero}, nil
	default:
		return Ignorado{Numero: codigo, Carga: carga}, nil
	}
}

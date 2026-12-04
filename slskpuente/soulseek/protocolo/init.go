package protocolo

// Códigos de mensaje de init y tipos de conexión.
const (
	InitPierceFireWall = 0
	InitPeerInit       = 1
	TipoPeer           = "P"
	TipoFichero        = "F"
	TipoDistribuida    = "D"
)

// tramaInit arma una trama con longitud u32 y código u8.
func tramaInit(codigo uint8, escribir func(*escritor)) []byte {
	e := nuevoEscritorTramaInit(codigo)
	escribir(e)
	return e.finalizar()
}

// PierceFireWall responde a una conexión indirecta.
type PierceFireWall struct{ Token uint32 }

func (m PierceFireWall) Codigo() uint32 { return InitPierceFireWall }
func (m PierceFireWall) Trama() []byte {
	return tramaInit(InitPierceFireWall, func(e *escritor) { e.u32(m.Token) })
}

// PeerInit abre una conexión directa anunciando usuario y tipo.
type PeerInit struct {
	Usuario string
	Tipo    string
	Token   uint32 // al leer: opcional (peers viejos lo omiten) -> 0
}

func (m PeerInit) Codigo() uint32 { return InitPeerInit }
func (m PeerInit) Trama() []byte {
	return tramaInit(InitPeerInit, func(e *escritor) {
		e.cadena(m.Usuario)
		e.cadena(m.Tipo)
		e.u32(m.Token)
	})
}

// DecodificarInit decodifica la carga de un mensaje de init. Nunca entra en
// pánico; un código desconocido devuelve Ignorado.
func DecodificarInit(codigo uint32, carga []byte) (Mensaje, error) {
	l := nuevoLector(carga, codigo)
	switch codigo {
	case InitPierceFireWall:
		l.campo = "token"
		token, err := l.u32()
		if err != nil {
			return nil, err
		}
		return PierceFireWall{Token: token}, nil
	case InitPeerInit:
		l.campo = "usuario"
		usuario, err := l.cadena()
		if err != nil {
			return nil, err
		}
		l.campo = "tipo"
		tipo, err := l.cadena()
		if err != nil {
			return nil, err
		}
		var token uint32
		if l.quedan() >= 4 { // peers viejos omiten el token
			l.campo = "token"
			token, err = l.u32()
			if err != nil {
				return nil, err
			}
		}
		return PeerInit{Usuario: usuario, Tipo: tipo, Token: token}, nil
	default:
		return Ignorado{Numero: codigo, Carga: carga}, nil
	}
}

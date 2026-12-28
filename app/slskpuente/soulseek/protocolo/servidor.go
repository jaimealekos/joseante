package protocolo

import (
	"crypto/md5"
	"encoding/binary"
	"encoding/hex"
	"net/netip"
)

// tramaU32 arma una trama con longitud u32 y código u32.
func tramaU32(codigo uint32, escribir func(*escritor)) []byte {
	e := nuevoEscritorTrama(codigo)
	escribir(e)
	return e.finalizar()
}

// Ignorado conserva un mensaje que joseante no interpreta, con su carga cruda.
type Ignorado struct {
	Numero uint32 // código del mensaje; Codigo() lo devuelve
	Carga  []byte
}

func (m Ignorado) Codigo() uint32 { return m.Numero }

// Trama escribe siempre una trama con código u32 (servidor y peer); no vale
// para el dialecto init, que usa código u8.
func (m Ignorado) Trama() []byte {
	return tramaU32(m.Numero, func(e *escritor) { e.bruto(m.Carga) })
}

// HashLogin es el MD5 en hexadecimal minúsculo de usuario+contraseña.
func HashLogin(usuario, contrasena string) string {
	suma := md5.Sum([]byte(usuario + contrasena))
	return hex.EncodeToString(suma[:])
}

// u32AIP convierte un u32 de protocolo (dirección en orden de red) a netip.Addr.
func u32AIP(v uint32) netip.Addr {
	var b [4]byte
	binary.BigEndian.PutUint32(b[:], v)
	return netip.AddrFrom4(b)
}

// ipAU32 es la inversa de u32AIP; una dirección no IPv4 da 0.
func ipAU32(a netip.Addr) uint32 {
	if !a.Is4() {
		return 0
	}
	b := a.As4()
	return binary.BigEndian.Uint32(b[:])
}

// Códigos de mensaje del servidor.
const (
	SrvLogin              = 1
	SrvSetWaitPort        = 2
	SrvGetPeerAddress     = 3
	SrvConnectToPeer      = 18
	SrvFileSearch         = 26
	SrvSetStatus          = 28
	SrvServerPing         = 32
	SrvSharedFoldersFiles = 35
	SrvRelogged           = 41
	SrvHaveNoParent       = 71
	SrvAcceptChildren     = 100
	SrvPossibleParents    = 102
	SrvBranchLevel        = 126
	SrvBranchRoot         = 127
	SrvCantConnectToPeer  = 1001
)

// --- Mensajes que envía joseante ---

// Login inicia sesión en el servidor.
type Login struct{ Usuario, Contrasena string }

func (m Login) Codigo() uint32 { return SrvLogin }
func (m Login) Trama() []byte {
	return tramaU32(SrvLogin, func(e *escritor) {
		e.cadena(m.Usuario)
		e.cadena(m.Contrasena)
		e.u32(VersionMayor)
		e.cadena(HashLogin(m.Usuario, m.Contrasena))
		e.u32(VersionMenor)
	})
}

// SetWaitPort anuncia el puerto de escucha.
type SetWaitPort struct{ Puerto uint32 }

func (m SetWaitPort) Codigo() uint32 { return SrvSetWaitPort }
func (m SetWaitPort) Trama() []byte {
	return tramaU32(SrvSetWaitPort, func(e *escritor) { e.u32(m.Puerto) })
}

// SetStatus cambia el estado: 1 ausente, 2 en línea.
type SetStatus struct{ Estado int32 }

func (m SetStatus) Codigo() uint32 { return SrvSetStatus }
func (m SetStatus) Trama() []byte {
	return tramaU32(SrvSetStatus, func(e *escritor) { e.i32(m.Estado) })
}

// SharedFoldersFiles anuncia carpetas y ficheros compartidos.
type SharedFoldersFiles struct{ Carpetas, Ficheros uint32 }

func (m SharedFoldersFiles) Codigo() uint32 { return SrvSharedFoldersFiles }
func (m SharedFoldersFiles) Trama() []byte {
	return tramaU32(SrvSharedFoldersFiles, func(e *escritor) {
		e.u32(m.Carpetas)
		e.u32(m.Ficheros)
	})
}

// HaveNoParent responde si no hay padre en la red distribuida.
type HaveNoParent struct{ SinPadre bool }

func (m HaveNoParent) Codigo() uint32 { return SrvHaveNoParent }
func (m HaveNoParent) Trama() []byte {
	return tramaU32(SrvHaveNoParent, func(e *escritor) { e.booleano(m.SinPadre) })
}

// BranchLevel anuncia el nivel en el árbol distribuido.
type BranchLevel struct{ Nivel uint32 }

func (m BranchLevel) Codigo() uint32 { return SrvBranchLevel }
func (m BranchLevel) Trama() []byte {
	return tramaU32(SrvBranchLevel, func(e *escritor) { e.u32(m.Nivel) })
}

// BranchRoot anuncia la raíz del árbol distribuido.
type BranchRoot struct{ Raiz string }

func (m BranchRoot) Codigo() uint32 { return SrvBranchRoot }
func (m BranchRoot) Trama() []byte {
	return tramaU32(SrvBranchRoot, func(e *escritor) { e.cadena(m.Raiz) })
}

// AcceptChildren acepta o rechaza hijos distribuidos.
type AcceptChildren struct{ Acepta bool }

func (m AcceptChildren) Codigo() uint32 { return SrvAcceptChildren }
func (m AcceptChildren) Trama() []byte {
	return tramaU32(SrvAcceptChildren, func(e *escritor) { e.booleano(m.Acepta) })
}

// ServerPing es el keepalive sin cuerpo.
type ServerPing struct{}

func (m ServerPing) Codigo() uint32 { return SrvServerPing }
func (m ServerPing) Trama() []byte  { return tramaU32(SrvServerPing, func(*escritor) {}) }

// GetPeerAddress pide la dirección de un usuario.
type GetPeerAddress struct{ Usuario string }

func (m GetPeerAddress) Codigo() uint32 { return SrvGetPeerAddress }
func (m GetPeerAddress) Trama() []byte {
	return tramaU32(SrvGetPeerAddress, func(e *escritor) { e.cadena(m.Usuario) })
}

// ConnectToPeer pide una conexión indirecta con un usuario.
type ConnectToPeer struct {
	Token   uint32
	Usuario string
	Tipo    string // TipoPeer | TipoFichero
}

func (m ConnectToPeer) Codigo() uint32 { return SrvConnectToPeer }
func (m ConnectToPeer) Trama() []byte {
	return tramaU32(SrvConnectToPeer, func(e *escritor) {
		e.u32(m.Token)
		e.cadena(m.Usuario)
		e.cadena(m.Tipo)
	})
}

// FileSearch lanza una búsqueda.
type FileSearch struct {
	Token    uint32
	Consulta string
}

func (m FileSearch) Codigo() uint32 { return SrvFileSearch }
func (m FileSearch) Trama() []byte {
	return tramaU32(SrvFileSearch, func(e *escritor) {
		e.u32(m.Token)
		e.cadena(m.Consulta)
	})
}

// CantConnectToPeer avisa de que no pudo conectarse con un peer.
type CantConnectToPeer struct {
	Token   uint32
	Usuario string
}

func (m CantConnectToPeer) Codigo() uint32 { return SrvCantConnectToPeer }
func (m CantConnectToPeer) Trama() []byte {
	return tramaU32(SrvCantConnectToPeer, func(e *escritor) {
		e.u32(m.Token)
		e.cadena(m.Usuario)
	})
}

// --- Mensajes que recibe joseante ---

// LoginRecibido es el resultado de un login.
type LoginRecibido struct {
	Ok      bool
	Saludo  string     // si Ok
	IP      netip.Addr // nuestra IP vista por el servidor, si Ok
	Motivo  string     // si !Ok
	Detalle string     // si !Ok y quedan >= 4 bytes
}

func (m LoginRecibido) Codigo() uint32 { return SrvLogin }
func (m LoginRecibido) Trama() []byte {
	return tramaU32(SrvLogin, func(e *escritor) {
		e.booleano(m.Ok)
		if m.Ok {
			e.cadena(m.Saludo)
			e.u32(ipAU32(m.IP))
			e.cadena("") // el hash no se conserva
			return
		}
		e.cadena(m.Motivo)
		if m.Detalle != "" {
			e.cadena(m.Detalle)
		}
	})
}

// GetPeerAddressRecibido es la respuesta a GetPeerAddress.
type GetPeerAddressRecibido struct {
	Usuario string
	IP      netip.Addr // 0.0.0.0 = usuario desconectado
	Puerto  uint32     // 0 = usuario desconectado
}

func (m GetPeerAddressRecibido) Codigo() uint32 { return SrvGetPeerAddress }
func (m GetPeerAddressRecibido) Trama() []byte {
	return tramaU32(SrvGetPeerAddress, func(e *escritor) {
		e.cadena(m.Usuario)
		e.u32(ipAU32(m.IP))
		e.u32(m.Puerto)
	})
}

// ConnectToPeerRecibido es la petición de conexión indirecta del servidor.
type ConnectToPeerRecibido struct {
	Usuario      string
	Tipo         string // "P", "F" o "D"
	IP           netip.Addr
	Puerto       uint32
	Token        uint32
	Privilegiado bool
}

func (m ConnectToPeerRecibido) Codigo() uint32 { return SrvConnectToPeer }
func (m ConnectToPeerRecibido) Trama() []byte {
	return tramaU32(SrvConnectToPeer, func(e *escritor) {
		e.cadena(m.Usuario)
		e.cadena(m.Tipo)
		e.u32(ipAU32(m.IP))
		e.u32(m.Puerto)
		e.u32(m.Token)
		e.booleano(m.Privilegiado)
	})
}

// CantConnectToPeerRecibido confirma que una conexión indirecta falló.
type CantConnectToPeerRecibido struct{ Token uint32 }

func (m CantConnectToPeerRecibido) Codigo() uint32 { return SrvCantConnectToPeer }
func (m CantConnectToPeerRecibido) Trama() []byte {
	return tramaU32(SrvCantConnectToPeer, func(e *escritor) { e.u32(m.Token) })
}

// Relogged avisa de que la cuenta se abrió en otro cliente.
type Relogged struct{}

func (m Relogged) Codigo() uint32 { return SrvRelogged }
func (m Relogged) Trama() []byte  { return tramaU32(SrvRelogged, func(*escritor) {}) }

// PossibleParents son los padres distribuidos candidatos; solo interesa cuántos.
type PossibleParents struct{ Cantidad int }

func (m PossibleParents) Codigo() uint32 { return SrvPossibleParents }
func (m PossibleParents) Trama() []byte {
	return tramaU32(SrvPossibleParents, func(e *escritor) {
		e.u32(uint32(m.Cantidad))
		for i := 0; i < m.Cantidad; i++ {
			e.cadena("")
			e.u32(0)
			e.u32(0)
		}
	})
}

// DecodificarServidor decodifica la carga de un mensaje de servidor. Nunca
// entra en pánico; un código desconocido devuelve Ignorado sin error.
func DecodificarServidor(codigo uint32, carga []byte) (Mensaje, error) {
	l := nuevoLector(carga, codigo)
	switch codigo {
	case SrvLogin:
		l.campo = "ok"
		ok, err := l.booleano()
		if err != nil {
			return nil, err
		}
		if ok {
			l.campo = "saludo"
			saludo, err := l.cadena()
			if err != nil {
				return nil, err
			}
			l.campo = "ip"
			ip, err := l.u32()
			if err != nil {
				return nil, err
			}
			l.campo = "hash"
			if _, err := l.cadena(); err != nil { // hash, se descarta
				return nil, err
			}
			l.campo = "supporter"
			if l.quedan() >= 1 {
				if _, err := l.booleano(); err != nil { // supporter, se descarta
					return nil, err
				}
			}
			return LoginRecibido{Ok: true, Saludo: saludo, IP: u32AIP(ip)}, nil
		}
		l.campo = "motivo"
		motivo, err := l.cadena()
		if err != nil {
			return nil, err
		}
		var detalle string
		if l.quedan() >= 4 {
			l.campo = "detalle"
			detalle, err = l.cadena()
			if err != nil {
				return nil, err
			}
		}
		return LoginRecibido{Motivo: motivo, Detalle: detalle}, nil
	case SrvGetPeerAddress:
		l.campo = "usuario"
		usuario, err := l.cadena()
		if err != nil {
			return nil, err
		}
		l.campo = "ip"
		ip, err := l.u32()
		if err != nil {
			return nil, err
		}
		l.campo = "puerto"
		puerto, err := l.u32()
		if err != nil {
			return nil, err
		}
		if l.quedan() >= 4 { // ofuscación, se descarta
			l.campo = "ofuscacion"
			if _, err := l.u32(); err != nil {
				return nil, err
			}
		}
		if l.quedan() >= 2 { // puerto ofuscado, se descarta
			l.campo = "puerto ofuscado"
			if _, err := l.u16(); err != nil {
				return nil, err
			}
		}
		return GetPeerAddressRecibido{Usuario: usuario, IP: u32AIP(ip), Puerto: puerto}, nil
	case SrvConnectToPeer:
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
		l.campo = "ip"
		ip, err := l.u32()
		if err != nil {
			return nil, err
		}
		l.campo = "puerto"
		puerto, err := l.u32()
		if err != nil {
			return nil, err
		}
		l.campo = "token"
		token, err := l.u32()
		if err != nil {
			return nil, err
		}
		l.campo = "privilegiado"
		priv, err := l.booleano()
		if err != nil {
			return nil, err
		}
		if l.quedan() >= 4 {
			l.campo = "ofuscacion"
			if _, err := l.u32(); err != nil {
				return nil, err
			}
		}
		if l.quedan() >= 4 {
			l.campo = "puerto ofuscado"
			if _, err := l.u32(); err != nil {
				return nil, err
			}
		}
		return ConnectToPeerRecibido{
			Usuario: usuario, Tipo: tipo, IP: u32AIP(ip),
			Puerto: puerto, Token: token, Privilegiado: priv,
		}, nil
	case SrvCantConnectToPeer:
		l.campo = "token"
		token, err := l.u32()
		if err != nil {
			return nil, err
		}
		return CantConnectToPeerRecibido{Token: token}, nil
	case SrvRelogged:
		return Relogged{}, nil
	case SrvPossibleParents:
		l.campo = "padres"
		padres, err := lista(l, 12, func(l *lector) (struct{}, error) {
			l.campo = "usuario"
			if _, err := l.cadena(); err != nil {
				return struct{}{}, err
			}
			l.campo = "ip"
			if _, err := l.u32(); err != nil {
				return struct{}{}, err
			}
			l.campo = "puerto"
			if _, err := l.u32(); err != nil {
				return struct{}{}, err
			}
			return struct{}{}, nil
		})
		if err != nil {
			return nil, err
		}
		return PossibleParents{Cantidad: len(padres)}, nil
	default:
		return Ignorado{Numero: codigo, Carga: carga}, nil
	}
}

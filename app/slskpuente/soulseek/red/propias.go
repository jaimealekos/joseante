package red

import "joseante/slskpuente/soulseek/protocolo"

// atenderPropia contesta por la misma conexión P lo que joseante resuelve solo,
// sin repartirlo a los suscriptores. Devuelve true si el mensaje era suyo.
func (r *Red) atenderPropia(c *conexion, m protocolo.Mensaje) bool {
	switch v := m.(type) {
	case protocolo.QueueUpload:
		c.responder(protocolo.UploadDenied{Fichero: v.Fichero, Motivo: protocolo.MotivoFileNotShared})
		return true
	case protocolo.TransferRequest:
		if v.Direccion != protocolo.DireccionBajada {
			return false // una subida nuestra: la atiende slsk-descargas
		}
		c.responder(protocolo.TransferResponse{
			Token: v.Token, Permitido: false, Tamano: -1, Motivo: protocolo.MotivoFileNotShared,
		})
		return true
	case protocolo.PlaceInQueueRequest:
		return true // no subimos: no hay nada que contestar
	case protocolo.UserInfoRequest:
		c.responder(protocolo.UserInfoResponse{})
		return true
	}
	return false
}

// responder envía y, si falla, cierra la conexión.
func (c *conexion) responder(m protocolo.Mensaje) {
	if err := c.enviar(m); err != nil {
		c.cerrar()
	}
}

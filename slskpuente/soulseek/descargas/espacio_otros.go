//go:build !windows

package descargas

import (
	"fmt"
	"syscall"
)

// EspacioLibre da los bytes disponibles en el volumen de una carpeta existente.
func EspacioLibre(ruta string) (uint64, error) {
	var st syscall.Statfs_t
	if err := syscall.Statfs(ruta, &st); err != nil {
		return 0, fmt.Errorf("statfs de %s: %w", ruta, err)
	}
	return uint64(st.Bavail) * uint64(st.Bsize), nil
}

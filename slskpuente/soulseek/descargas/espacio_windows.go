package descargas

import (
	"fmt"
	"syscall"
	"unsafe"
)

var procEspacioLibre = syscall.NewLazyDLL("kernel32.dll").NewProc("GetDiskFreeSpaceExW")

// EspacioLibre da los bytes disponibles en el volumen de una carpeta existente.
func EspacioLibre(ruta string) (uint64, error) {
	puntero, err := syscall.UTF16PtrFromString(ruta)
	if err != nil {
		return 0, fmt.Errorf("ruta no válida %q: %w", ruta, err)
	}
	var libre uint64
	ok, _, errno := procEspacioLibre.Call(uintptr(unsafe.Pointer(puntero)), uintptr(unsafe.Pointer(&libre)), 0, 0)
	if ok == 0 {
		return 0, fmt.Errorf("GetDiskFreeSpaceExW de %s: %w", ruta, errno)
	}
	return libre, nil
}

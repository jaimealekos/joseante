# deploy.ps1
# Pasa las pruebas, compila el puente de Soulseek y joseante, prueba el exe y copia los dos ejecutables.
# De assets/ui solo se empaqueta lo que usa la vista: nunca prototipo.*, cover-demo* ni capturas.
#
# Uso:
#   powershell -File deploy.ps1
#   powershell -File deploy.ps1 -Destino "D:\otra\ruta"
#
# Parámetros:
#   -Destino  Carpeta donde se copian joseante.exe y joseante-slsk.exe.
#             Por defecto, la ruta escrita en destino.local (junto a este script, sin
#             versionar). Sin ninguna de las dos, compila y no copia.
#
# Se puede invocar desde cualquier carpeta: el script se coloca en la suya.
# Tras el despliegue, la primera vez ejecuta <Destino>\joseante.exe --register.

[CmdletBinding()]
param(
    [string]$Destino = ''
)

$ErrorActionPreference = 'Stop'

# Trabaja desde la carpeta del script, sin importar dónde se invoque.
Set-Location -LiteralPath $PSScriptRoot

$ficheroDestino = Join-Path -Path $PSScriptRoot -ChildPath 'destino.local'
if (-not $Destino -and (Test-Path -LiteralPath $ficheroDestino)) {
    $Destino = (Get-Content -LiteralPath $ficheroDestino -Raw).Trim()
}

Write-Host 'Actualizando la página del ladrón (web/ladron)...'
python web/ladron/actualizar.py
if ($LASTEXITCODE -ne 0) {
    Write-Error "No se pudo actualizar web/ladron (código $LASTEXITCODE)." -ErrorAction Continue
    exit 1
}

Write-Host 'Ejecutando pruebas...'
python -m pytest -q
if ($LASTEXITCODE -ne 0) {
    Write-Error "Las pruebas han fallado (código $LASTEXITCODE); no se compila." -ErrorAction Continue
    exit 1
}

Write-Host 'Probando y compilando el puente de Soulseek...'
go -C slskpuente test ./...
if ($LASTEXITCODE -ne 0) {
    Write-Error "Las pruebas del puente han fallado (código $LASTEXITCODE); no se compila." -ErrorAction Continue
    exit 1
}
go -C slskpuente build -trimpath -ldflags "-H=windowsgui" -o joseante-slsk.exe .
if ($LASTEXITCODE -ne 0) {
    Write-Error "No se pudo compilar el puente (código $LASTEXITCODE); hace falta Go." -ErrorAction Continue
    exit 1
}

Write-Host 'Compilando el ejecutable...'
pyinstaller --noconfirm --onefile --windowed --name joseante --icon assets/icono.ico --add-data "assets/icono.ico;assets" --add-data "assets/ui/index.html;assets/ui" --add-data "assets/ui/app.js;assets/ui" --add-data "assets/ui/app.css;assets/ui" --add-data "assets/ui/letrero.js;assets/ui" --add-data "assets/ui/ladron-personaje.js;assets/ui" --add-data "assets/ui/ladron-atrezo.js;assets/ui" --add-data "assets/ui/ladron-director.js;assets/ui" --add-data "assets/ui/ladron-escena.js;assets/ui" --add-data "assets/ui/ladron-decorado.js;assets/ui" --add-data "assets/ui/ladron-ambiente.js;assets/ui" --add-data "assets/ui/fonts;assets/ui/fonts" --hidden-import webview.platforms.edgechromium --hidden-import webview.platforms.winforms --exclude-module tkinter --collect-data ytmusicapi joseante/main.py
if ($LASTEXITCODE -ne 0) {
    Write-Error "PyInstaller ha fallado (código $LASTEXITCODE)." -ErrorAction Continue
    exit 1
}

$origen = Join-Path -Path $PSScriptRoot -ChildPath 'dist\joseante.exe'
if (-not (Test-Path -LiteralPath $origen -PathType Leaf)) {
    Write-Error "No se encontró el ejecutable compilado: $origen" -ErrorAction Continue
    exit 1
}

Write-Host 'Probando el ejecutable, con la ventana oculta...'
$env:JOSEANTE_EXE = $origen
python -m pytest -q tests/test_exe.py
$codigoExe = $LASTEXITCODE
Remove-Item Env:JOSEANTE_EXE
if ($codigoExe -ne 0) {
    Write-Error "El ejecutable no pasa su prueba (código $codigoExe); no se copia." -ErrorAction Continue
    exit 1
}

if (-not $Destino) {
    Write-Host "Compilado en $origen. Sin -Destino ni destino.local: no se copia."
    exit 0
}

if (-not (Test-Path -LiteralPath $Destino)) {
    New-Item -ItemType Directory -Path $Destino -Force | Out-Null
}

Write-Host "Copiando el ejecutable a $Destino..."
try {
    Copy-Item -LiteralPath $origen -Destination $Destino -Force
    Copy-Item -LiteralPath (Join-Path -Path $PSScriptRoot -ChildPath 'slskpuente\joseante-slsk.exe') -Destination $Destino -Force
} catch {
    Write-Error "No se pudieron copiar los ejecutables; cierra joseante y repite: $($_.Exception.Message)" -ErrorAction Continue
    exit 1
}

Write-Host "Listo: $(Join-Path -Path $Destino -ChildPath 'joseante.exe')"

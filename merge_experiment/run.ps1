$project = $PSScriptRoot
$python = Join-Path $project '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Create the project virtual environment (.venv) first.'
}
$config = Join-Path $project '.venv/pyvenv.cfg'
$baseLine = Get-Content -LiteralPath $config | Where-Object { $_ -match '^home\s*=' } | Select-Object -First 1
$base = ($baseLine -split '=', 2)[1].Trim()
$oldPath = $env:PATH
$oldPythonPath = $env:PYTHONPATH
$oldOpenBlas = $env:OPENBLAS_NUM_THREADS
$oldOmp = $env:OMP_NUM_THREADS
$oldMkl = $env:MKL_NUM_THREADS
$exitCode = 1
try {
    $env:PATH = "$(Join-Path $base 'Library/bin');$(Join-Path $base 'DLLs');$oldPath"
    $env:PYTHONPATH = Join-Path $project 'src'
    $env:OPENBLAS_NUM_THREADS = '1'
    $env:OMP_NUM_THREADS = '1'
    $env:MKL_NUM_THREADS = '1'
    & $python -X utf8 @args
    $exitCode = $LASTEXITCODE
}
finally {
    $env:PATH = $oldPath
    $env:PYTHONPATH = $oldPythonPath
    $env:OPENBLAS_NUM_THREADS = $oldOpenBlas
    $env:OMP_NUM_THREADS = $oldOmp
    $env:MKL_NUM_THREADS = $oldMkl
}
exit $exitCode

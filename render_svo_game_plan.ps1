$ErrorActionPreference='Stop'
$source=(Get-Item -LiteralPath 'output/基于社会价值取向博弈的高速公路匝道汇入控制方案.docx').FullName
$dir=(New-Item -ItemType Directory -Force 'svo-game-proof').FullName
$pdf=Join-Path $dir 'word-proof.pdf'
$word=New-Object -ComObject Word.Application
try {
    $word.Visible=$false
    $word.DisplayAlerts=0
    $doc=$word.Documents.Open($source,$false,$true,$false)
    try {
        $doc.Repaginate()
        $doc.ExportAsFixedFormat($pdf,17)
        Write-Output "Pages $($doc.ComputeStatistics(2)); equations $($doc.OMaths.Count); tables $($doc.Tables.Count); links $($doc.Hyperlinks.Count)"
    } finally { $doc.Close(0) }
} finally { $word.Quit(0) }
& pdftoppm -r 115 -png $pdf (Join-Path $dir 'page')
exit $LASTEXITCODE

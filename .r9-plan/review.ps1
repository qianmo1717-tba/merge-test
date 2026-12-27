$ErrorActionPreference='Stop'
$path=(Get-ChildItem -Path output -Filter '*.docx' | Sort-Object LastWriteTime -Descending | Select-Object -First 1).FullName
$proof=Join-Path $PSScriptRoot "review.pdf"
$word=New-Object -ComObject Word.Application
try {
    $word.Visible=$false
    $word.DisplayAlerts=0
    $doc=$word.Documents.Open($path,$false,$true,$false)
    try {
        $doc.Repaginate()
        $doc.ExportAsFixedFormat($proof,17)
        Write-Output "Pages $($doc.ComputeStatistics(2)) equations $($doc.OMaths.Count) tables $($doc.Tables.Count) links $($doc.Hyperlinks.Count)"
    } finally { $doc.Close(0) }
} finally { $word.Quit(0) }

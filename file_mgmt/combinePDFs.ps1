# Define the path to your PDFtk executable
$PDFtk = "C:\Program Files (x86)\PDFtk Server\bin\pdftk.exe"

# Get all PDFs, group them by folder, and merge each group
(Get-ChildItem -Path "F:\Student Newspapers Access\OCR\pdf" -Recurse -Filter *.pdf) | 
    Group-Object DirectoryName | 
    ForEach-Object {
        $outputFile = Join-Path $_.Name "$($_.Group[0].Directory.Name).pdf"
        # Never merge a combined PDF from an earlier run into itself
        if (Test-Path -LiteralPath $outputFile) {
            Write-Warning "Skipped, already exists (delete it to merge again): $outputFile"
            return
        }
        $pages = @($_.Group | Sort-Object Name | ForEach-Object { $_.FullName })
        & $PDFtk $pages CAT OUTPUT $outputFile
        if ($LASTEXITCODE -eq 0) { Write-Host "Created: $outputFile" }
        else { Write-Warning "PDFtk failed (exit code $LASTEXITCODE): $outputFile" }
    }

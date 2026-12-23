# Deepest folders first, so a folder holding only empty folders is removed too
Get-ChildItem -Path "F:\Student Newspapers Access\OCR\pdf" -Recurse -Directory -Force |
    Sort-Object { $_.FullName.Length } -Descending |
    Where-Object { @(Get-ChildItem -LiteralPath $_.FullName -Force).Count -eq 0 } |
    Remove-Item -Force

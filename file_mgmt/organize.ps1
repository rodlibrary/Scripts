$sourceDir = "F:\Student Newspapers Access\OCR\pdf"

# Get all files recursively
# (listed in full first, so files aren't found again after they're moved)
@(Get-ChildItem -Path $sourceDir -File -Recurse) | ForEach-Object {
    # Names too short to hold the prefix stay where they are
    if ($_.Name.Length -lt 18) {
        Write-Warning "Skipped (name shorter than 18 characters): $($_.FullName)"
        return
    }
    # Extract folder name (e.g., first 18 characters)
    $folderName = $_.Name.Substring(0, 18).TrimEnd()   # Windows folder names can't end in a space
    $targetPath = Join-Path -Path $sourceDir -ChildPath $folderName
    
    # Create directory if it doesn't exist
    if (-not (Test-Path -LiteralPath $targetPath)) {
        New-Item -Path $targetPath -ItemType Directory | Out-Null
    }
    
    # Move the file
    if ($_.DirectoryName -ne $targetPath) {
        Move-Item -LiteralPath $_.FullName -Destination $targetPath
    }
}

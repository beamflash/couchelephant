# Lists every program file under the given paths that carries no valid
# signature yet, relative to the repo root, one per line, for the signing
# action's catalog. Files a vendor already signed (python312.dll, the
# Windows runtime) keep their own signature.
param([string]$Out, [string[]]$Paths)
$ErrorActionPreference = "Stop"
$root = (Get-Location).Path
$files = foreach ($p in $Paths) {
    Get-ChildItem -Path $p -Recurse -File -Include *.exe, *.dll, *.pyd
}
$todo = $files | Where-Object { (Get-AuthenticodeSignature $_.FullName).Status -ne "Valid" }
$todo | ForEach-Object { [IO.Path]::GetRelativePath($root, $_.FullName) } | Set-Content -Encoding utf8 $Out
Write-Host "$($todo.Count) of $($files.Count) program files need our signature"
if ($todo.Count -eq 0) { throw "nothing to sign: the paths are wrong" }

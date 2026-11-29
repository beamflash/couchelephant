# Fails the build unless every program file under the given paths has a
# valid signature, and the installer and our own programs are signed by us.
param([string]$Signer, [string[]]$Paths)
$ErrorActionPreference = "Stop"
$bad = @()
$ours = 0
foreach ($p in $Paths) {
    foreach ($f in Get-ChildItem -Path $p -Recurse -File -Include *.exe, *.dll, *.pyd) {
        $s = Get-AuthenticodeSignature $f.FullName
        if ($s.Status -ne "Valid") { $bad += "$($s.Status): $($f.FullName)"; continue }
        if ($s.SignerCertificate.GetNameInfo('SimpleName', $false) -eq $Signer) {
            $ours++
            if (-not $s.TimeStamperCertificate) { $bad += "no timestamp: $($f.FullName)" }
        }
    }
}
# The files people run must carry our name, not only some valid name.
$mustBeOurs = @(Get-ChildItem dist/CouchElephant-Setup-*.exe) + @(
    "dist/couchelephant/couchelephant.exe", "dist/CouchElephantTray/CouchElephantTray.exe",
    "packaging/windows/WinSW-x64.exe")
foreach ($f in $mustBeOurs) {
    $s = Get-AuthenticodeSignature $f
    if ($s.Status -ne "Valid" -or $s.SignerCertificate.GetNameInfo('SimpleName', $false) -ne $Signer) {
        $bad += "not signed by ${Signer}: $f ($($s.Status))"
    }
}
if ($bad) { $bad | ForEach-Object { Write-Host $_ }; throw "$($bad.Count) program files are not properly signed" }
Write-Host "all program files signed; $ours carry $Signer's signature"

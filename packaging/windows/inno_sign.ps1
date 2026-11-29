# Inno Setup's sign tool: signs one file (the uninstaller, then the finished
# installer) with Azure Artifact Signing. The workflow's earlier signing step
# installed the ArtifactSigning module, and azure/login left the Azure CLI
# signed in, which is the only credential this uses.
param([string]$File)
$ErrorActionPreference = "Stop"
Import-Module ArtifactSigning
$params = @{
    Endpoint               = "https://wcus.codesigning.azure.net/"
    CodeSigningAccountName = "beamflash-signing"
    CertificateProfileName = "couchelephant"
    Files                  = $File
    FileDigest             = "SHA256"
    TimestampRfc3161       = "http://timestamp.acs.microsoft.com"
    TimestampDigest        = "SHA256"
    Description            = "CouchElephant"
    DescriptionUrl         = "https://couchelephant.app"
}
foreach ($c in "Environment", "WorkloadIdentity", "ManagedIdentity", "SharedTokenCache",
               "VisualStudio", "VisualStudioCode", "AzurePowerShell", "AzureDeveloperCli",
               "InteractiveBrowser") {
    $params["Exclude${c}Credential"] = $true
}
Invoke-ArtifactSigning @params
# Inno must stop if the file did not come back signed.
$s = Get-AuthenticodeSignature $File
if ($s.Status -ne "Valid") { Write-Error "not signed: $File ($($s.Status))"; exit 1 }

# Some Windows PowerShell hosts inherit a module path from PowerShell 7 and
# cannot load Get-FileHash. Keep SHA-256 verification available in those hosts.
if (-not (Get-Command Get-FileHash -ErrorAction SilentlyContinue)) {
    function Get-FileHash {
        param(
            [Parameter(Mandatory=$true)][string]$LiteralPath,
            [ValidateSet('SHA256')][string]$Algorithm = 'SHA256'
        )
        $fileStream = [System.IO.File]::OpenRead($LiteralPath)
        $hasher = [System.Security.Cryptography.SHA256]::Create()
        try {
            $digest = [System.BitConverter]::ToString($hasher.ComputeHash($fileStream)).Replace('-', '')
            [pscustomobject]@{ Algorithm = $Algorithm; Hash = $digest; Path = $LiteralPath }
        }
        finally {
            $hasher.Dispose()
            $fileStream.Dispose()
        }
    }
}

$ErrorActionPreference = 'Stop'

$configurationPath = Join-Path (Split-Path -Parent $PSScriptRoot) '.env'
if (Test-Path -LiteralPath $configurationPath) {
    Write-Output 'Using the existing local .env.'
    return
}

$settings = @(
    'DJANGO_SECRET_KEY=' + [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(48))
    'POSTGRES_PASSWORD=' + [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
    'POSTGRES_DB=kukkuz'
    'POSTGRES_USER=kukkuz'
    'STOREFRONT_PORT=3000'
    'ADMIN_PORT=3001'
    'API_PORT=8000'
)
try {
    $envStream = [IO.File]::Open($configurationPath, [IO.FileMode]::CreateNew)
    try {
        $envBytes = [Text.UTF8Encoding]::new($false).GetBytes(($settings -join "`n") + "`n")
        $envStream.Write($envBytes)
    } finally {
        $envStream.Dispose()
    }
} catch [IO.IOException] {
    if (!(Test-Path -LiteralPath $configurationPath -PathType Leaf)) {
        throw
    }
}
Write-Output 'Local .env is ready.'

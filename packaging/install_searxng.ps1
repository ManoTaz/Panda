# Instalação opcional em ambiente Python separado. Execute com PowerShell 7.
$ErrorActionPreference = "Stop"
$base = Join-Path $env:LOCALAPPDATA 'Panda\SearXNG'
$repo = Join-Path $base 'searxng'
$python = Join-Path $base 'env\Scripts\python.exe'
$revision = 'd32e8c0b9d3457cb8fac222ab7696fe0dd1a7504'
if (Test-Path -LiteralPath $base) { throw "Já existe uma instalação em $base." }

function Assert-InstallStep {
    if ($LASTEXITCODE -ne 0) { throw "Falha na instalação do SearXNG ($LASTEXITCODE)." }
}

python -m venv "$base\env"
Assert-InstallStep
git init --quiet $repo
Assert-InstallStep
git -C $repo remote add origin https://github.com/searxng/searxng.git
Assert-InstallStep
git -C $repo fetch --depth 1 origin $revision
Assert-InstallStep
git -C $repo update-ref HEAD $revision
Assert-InstallStep
# Os modelos para servidores Linux contêm nomes incompatíveis com NTFS.
git -C $repo restore --source=$revision --worktree -- searx requirements.txt LICENSE
Assert-InstallStep
& $python -m pip install -r "$repo\requirements.txt" waitress==3.0.2
Assert-InstallStep

# O módulo Unix pwd é usado somente para diagnóstico de conexão do Valkey.
$file = Join-Path $repo 'searx\valkeydb.py'
$code = Get-Content -LiteralPath $file -Raw
$code = $code.Replace('import pwd','import getpass').Replace('_pw = pwd.getpwuid(os.getuid())','_pw = getpass.getuser()').Replace('_pw.pw_name, _pw.pw_uid','_pw, os.getpid()')
Set-Content -LiteralPath $file -Value $code -Encoding utf8
@'
use_default_settings:
  engines:
    keep_only: [duckduckgo, bing, brave, google, bing news, google news]
search:
  formats: [html, json]
server:
  bind_address: 127.0.0.1
  port: 18081
  limiter: false
  public_instance: false
outgoing:
  request_timeout: 5.0
'@ | Set-Content -Encoding utf8 "$base\settings.yml"
Write-Host "SearXNG instalado. A Panda inicia o serviço na primeira consulta."

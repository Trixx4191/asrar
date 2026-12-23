#Requires -Version 3.0
<#
.SYNOPSIS
    Downloads the AI models listed in models.json. START-HERE.cmd runs this for you.

.DESCRIPTION
    Before a download that takes many hours, this checks the things that usually go wrong on Windows:
    the destination drive (FAT32, BitLocker, OneDrive, Controlled Folder Access, free space), the proxy,
    the firewall, certificates and Python (it offers to install Python if needed). Then it runs
    downloader.py, which shows the plan, asks before starting, and does the downloading.

.EXAMPLE
    START-HERE.cmd
.EXAMPLE
    START-HERE.cmd -Dest E:\AI-Models
.EXAMPLE
    START-HERE.cmd -DryRun
.EXAMPLE
    START-HERE.cmd -Proxy http://proxy.example.com:8080
#>
[CmdletBinding()]
param(
    [string]$Dest = '',
    [string]$ModelsFile = '',
    [string]$Proxy = '',
    [string]$HfEndpoint = '',
    [int]$Parallel = 4,
    [switch]$NoVerify,
    [switch]$Recheck,
    [switch]$DryRun,
    [switch]$Yes,
    [switch]$SkipToken
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # Windows PowerShell 5.1 downloads are very slow with the progress bar
$global:LASTEXITCODE = 0
$TestMode = ($env:MODEL_KIT_TEST -eq '1')  # lets the script run off Windows for testing
if ($TestMode) { Set-StrictMode -Version 2.0 }
$OnWindows = ([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT)

$KitDir = $PSScriptRoot
if (-not $KitDir) { $KitDir = Split-Path -Parent $MyInvocation.MyCommand.Definition }
$Downloader = Join-Path $KitDir 'downloader.py'
if (-not $ModelsFile) { $ModelsFile = Join-Path $KitDir 'models.json' }
if ($Parallel -lt 1) { $Parallel = 1 }
if ($Parallel -gt 8) { $Parallel = 8 }
$PythonVersionToInstall = '3.12.10'

$script:SetupLog = New-Object System.Collections.Generic.List[string]
$script:LogFile = $null
$script:TokenSet = $false
$script:WebProxyArgs = @{}
$script:WebProxy = $null

# ------------------------------------------------------------------------------------------------------------
# Output and logging
# ------------------------------------------------------------------------------------------------------------

function Write-Log([string]$Text) {
    $line = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $Text
    if ($script:LogFile) {
        try { [IO.File]::AppendAllText($script:LogFile, $line + [Environment]::NewLine) } catch { }
    } else {
        $script:SetupLog.Add($line)
    }
}
function Say([string]$Text) { Write-Host $Text; Write-Log $Text }
function Info([string]$Text) { Write-Host ('  ' + $Text); Write-Log ('  ' + $Text) }
function Warn([string]$Text) { Write-Host ('  ! ' + $Text) -ForegroundColor Yellow; Write-Log ('  WARNING: ' + $Text) }
function Fail([string]$Text) { Write-Host ''; Write-Host ('ERROR: ' + $Text) -ForegroundColor Red; Write-Log ('ERROR: ' + $Text) }
function Step([string]$Text) { Write-Host ''; Write-Host $Text -ForegroundColor Cyan; Write-Log ('== ' + $Text) }

function Start-SetupLog([string]$Folder) {
    try {
        $logDir = Join-Path $Folder '_logs'
        New-Item -ItemType Directory -Path $logDir -Force | Out-Null
        $script:LogFile = Join-Path $logDir ('setup-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
        [IO.File]::WriteAllLines($script:LogFile, $script:SetupLog.ToArray())
    } catch {
        $script:LogFile = $null
    }
}

function Exit-Kit([int]$Code) {
    if ($script:TokenSet) { Remove-Item -Path Env:HF_TOKEN -ErrorAction SilentlyContinue }
    Write-Log ('exit code ' + $Code)
    exit $Code
}

# ------------------------------------------------------------------------------------------------------------
# Small helpers
# ------------------------------------------------------------------------------------------------------------

function Format-Size([double]$Bytes) {
    if ($Bytes -ge 1e12) { return ('{0:N2} TB' -f ($Bytes / 1e12)) }
    if ($Bytes -ge 1e9) { return ('{0:N0} GB' -f ($Bytes / 1e9)) }
    return ('{0:N0} MB' -f ($Bytes / 1e6))
}

function Hide-Password([string]$Url) { return ($Url -replace '//[^/@]+@', '//***@') }

function Get-ErrorText($ErrorRecord) {
    # "Exception calling WriteAllText with 2 argument(s): ..." -> just the reason.
    $ex = $ErrorRecord.Exception
    while (($ex -is [Management.Automation.MethodInvocationException]) -and $ex.InnerException) { $ex = $ex.InnerException }
    return $ex.Message
}

function Get-ProxyAddress([Uri]$Uri) {
    # scheme://host:port, without any user name or password in it
    return ($Uri.Scheme + '://' + $Uri.Host + ':' + $Uri.Port)
}

function Resolve-FullPath([string]$Path) {
    return $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)
}

function Protect-PathArg([string]$Path) {
    # "E:\" passed to a program becomes E:" because \" means a quote; "E:\." means the same folder.
    if ($Path.EndsWith('\')) { return ($Path + '.') }
    return $Path
}

function Test-Inside([string]$Child, [string]$Parent) {
    if (-not $Parent) { return $false }
    $p = $Parent.TrimEnd('\', '/')
    if (-not $p) { return $false }
    $inside = ($Child -ieq $p) -or $Child.StartsWith($p + '\', [StringComparison]::OrdinalIgnoreCase)
    return $inside
}

function Invoke-Native([string]$Exe, [string[]]$Arguments) {
    # Runs a program quietly and returns @{ Code = exit code; Out = its output }. Never throws.
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $global:LASTEXITCODE = 0
        $out = & $Exe @Arguments 2>&1 | ForEach-Object { [string]$_ }
        return @{ Code = $LASTEXITCODE; Out = (($out | Out-String).Trim()) }
    } catch {
        return @{ Code = -1; Out = [string]$_ }
    } finally {
        $ErrorActionPreference = $old
    }
}

# ------------------------------------------------------------------------------------------------------------
# Destination folder
# ------------------------------------------------------------------------------------------------------------

function Get-DriveInfoSafe([string]$Root) {
    try { return (New-Object IO.DriveInfo($Root)) } catch { return $null }
}

function Select-Destination {
    if ($Dest) { return (Resolve-FullPath $Dest.Trim().Trim('"')) }
    if (-not $OnWindows) { Fail 'Say where the models should go with -Dest <folder>.'; return $null }
    $sysRoot = [IO.Path]::GetPathRoot($env:SystemRoot)
    $kitRoot = [IO.Path]::GetPathRoot($KitDir)
    $drives = @([IO.DriveInfo]::GetDrives() | Where-Object {
        (($_.DriveType -eq 'Fixed') -or ($_.DriveType -eq 'Removable')) -and $_.IsReady })
    if (($kitRoot -match '^[A-Za-z]:\\$') -and ($kitRoot -ine $sysRoot)) {
        $kitDrive = $drives | Where-Object { $_.Name -ieq $kitRoot } | Select-Object -First 1
        if ($kitDrive) {
            $default = Join-Path $kitRoot 'AI-Models'
            Info ('The kit is on drive {0} ({1} free), so the models go into {2}' -f $kitRoot, (Format-Size $kitDrive.AvailableFreeSpace), $default)
            Info 'To use a different folder, run:  START-HERE.cmd -Dest X:\SomeFolder'
            return $default
        }
    }
    if ($drives.Count -eq 0) { Fail 'No usable drive was found.'; return $null }
    $best = $drives | Where-Object { $_.Name -ine $sysRoot } | Sort-Object AvailableFreeSpace -Descending | Select-Object -First 1
    if (-not $best) { $best = $drives | Sort-Object AvailableFreeSpace -Descending | Select-Object -First 1 }
    Say ''
    Say 'Where should the models go? Drives on this PC:'
    for ($i = 0; $i -lt $drives.Count; $i++) {
        $d = $drives[$i]
        $label = $d.VolumeLabel
        if (-not $label) { $label = 'no name' }
        $note = ''
        if ($d.Name -ieq $sysRoot) { $note = '   <- Windows is on this one' }
        Say ('  {0}. {1}  {2} free of {3}  ({4}, {5}){6}' -f ($i + 1), $d.Name, (Format-Size $d.AvailableFreeSpace),
            (Format-Size $d.TotalSize), $label, $d.DriveFormat, $note)
    }
    $defaultPath = Join-Path $best.Name 'AI-Models'
    $answer = Read-Host ('Type a number or a folder path, then press Enter (just Enter = {0})' -f $defaultPath)
    if ($null -eq $answer) { $answer = '' }
    $answer = $answer.Trim().Trim('"').Trim()
    Write-Log ('answer: ' + $answer)
    if (-not $answer) { return $defaultPath }
    if ($answer -match '^\d+$') {
        $n = [int]$answer
        if (($n -ge 1) -and ($n -le $drives.Count)) { return (Join-Path $drives[$n - 1].Name 'AI-Models') }
        Fail ("There's no drive number " + $n + '.')
        return $null
    }
    if ($answer -match '^[A-Za-z]:?\\?$') { return ($answer.Substring(0, 1).ToUpper() + ':\AI-Models') }
    return (Resolve-FullPath $answer)
}

function Test-ControlledFolder([string]$Full) {
    # Windows Security's ransomware protection blocks unknown programs (like python.exe) from writing to
    # Documents, Desktop, Pictures and similar folders, even though PowerShell itself is allowed.
    try {
        $pref = Get-MpPreference -ErrorAction Stop
        if ($pref.EnableControlledFolderAccess -ne 1) { return $false }
    } catch {
        return $false
    }
    $protected = @()
    foreach ($name in @('MyDocuments', 'MyPictures', 'MyVideos', 'MyMusic', 'Desktop', 'Favorites')) {
        try { $protected += [Environment]::GetFolderPath($name) } catch { }
    }
    try { $protected += @($pref.ControlledFolderAccessProtectedFolders) } catch { }
    foreach ($p in $protected) {
        if ($p -and (Test-Inside $Full $p)) { return $true }
    }
    return $false
}

function Test-Destination([string]$Full) {
    if ($OnWindows) {
        $sysRoot = [IO.Path]::GetPathRoot($env:SystemRoot)
        $root = [IO.Path]::GetPathRoot($Full)
        if ($Full.StartsWith('\\')) {
            Warn 'That is a network folder. Downloading to a network share is slower and stops if the connection drops.'
        } else {
            $drive = Get-DriveInfoSafe $root
            if (-not $drive) { Fail ("There's no drive " + $root); return $false }
            if (-not $drive.IsReady) {
                Fail ('Drive ' + $root + " isn't ready. Is it plugged in? If it's locked with BitLocker, unlock it in File Explorer, then run this again.")
                return $false
            }
            $fs = $drive.DriveFormat
            if ($fs -match '^FAT(12|16|32)?$') {
                Fail ('Drive ' + $root + ' is formatted as ' + $fs + ", which can't hold files over 4 GB, and almost every model file is bigger." +
                    [Environment]::NewLine + '       To fix it: copy off anything you want to keep, then in File Explorer right-click the drive > Format >' +
                    [Environment]::NewLine + '       File system: NTFS > Start. Formatting erases everything on the drive.')
                return $false
            }
            if ($fs -eq 'exFAT') { Warn ('Drive ' + $root + ' uses exFAT. That works, but NTFS copes better with power cuts and pulled cables.') }
            if ($drive.DriveType -eq 'Network') { Warn 'That is a network drive. It is slower and the download stops if the connection drops.' }
            if ($root -ieq $sysRoot) { Warn ('That is the Windows drive (' + $root + '). The models need hundreds of GB, so a separate drive is usually better.') }
            if ($drive.AvailableFreeSpace -lt 50e9) { Warn ('Only ' + (Format-Size $drive.AvailableFreeSpace) + ' is free on ' + $root + '.') }
        }
        foreach ($oneDrive in @($env:OneDrive, $env:OneDriveConsumer, $env:OneDriveCommercial)) {
            if (Test-Inside $Full $oneDrive) {
                Fail "That folder is inside OneDrive, which would try to upload hundreds of GB. Pick a folder outside OneDrive, like E:\AI-Models."
                return $false
            }
        }
        if (Test-ControlledFolder $Full) {
            Fail ("Windows Security's ransomware protection (Controlled folder access) guards that folder and would block Python from saving there." +
                [Environment]::NewLine + '       Pick a folder outside Documents, Desktop, Pictures, Videos and Music, like E:\AI-Models.' +
                [Environment]::NewLine + '       (Or allow python.exe in Windows Security > Virus & threat protection > Ransomware protection > Allow an app.)')
            return $false
        }
        if ($Full.Length -gt 120) { Warn 'That path is long. A short one like E:\AI-Models avoids trouble with other tools later.' }
    }
    try {
        New-Item -ItemType Directory -Path $Full -Force | Out-Null
    } catch {
        Fail ("Can't create the folder " + $Full + ': ' + (Get-ErrorText $_))
        return $false
    }
    $probe = Join-Path $Full ('.write-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    try {
        [IO.File]::WriteAllText($probe, 'ok')
        Remove-Item -LiteralPath $probe -Force
    } catch {
        Fail ("Can't save files in " + $Full + ': ' + (Get-ErrorText $_) +
            [Environment]::NewLine + '       If this is a USB drive, your PC may block writing to drives without BitLocker (a company policy). Try another drive.')
        return $false
    }
    return $true
}

# ------------------------------------------------------------------------------------------------------------
# Network: proxy, firewall, certificates
# ------------------------------------------------------------------------------------------------------------

function Get-SystemProxy([string]$Url) {
    # The proxy Windows itself would use for this address, including automatic (PAC script) setups.
    try {
        $uri = New-Object Uri($Url)
        $found = [Net.WebRequest]::GetSystemWebProxy().GetProxy($uri)
        if ($found -and ($found.Authority -ne $uri.Authority)) { return (Get-ProxyAddress $found) }
    } catch { }
    return $null
}

function Set-Proxy([string]$Endpoint) {
    $url = $null
    $source = ''
    if ($Proxy) { $url = $Proxy.Trim(); $source = 'the -Proxy option' }
    elseif ($env:HTTPS_PROXY) { $url = $env:HTTPS_PROXY; $source = 'HTTPS_PROXY' }
    elseif ($env:HTTP_PROXY) { $url = $env:HTTP_PROXY; $source = 'HTTP_PROXY' }
    elseif ($OnWindows) {
        $url = Get-SystemProxy ($Endpoint + '/')
        if ($url) { $source = 'the Windows proxy settings' }
    }
    if (-not $url) { Info 'Proxy: none'; return }
    if ($url -notmatch '^[A-Za-z][A-Za-z0-9+.-]*://') { $url = 'http://' + $url }
    try {
        $uri = New-Object Uri($url)
    } catch {
        Warn ("The proxy address " + (Hide-Password $url) + " isn't valid, so it's ignored.")
        return
    }
    $env:HTTPS_PROXY = $url
    $env:HTTP_PROXY = $url
    if (-not $env:NO_PROXY) { $env:NO_PROXY = 'localhost,127.0.0.1' }
    Info ('Proxy: {0} (from {1})' -f (Hide-Password $url), $source)
    $address = Get-ProxyAddress $uri
    $webProxy = New-Object Net.WebProxy($address)
    $script:WebProxyArgs = @{ Proxy = $address }
    if ($uri.UserInfo) {
        $pair = $uri.UserInfo -split ':', 2
        $user = [Uri]::UnescapeDataString($pair[0])
        $pass = ''
        if ($pair.Count -gt 1) { $pass = [Uri]::UnescapeDataString($pair[1]) }
        $webProxy.Credentials = New-Object Net.NetworkCredential($user, $pass)
        $secure = New-Object Security.SecureString
        foreach ($ch in $pass.ToCharArray()) { $secure.AppendChar($ch) }
        $script:WebProxyArgs['ProxyCredential'] = New-Object Management.Automation.PSCredential($user, $secure)
    } else {
        $webProxy.UseDefaultCredentials = $true
        $script:WebProxyArgs['ProxyUseDefaultCredentials'] = $true
    }
    $script:WebProxy = $webProxy
}

function Get-WebErrorText($ErrorRecord) {
    $ex = $ErrorRecord.Exception
    $web = $ex
    while ($web -and -not ($web -is [Net.WebException])) { $web = $web.InnerException }
    if ($web) {
        switch ([string]$web.Status) {
            'NameResolutionFailure' { return "can't look up the server's address (no internet, or DNS is blocked)" }
            'ProxyNameResolutionFailure' { return "can't find the proxy server" }
            'TrustFailure' { return "the secure connection couldn't be verified (is the PC's date and time right? A company network or antivirus may be inspecting HTTPS)" }
            'SecureChannelFailure' { return "a secure connection couldn't be set up (something on the network may be blocking it)" }
            'Timeout' { return 'no answer in 30 seconds (a firewall may be blocking it)' }
            'ConnectFailure' { return 'the connection was refused or blocked (firewall, VPN or proxy)' }
            'ProtocolError' {
                $code = 0
                try { $code = [int]$web.Response.StatusCode } catch { }
                if ($code -eq 407) { return 'the proxy needs a login: use -Proxy http://user:password@proxy:port' }
                return ('the server answered HTTP ' + $code)
            }
        }
    }
    return $ex.Message
}

function Get-FirstRepo {
    try {
        $json = [IO.File]::ReadAllText($ModelsFile) | ConvertFrom-Json
        foreach ($m in $json.models) {
            if (($m.enabled -eq $true) -and $m.repo) { return [string]$m.repo }
        }
    } catch { }
    return 'AtomicChat/Muse-Glimmer-1.5-30B-Uncensored-GGUF'
}

function Test-Network([string]$Endpoint) {
    # Uses Windows' own connection code, which also makes Windows fetch any root certificate it is missing.
    $repo = Get-FirstRepo
    $apiUrl = $Endpoint + '/api/models/' + $repo
    $info = $null
    try {
        $proxyArgs = $script:WebProxyArgs
        $response = Invoke-WebRequest -Uri $apiUrl -UseBasicParsing -TimeoutSec 30 -UserAgent 'model-download-kit' @proxyArgs
        $info = $response.Content | ConvertFrom-Json
        Info ('Hugging Face: OK (' + ([Uri]$Endpoint).Host + ')')
    } catch {
        Warn ("Can't reach " + $apiUrl + ': ' + (Get-WebErrorText $_))
        return $false
    }
    $file = $null
    try {
        $file = @($info.siblings | ForEach-Object { $_.rfilename } | Where-Object { ($_ -like '*.gguf') -or ($_ -like '*.safetensors') })[0]
    } catch { }
    if (-not $file) { return $true }
    $escaped = (($file -split '/') | ForEach-Object { [Uri]::EscapeDataString($_) }) -join '/'
    $url = $Endpoint + '/' + $repo + '/resolve/main/' + $escaped
    $reply = $null
    try {
        $request = [Net.WebRequest]::Create($url)
        $request.AddRange([long]0, [long]1023)
        $request.Timeout = 30000
        $request.ReadWriteTimeout = 30000
        $request.UserAgent = 'model-download-kit'
        if ($script:WebProxy) { $request.Proxy = $script:WebProxy }
        $reply = $request.GetResponse()
        Info ('Download servers: OK (' + $reply.ResponseUri.Host + ')')
        return $true
    } catch {
        Warn ("Can't reach the download servers: " + (Get-WebErrorText $_))
        return $false
    } finally {
        if ($reply) { $reply.Close() }
    }
}

# ------------------------------------------------------------------------------------------------------------
# Python
# ------------------------------------------------------------------------------------------------------------

# No spaces-sensitive quoting problems: the code has no double quotes.
$ProbeCode = "import sys,struct,ssl,hashlib,json;print('.'.join(map(str,sys.version_info[:3])),struct.calcsize('P')*8,sys.platform,sys.executable,sep='|')"

function Test-Python([string]$Exe, [string[]]$Pre) {
    if (-not $Pre) { $Pre = @() }
    $r = Invoke-Native $Exe ($Pre + @('-I', '-c', $ProbeCode))
    if ($r.Code -ne 0) { return $null }
    $line = @($r.Out -split "`r?`n" | Where-Object { $_ -match '^\d+\.\d+\.\d+\|' }) | Select-Object -Last 1
    if (-not $line) { return $null }
    $parts = $line.Split('|')
    if ($parts.Count -lt 4) { return $null }
    try { $version = [version]$parts[0] } catch { return $null }
    return New-Object PSObject -Property @{
        Exe = $parts[3].Trim(); Version = $version; Bits = [int]$parts[1]; Platform = $parts[2]
    }
}

function Find-Python {
    $tries = New-Object System.Collections.Generic.List[object]
    $launcher = Get-Command py -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($launcher) {
        $list = Invoke-Native $launcher.Path @('-0p')
        foreach ($m in [regex]::Matches($list.Out, '([A-Za-z]:\\[^\r\n]*?python[w]?\.exe)')) { $tries.Add(@($m.Groups[1].Value, @())) }
        $tries.Add(@($launcher.Path, @('-3')))
    }
    foreach ($name in @('python', 'python3')) {
        foreach ($c in @(Get-Command $name -CommandType Application -All -ErrorAction SilentlyContinue)) { $tries.Add(@($c.Path, @())) }
    }
    $patterns = @()
    if ($env:LOCALAPPDATA) { $patterns += (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python3*\python.exe') }
    if ($env:ProgramFiles) { $patterns += (Join-Path $env:ProgramFiles 'Python3*\python.exe') }
    if (${env:ProgramFiles(x86)}) { $patterns += (Join-Path ${env:ProgramFiles(x86)} 'Python3*\python.exe') }
    if ($OnWindows) { $patterns += 'C:\Python3*\python.exe' }
    if ($env:USERPROFILE) {
        foreach ($d in @('anaconda3', 'miniconda3', 'miniforge3')) { $patterns += (Join-Path $env:USERPROFILE ($d + '\python.exe')) }
    }
    foreach ($pattern in $patterns) {
        foreach ($f in @(Get-ChildItem -Path $pattern -ErrorAction SilentlyContinue)) { $tries.Add(@($f.FullName, @())) }
    }
    $seen = @{}
    $found = @()
    foreach ($t in $tries) {
        $p = Test-Python $t[0] $t[1]
        if (-not $p) { continue }
        if ($seen.ContainsKey($p.Exe)) { continue }
        $seen[$p.Exe] = $true
        Write-Log ('found Python ' + $p.Version + ' ' + $p.Bits + '-bit ' + $p.Platform + ' at ' + $p.Exe)
        if ($p.Version -lt [version]'3.8') { Info ('Skipping Python ' + $p.Version + ' (too old): ' + $p.Exe); continue }
        if ($OnWindows -and ($p.Platform -ne 'win32')) { Info ('Skipping ' + $p.Exe + ' (a ' + $p.Platform + ' build)'); continue }
        $found += $p
    }
    if ($found.Count -eq 0) { return $null }
    # Prefer 64-bit, then a normal install over the Microsoft Store one, then the newest.
    return ($found | Sort-Object -Property @{ Expression = { $_.Bits }; Descending = $true },
        @{ Expression = { $_.Exe -notlike '*\WindowsApps\*' }; Descending = $true },
        @{ Expression = { $_.Version }; Descending = $true } | Select-Object -First 1)
}

function Install-PythonWithWinget {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { return $false }
    Say ''
    $answer = Read-Host 'Try installing Python with winget instead? This accepts the winget and Python license terms. Type y and press Enter'
    if ([string]$answer -notmatch '^\s*(y|yes)\s*$') { return $false }
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & winget install --id Python.Python.3.12 --exact --scope user --silent --accept-package-agreements --accept-source-agreements --disable-interactivity
    $ok = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $old
    return $ok
}

function Install-Python {
    $arch = $env:PROCESSOR_ARCHITEW6432
    if (-not $arch) { $arch = $env:PROCESSOR_ARCHITECTURE }
    $suffix = ''
    if ($arch -eq 'AMD64') { $suffix = '-amd64' }
    if ($arch -eq 'ARM64') { $suffix = '-arm64' }
    $name = 'python-' + $PythonVersionToInstall + $suffix + '.exe'
    $url = 'https://www.python.org/ftp/python/' + $PythonVersionToInstall + '/' + $name
    Say ''
    Say "Python 3.8 or newer isn't installed, and the downloader needs it."
    Say 'This can download the official installer from python.org and install it for your user only (no admin needed):'
    Say ('    ' + $url + '   (about 25 MB)')
    $answer = Read-Host 'Download and install Python now? Type y and press Enter'
    if ([string]$answer -notmatch '^\s*(y|yes)\s*$') { return $false }
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ('model-kit-python-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $tmp -Force | Out-Null
    $file = Join-Path $tmp $name
    try {
        Info ('Downloading ' + $name + ' ...')
        $proxyArgs = $script:WebProxyArgs
        Invoke-WebRequest -Uri $url -OutFile $file -UseBasicParsing -TimeoutSec 900 -UserAgent 'model-download-kit' @proxyArgs
    } catch {
        Warn ("Couldn't download the installer: " + (Get-WebErrorText $_))
        return (Install-PythonWithWinget)
    }
    $signature = Get-AuthenticodeSignature -FilePath $file
    if (($signature.Status -ne 'Valid') -or ($signature.SignerCertificate.Subject -notmatch 'Python Software Foundation')) {
        Warn ("The installer's digital signature isn't valid (" + $signature.Status + "), so it won't be run.")
        Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue
        return $false
    }
    Info 'Installing Python (about a minute)...'
    $installLog = Join-Path $tmp 'python-install.log'
    $installArgs = @('/quiet', 'InstallAllUsers=0', 'PrependPath=0', 'Include_launcher=0', 'Include_test=0',
        'Include_doc=0', 'Include_tcltk=0', 'Shortcuts=0', 'AssociateFiles=0', '/log', ('"' + $installLog + '"'))
    $process = Start-Process -FilePath $file -ArgumentList $installArgs -Wait -PassThru
    if (($process.ExitCode -ne 0) -and ($process.ExitCode -ne 3010)) {
        Warn ('The Python installer stopped with code ' + $process.ExitCode + '. Its log is ' + $installLog)
        return (Install-PythonWithWinget)
    }
    Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue
    Info 'Python installed.'
    return $true
}

# ------------------------------------------------------------------------------------------------------------
# Hugging Face token (optional)
# ------------------------------------------------------------------------------------------------------------

function Get-SavedTokenPath {
    if ($env:HF_TOKEN_PATH) { return $env:HF_TOKEN_PATH }
    if ($env:HF_HOME) { return (Join-Path $env:HF_HOME 'token') }
    return [IO.Path]::Combine($HOME, '.cache', 'huggingface', 'token')
}

function Test-HfToken([string]$Token, [string]$Endpoint) {
    $proxyArgs = $script:WebProxyArgs
    try {
        Invoke-WebRequest -Uri ($Endpoint + '/api/whoami-v2') -Headers @{ Authorization = ('Bearer ' + $Token) } `
            -UseBasicParsing -TimeoutSec 30 -UserAgent 'model-download-kit' @proxyArgs | Out-Null
        return 'ok'
    } catch {
        $code = 0
        try { $code = [int]$_.Exception.Response.StatusCode } catch { }
        if ($code -eq 401) { return 'bad' }
        return 'unknown'
    }
}

function Read-Token([string]$Endpoint) {
    if ($env:HF_TOKEN -or $env:HUGGING_FACE_HUB_TOKEN) { Info 'Using the token in HF_TOKEN.'; return }
    if (Test-Path -LiteralPath (Get-SavedTokenPath)) { Info 'Using your saved Hugging Face login.'; return }
    if ($SkipToken -or $Yes) { Info 'No token (fine for these public models).'; return }
    if ($Endpoint -notmatch '^https://([a-z0-9-]+\.)?huggingface\.co$') { Info 'No token (it is never sent to mirrors).'; return }
    Say '  A free Hugging Face token raises your download limits. These models are public, so it works without one.'
    Say '  To make one: log in at https://huggingface.co/settings/tokens > Create new token > Read.'
    $secure = Read-Host '  Paste the token and press Enter (it stays hidden), or just press Enter to skip' -AsSecureString
    if (-not $secure -or $secure.Length -eq 0) { Info 'No token.'; return }
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim() }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    $check = Test-HfToken $plain $Endpoint
    if ($check -eq 'bad') { Warn "Hugging Face didn't accept that token, so the download runs without one."; return }
    $env:HF_TOKEN = $plain
    $script:TokenSet = $true
    if ($check -eq 'ok') { Info 'Token accepted. It is used for this run only and is not saved anywhere.' }
    else { Info "Couldn't check the token right now; it will be used anyway (and dropped if Hugging Face rejects it)." }
}

# ------------------------------------------------------------------------------------------------------------
# Main
# ------------------------------------------------------------------------------------------------------------

try { $Host.UI.RawUI.WindowTitle = 'AI model download kit' } catch { }
Say ''
Say '================================================'
Say '  AI model download kit'
Say '================================================'
Write-Log ('PowerShell ' + $PSVersionTable.PSVersion + ' on ' + [Environment]::OSVersion.VersionString + '; kit folder ' + $KitDir)

if (-not $OnWindows -and -not $TestMode) {
    Fail 'This script is for Windows. On Linux or macOS run:  python3 downloader.py --dest <folder> --models models.json'
    Exit-Kit 2
}
if ($ExecutionContext.SessionState.LanguageMode -ne 'FullLanguage') {
    Fail ('PowerShell is locked down on this PC (' + $ExecutionContext.SessionState.LanguageMode + ' mode), usually by company policy.' +
        [Environment]::NewLine + '       Install Python 3.8+ yourself, then run this in a Command Prompt:' +
        [Environment]::NewLine + '       python "' + $Downloader + '" --dest E:\AI-Models --models "' + $ModelsFile + '"')
    Exit-Kit 2
}
if (-not (Test-Path -LiteralPath $Downloader)) { Fail ("downloader.py is missing from " + $KitDir + '. Keep all the kit files together in one folder.'); Exit-Kit 2 }
if (-not (Test-Path -LiteralPath $ModelsFile)) { Fail ("Can't find the model list " + $ModelsFile); Exit-Kit 2 }
$ModelsFile = Resolve-FullPath $ModelsFile
try {
    # Windows PowerShell 5.1 on older .NET only offers old TLS versions by default; Hugging Face needs TLS 1.2+.
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch { }

Step '1. Download folder'
$destFull = Select-Destination
if (-not $destFull) { Exit-Kit 2 }
if (-not (Test-Destination $destFull)) { Exit-Kit 2 }
Start-SetupLog $destFull
Info ('Models will be saved in ' + $destFull)

Step '2. Internet connection'
$endpoint = 'https://huggingface.co'
if ($HfEndpoint) {
    $endpoint = $HfEndpoint.Trim().TrimEnd('/')
    if ($endpoint -notmatch '^https?://') { $endpoint = 'https://' + $endpoint }
    $env:HF_ENDPOINT = $endpoint
    Info ('Using the mirror ' + $endpoint)
} elseif ($env:HF_ENDPOINT) {
    $endpoint = $env:HF_ENDPOINT.TrimEnd('/')
    Info ('Using HF_ENDPOINT ' + $endpoint)
}
Set-Proxy $endpoint
if (-not (Test-Network $endpoint)) {
    Info 'Python will try anyway, and explains what to do if it cannot connect either.'
}

Step '3. Python'
$python = Find-Python
if ((-not $python) -and $OnWindows) {
    if (Install-Python) { $python = Find-Python }
}
if (-not $python) {
    Fail ('Python 3.8 or newer is needed. Install it from https://www.python.org/downloads/ (the default options are fine),' +
        [Environment]::NewLine + '       then run START-HERE.cmd again.')
    Exit-Kit 2
}
Info ('Using Python {0} ({1}-bit): {2}' -f $python.Version, $python.Bits, $python.Exe)

Step '4. Hugging Face token (optional)'
Read-Token $endpoint

if ($OnWindows) {
    try {
        $battery = @(Get-CimInstance -ClassName Win32_Battery -ErrorAction Stop)
        if ($battery.Count -gt 0) {
            if ($battery[0].BatteryStatus -eq 1) { Warn 'This laptop is running on battery. Plug in the charger: the download takes many hours.' }
            Info 'Windows will not go to sleep while the download runs, but closing the lid can still put it to sleep.'
        }
    } catch { }
}

Step '5. Downloading'
$argList = @('-I', '-X', 'utf8', $Downloader, '--dest', (Protect-PathArg $destFull), '--models', (Protect-PathArg $ModelsFile), '--parallel', [string]$Parallel)
if ($NoVerify) { $argList += '--no-verify' }
if ($Recheck) { $argList += '--recheck' }
if ($DryRun) { $argList += '--dry-run' }
if ($Yes) { $argList += '--yes' }
Write-Log ('running: "' + $python.Exe + '" ' + ($argList -join ' '))
$ErrorActionPreference = 'Continue'
$global:LASTEXITCODE = -1
& $python.Exe @argList
$rc = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
if ($null -eq $rc) { $rc = -1 }

Write-Host ''
switch ($rc) {
    0 { if ($DryRun) { Say 'Dry run finished. Run START-HERE.cmd without -DryRun to download.' } else { Say 'All done.' } }
    1 { Say 'Not everything finished (see above). Run START-HERE.cmd again to retry; finished files are kept.' }
    2 { Say 'Fix the problem described above, then run START-HERE.cmd again.' }
    3 { Say 'Not enough space. Free some up, or turn a model off in models.json (set "enabled": false), then run again.' }
    4 { Say 'Network problem (see the advice above). Downloads continue where they stopped when you run START-HERE.cmd again.' }
    5 { Say 'Hugging Face download limit reached. Wait a few hours, then run START-HERE.cmd again; nothing is lost.' }
    6 { Say 'The drive stopped responding. Reconnect it (try another USB port or cable), then run START-HERE.cmd again.' }
    130 { Say 'Stopped. Run START-HERE.cmd again whenever you like to continue where it left off.' }
    default { Say ('The downloader stopped unexpectedly (code ' + $rc + '). The log is in ' + (Join-Path $destFull '_logs')) }
}
Exit-Kit $rc

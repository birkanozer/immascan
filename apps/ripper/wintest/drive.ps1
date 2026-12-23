# Prints what Windows and its virtual DVD drive answer to the disc reader, first to this account (an administrator on a
# runner), then to a new ordinary user. Checks nothing: the output is for reading. Needs an administrator, and makes and
# removes a user, so only for a throwaway machine. Windows PowerShell 5.1.
#   drive.ps1 -Files FOLDER      with disc.iso, read_disc.exe and tests\ripper_core-*.exe
param([Parameter(Mandatory)][string]$Files)

# the runner's wrapper stops at the first error; here the next answer still counts
$ErrorActionPreference = 'Continue'
$work = 'C:\ripper'
$user = 'ripper-test'
New-Item -ItemType Directory -Force $work | Out-Null
Copy-Item "$Files\disc.iso", "$Files\read_disc.exe" $work
Copy-Item (Get-Item "$Files\tests\ripper_core-*.exe")[0] "$work\probe.exe"
# *S-1-5-32-545: Users, whatever the language of Windows
icacls $work /grant '*S-1-5-32-545:(OI)(CI)M' | Out-Null

$probe = 'probe.exe --ignored --nocapture --exact drive::windows::tests'

# Starts a command line, as $as if given; `Show` waits for it and prints what it said.
function Start-Line([string]$name, [string]$line, $as) {
    $file = "$work\$name"
    # a file, since another user's process gets that user's environment, not this one's
    Set-Content "$file.cmd" "@echo off`r`ncd /d $work`r`n($line) > `"$file.txt`" 2>&1`r`necho exit %errorlevel% >> `"$file.txt`"" -Encoding ascii
    $how = @{ FilePath = "$env:SystemRoot\System32\cmd.exe"; ArgumentList = "/d /c `"$file.cmd`""; PassThru = $true; WorkingDirectory = $work }
    if ($as) { $how.Credential = $as }
    Start-Process @how
}
function Show([string]$name, $process, [int]$seconds = 120) {
    Write-Output "::group::$name"
    if (-not $process) { Write-Output 'did not start' }
    elseif (-not $process.WaitForExit($seconds * 1000)) {
        Write-Output "still running after $seconds s"
        taskkill /f /t /pid $process.Id
    }
    Get-Content "$work\$name.txt" -ErrorAction SilentlyContinue
    Write-Output '::endgroup::'
}
function Mount-Disc {
    $image = Mount-DiskImage -ImagePath "$work\disc.iso" -PassThru
    foreach ($i in 1..20) {
        $letter = ($image | Get-Volume -ErrorAction SilentlyContinue).DriveLetter
        if ($letter) { return $letter }
        Start-Sleep -Milliseconds 500
    }
}
function Read-Disc([string]$name, $as) {
    Show $name (Start-Line $name "read_disc.exe \\.\${letter}: $work\$name" $as)
    $image = "$work\$name\image.bin"
    if (-not (Test-Path $image)) { Write-Output "$name - no image"; return }
    $same = (Get-FileHash $image).Hash -eq (Get-FileHash "$work\disc.iso").Hash
    Write-Output "$name - the image equals the disc: $same ($((Get-Item $image).Length) of $((Get-Item "$work\disc.iso").Length) bytes)"
}

Get-CimInstance Win32_CDROMDrive | Format-List Drive, Name, MediaLoaded, SCSIBus
$letter = Mount-Disc
Write-Output "mounted as ${letter}:"

$password = ConvertTo-SecureString ('aA1!' + [guid]::NewGuid()) -AsPlainText -Force
New-LocalUser $user -Password $password | Out-Null
Add-LocalGroupMember -SID 'S-1-5-32-545' -Member $user
$ordinary = New-Object pscredential ".\$user", $password

foreach ($who in @(@('admin', $null), @('user', $ordinary))) {
    $name, $as = $who
    Show "$name-groups" (Start-Line "$name-groups" 'whoami /groups /fo list' $as)
    Show "$name-probe" (Start-Line "$name-probe" "${probe}::probe" $as)
    Read-Disc "$name-read" $as
}

# one of the tests of the probe on the mounted drive, with its variables
function Start-Probe([string]$name, [string]$test, [string]$variables, $as) {
    $set = "PROBE_DRIVE=\\.\${letter}: $variables".Trim().Split(' ') | ForEach-Object { "set `"$_`"&& " }
    Start-Line $name "$(-join $set)${probe}::$test" $as
}
function Mount-Again {
    Dismount-DiskImage -ImagePath "$work\disc.iso" -ErrorAction SilentlyContinue | Out-Null
    $script:letter = Mount-Disc
    Write-Output "mounted as ${letter}:"
}

# may another program lock or eject the disc: nobody holds the drive, then the user's agent does, idle
Show 'alone-lock' (Start-Probe 'alone-lock' 'probe_lock' '')
Show 'alone-eject' (Start-Probe 'alone-eject' 'probe_lock' 'PROBE_EJECT=1')
Mount-Again
$holder = Start-Probe 'idle' 'probe_watch' 'PROBE_SECONDS=25 PROBE_PAUSE=500' $ordinary
Start-Sleep 4
Show 'idle-lock' (Start-Probe 'idle-lock' 'probe_lock' 'PROBE_SECONDS=3')
Show 'idle-eject' (Start-Probe 'idle-eject' 'probe_lock' 'PROBE_EJECT=1')
Start-Sleep 3
Mount-Again
Show 'idle' $holder

# another program has the drive locked: what does the user's agent see
$locker = Start-Probe 'locked' 'probe_lock' 'PROBE_SECONDS=8'
Start-Sleep 3
Show 'locked-probe' (Start-Probe 'locked-probe' 'probe' '' $ordinary)
Show 'locked' $locker

# the disc, here with its drive, goes away during a read, and comes back
$reader = Start-Probe 'reading' 'probe_watch' 'PROBE_SECONDS=15' $ordinary
Start-Sleep 5
Dismount-DiskImage -ImagePath "$work\disc.iso" | Out-Null
Start-Sleep 3
Mount-Again
Show 'reading' $reader

Dismount-DiskImage -ImagePath "$work\disc.iso" | Out-Null
Remove-LocalUser $user
exit 0

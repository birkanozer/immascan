# The disc reader against Windows' virtual DVD drive, as this account (an administrator on a runner) and as a new ordinary
# user: prints what the drive answers (the probe), then checks what the program rests on. Ends with 1 if a check failed. Needs
# an administrator, and makes and removes a user, so only for a throwaway machine. Windows PowerShell 5.1.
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

$script:failed = 0
function Check([string]$what, $ok) {
    if ($ok) { Write-Output "ok: $what"; return }
    Write-Output "::error::failed: $what"
    $script:failed++
}
function Said([string]$name, [string]$pattern) { Select-String -Quiet -Path "$work\$name.txt" -Pattern $pattern }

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
# Mounts it as the drive $letter, instead of what was there.
function Mount-Disc([string]$iso) {
    Get-ChildItem "$work\*.iso" | ForEach-Object { Dismount-DiskImage -ImagePath $_.FullName -ErrorAction SilentlyContinue | Out-Null }
    $image = Mount-DiskImage -ImagePath "$work\$iso" -PassThru
    foreach ($i in 1..20) {
        $script:letter = ($image | Get-Volume -ErrorAction SilentlyContinue).DriveLetter
        if ($script:letter) { break }
        Start-Sleep -Milliseconds 500
    }
    Write-Output "$iso is ${letter}:"
}
# one of the tests of the probe on the mounted drive, with its variables
function Start-Probe([string]$name, [string]$test, [string]$variables, $as) {
    $set = "PROBE_DRIVE=\\.\${letter}: $variables".Trim().Split(' ') | ForEach-Object { "set `"$_`"&& " }
    Start-Line $name "$(-join $set)${probe}::$test" $as
}

Get-CimInstance Win32_CDROMDrive | Format-List Drive, Name, MediaLoaded, SCSIBus
Mount-Disc 'disc.iso'

$password = ConvertTo-SecureString ('aA1!' + [guid]::NewGuid()) -AsPlainText -Force
New-LocalUser $user -Password $password | Out-Null
Add-LocalGroupMember -SID 'S-1-5-32-545' -Member $user
$ordinary = New-Object pscredential ".\$user", $password

foreach ($who in @(@('admin', $null), @('user', $ordinary))) {
    $name, $as = $who
    Show "$name-groups" (Start-Line "$name-groups" 'whoami /groups /fo list' $as)
    Show "$name-probe" (Start-Line "$name-probe" "${probe}::probe" $as)
    Show "$name-read" (Start-Line "$name-read" "read_disc.exe \\.\${letter}: $work\$name-read" $as)
    $image = Get-FileHash "$work\$name-read\image.bin" -ErrorAction SilentlyContinue
    Check "$name reads the disc" ($image.Hash -eq (Get-FileHash "$work\disc.iso").Hash)
    Check "$name finds the drive by itself" (Said "$name-read" '^drives \[DriveId')
}
# S-1-5-4: signed in at the computer itself; S-1-5-32-544: administrators
Check 'the user is an ordinary one' ((Said 'user-groups' 'S-1-5-4\s*$') -and -not (Said 'user-groups' 'S-1-5-32-544'))

# the user's agent has nothing to read: another program may lock and eject the disc
$idle = Start-Probe 'idle' 'probe_idle' 'PROBE_SECONDS=30' $ordinary
Start-Sleep 4
foreach ($i in 1..3) { # the agent asks the drive now and then, for a millisecond
    Show 'lock' (Start-Probe 'lock' 'probe_lock' 'PROBE_SECONDS=4')
    if (Said 'lock' 'lock: ok') { break }
}
Check 'a program can lock the drive while the agent is idle' (Said 'lock' '^lock: ok')
Start-Sleep 2
Show 'eject' (Start-Probe 'eject' 'probe_lock' 'PROBE_EJECT=1')
Check 'and eject the disc' (Said 'eject' '^eject: ok')
Start-Sleep 3
Mount-Disc 'disc.iso'
Show 'idle' $idle
$states = (Select-String -Path "$work\idle.txt" -Pattern ' ms: (state \w+|open: .*os error 5\b)').Matches | ForEach-Object { $_.Groups[1].Value -replace '^open.*', 'locked' }
Write-Output "the agent saw: $($states -join ', ')"
Check 'the agent sees the lock, waits for it, and sees the disc go and come' (($states -join ',') -match 'state Ready,.*locked,.*state Ready,.*state Empty,.*state Ready$')

# A disc that goes away during a read ends it, and marks no sector bad. It has to be large: this drive is fast.
Copy-Item "$work\disc.iso" "$work\large.iso"
$file = [IO.File]::OpenWrite("$work\large.iso"); $file.SetLength(4GB); $file.Close()
foreach ($how in 'ejected', 'dismounted') {
    Mount-Disc 'large.iso'
    $reader = Start-Line $how "read_disc.exe \\.\${letter}: $work\$how" $ordinary
    Start-Sleep 4
    if ($how -eq 'ejected') { Show 'eject' (Start-Probe 'eject' 'probe_lock' 'PROBE_EJECT=1') }
    else { Dismount-DiskImage -ImagePath "$work\large.iso" | Out-Null }
    Show $how $reader
    Check "$how during a read: the read ends" (Said $how '^outcome (NoMedium|Device)')
    $map = Get-Content "$work\$how\map.json" -ErrorAction SilentlyContinue
    Check "$how during a read: nothing is bad" ($map -match 'good' -and $map -match 'unread' -and $map -notmatch 'bad')
    Remove-Item -Recurse "$work\$how"
}

Get-ChildItem "$work\*.iso" | ForEach-Object { Dismount-DiskImage -ImagePath $_.FullName -ErrorAction SilentlyContinue | Out-Null }
Remove-LocalUser $user
exit [int]($script:failed -gt 0)

; The installer of the disc reader for Windows, for one user and without administrator rights. docker/Dockerfile.ripper
; (target `setup`) runs it: makensis -DVERSION=1.2.3 -DNUMBER=1.2.3.0 -DBUILT=FOLDER -DOUT=FILE windows.nsi
;
; Not signed yet. To sign it one day, in this order: immascan-ripper.exe before makensis runs, the uninstaller with
; !uninstfinalize 'COMMAND "%1"' and the finished file with !finalize 'COMMAND "%1"', both here.
Unicode true
Target amd64-unicode ; a 32-bit Windows, where the program cannot run, refuses it by itself
SetCompressor /SOLID zlib
RequestExecutionLevel user
ManifestDPIAware true
ManifestSupportedOS Win10
AllowSkipFiles off ; a file that cannot be written ends the installation, a silent one too

!include MUI2.nsh
!include LogicLib.nsh
!include Sections.nsh
!include WinVer.nsh

!define ID ImmaScanDiscReader ; also the class of the program's window and its Run value (desktop/src/windows.rs)
!define EXE immascan-ripper.exe
!define RUN "Software\Microsoft\Windows\CurrentVersion\Run"
!define APPS "Software\Microsoft\Windows\CurrentVersion\Uninstall\${ID}"

Name "$(Name)"
OutFile "${OUT}"
InstallDir "$LOCALAPPDATA\Programs\ImmaScan Disc Reader"
BrandingText "ImmaScan ${VERSION}"
AutoCloseWindow true ; the program shows its window then

!define MUI_ICON icon.ico
!define MUI_UNICON icon.ico
!define MUI_ABORTWARNING_CANCEL_DEFAULT
!define MUI_WELCOMEPAGE_TEXT "$(Welcome)"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_UNCONFIRMPAGE_TEXT_TOP "$(Remove)"
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
; Windows' own language chooses, the first one is for all others
!insertmacro MUI_LANGUAGE English
!insertmacro MUI_LANGUAGE Turkish

LangString Name ${LANG_ENGLISH} "ImmaScan disc reader"
LangString Name ${LANG_TURKISH} "ImmaScan disk okuyucu"
LangString Welcome ${LANG_ENGLISH} "This program reads CDs and DVDs in this computer's drive for ImmaScan.$\r$\n$\r$\nAfter the installation it asks for the address of ImmaScan and a pairing code. You get both in ImmaScan under Settings > Disc readers > Add a computer.$\r$\n$\r$\nIt then starts with the computer and shows an icon next to the clock. A disc that is being read goes on after an update."
LangString Welcome ${LANG_TURKISH} "Bu program, bu bilgisayarın sürücüsündeki CD ve DVD'leri ImmaScan için okur.$\r$\n$\r$\nKurulumdan sonra ImmaScan adresini ve bir eşleştirme kodu ister. İkisini de ImmaScan'de Ayarlar > Disk okuyucular > Bilgisayar ekle bölümünde bulursunuz.$\r$\n$\r$\nSonrasında bilgisayarla birlikte başlar ve saatin yanında bir simge gösterir. Okunmakta olan bir disk, güncellemeden sonra kaldığı yerden devam eder."
LangString Remove ${LANG_ENGLISH} "The program and its pairing with ImmaScan are removed from this computer. What it has already read stays in ImmaScan. The computer also stays in the list there: remove it under Settings > Disc readers."
LangString Remove ${LANG_TURKISH} "Program ve ImmaScan ile eşleştirmesi bu bilgisayardan kaldırılır. Şimdiye kadar okudukları ImmaScan'de kalır. Bilgisayar oradaki listede de kalır; Ayarlar > Disk okuyucular bölümünden kaldırın."
LangString Waiting ${LANG_ENGLISH} "Waiting for the disc reader to end. On a damaged disc this can take a minute."
LangString Waiting ${LANG_TURKISH} "Disk okuyucunun kapanması bekleniyor. Hasarlı bir diskte bu bir dakika sürebilir."
LangString Running ${LANG_ENGLISH} "The disc reader is still running. Quit it from its icon next to the clock, or close the window it was started in. If there is neither, wait until the drive is quiet. Then try again."
LangString Running ${LANG_TURKISH} "Disk okuyucu hâlâ çalışıyor. Saatin yanındaki simgesinden çıkış yapın ya da başlatıldığı pencereyi kapatın. İkisi de yoksa sürücü durana kadar bekleyin. Sonra yeniden deneyin."
LangString TooOld ${LANG_ENGLISH} "The disc reader needs Windows 10 or later."
LangString TooOld ${LANG_TURKISH} "Disk okuyucu için Windows 10 ya da daha yenisi gerekir."

VIProductVersion "${NUMBER}"
VIAddVersionKey /LANG=0 ProductName "ImmaScan disc reader"
VIAddVersionKey /LANG=0 FileDescription "ImmaScan disc reader, setup"
VIAddVersionKey /LANG=0 FileVersion "${VERSION}"
VIAddVersionKey /LANG=0 ProductVersion "${VERSION}"
VIAddVersionKey /LANG=0 LegalCopyright "PolyForm Noncommercial 1.0.0"

; Asks the program to end and waits until its file is free. The server keeps what was to be read, so the next start goes on.
; Windows ends a program only when its drive has answered: 70 s, more than the 60 s of a command (TIMEOUT_MS in core/src/drive/mmc.rs).
!macro Close un
Function ${un}Close
  StrCpy $3 0 ; did a program with a window run?
  DetailPrint "$(Waiting)"
  again:
  ${For} $1 1 280
    FindWindow $0 ${ID}
    ${If} $0 P<> 0
      StrCpy $3 1
      SendMessage $0 ${WM_CLOSE} 0 0 /TIMEOUT=1000
      IntOp $1 $1 + 4 ; as long as the message may take
    ${Else}
      ${IfNot} ${FileExists} "$INSTDIR\${EXE}"
        Return
      ${EndIf}
      ClearErrors
      FileOpen $2 "$INSTDIR\${EXE}" a ; refused while it runs
      ${IfNot} ${Errors}
        FileClose $2
        Return
      ${EndIf}
    ${EndIf}
    Sleep 250
  ${Next}
  MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(Running)" /SD IDCANCEL IDRETRY again
  ${If} $3 = 1
    Exec '"$INSTDIR\${EXE}"' ; waits for the one that ends, and takes its place
  ${EndIf}
  Abort
FunctionEnd
!macroend
!insertmacro Close ""
!insertmacro Close un.

Function .onInit
  ${IfNot} ${AtLeastWin10}
    MessageBox MB_ICONSTOP "$(TooOld)" /SD IDOK
    Abort
  ${EndIf}
FunctionEnd

Section Main Main
  Call Close
  SetOutPath $INSTDIR
  File "${BUILT}\${EXE}"
  File /oname=LICENSE.txt "${BUILT}\LICENSE.md"
  File "${BUILT}\THIRD-PARTY-LICENSES.txt"
  File "${BUILT}\RUST-LIBRARY-LICENSES.html"
  WriteUninstaller "$INSTDIR\uninstall.exe"
  CreateShortcut "$SMPROGRAMS\ImmaScan Disc Reader.lnk" "$INSTDIR\${EXE}"

  ; the first time only: whoever switched it off in the program's menu keeps it off
  ReadRegStr $0 HKCU "${APPS}" UninstallString
  ${If} $0 == ""
    WriteRegStr HKCU "${RUN}" ${ID} '"$INSTDIR\${EXE}"'
  ${EndIf}

  SectionGetSize ${Main} $0
  WriteRegStr HKCU "${APPS}" DisplayName "$(Name)"
  WriteRegStr HKCU "${APPS}" DisplayVersion "${VERSION}"
  WriteRegStr HKCU "${APPS}" DisplayIcon "$INSTDIR\${EXE}"
  WriteRegStr HKCU "${APPS}" Publisher "ImmaScan"
  WriteRegStr HKCU "${APPS}" URLInfoAbout "https://github.com/birkanozer/immascan"
  WriteRegStr HKCU "${APPS}" InstallLocation "$INSTDIR"
  WriteRegStr HKCU "${APPS}" UninstallString '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${APPS}" QuietUninstallString '"$INSTDIR\uninstall.exe" /S'
  WriteRegDWORD HKCU "${APPS}" EstimatedSize $0
  WriteRegDWORD HKCU "${APPS}" NoModify 1
  WriteRegDWORD HKCU "${APPS}" NoRepair 1
SectionEnd

Function .onInstSuccess
  Exec '"$INSTDIR\${EXE}"'
FunctionEnd

Section Uninstall
  Call un.Close
  Delete "$INSTDIR\${EXE}"
  Delete "$INSTDIR\LICENSE.txt"
  Delete "$INSTDIR\THIRD-PARTY-LICENSES.txt"
  Delete "$INSTDIR\RUST-LIBRARY-LICENSES.html"
  Delete "$INSTDIR\uninstall.exe"
  SetOutPath $TEMP ; a folder in use cannot go
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\ImmaScan Disc Reader.lnk"
  DeleteRegValue HKCU "${RUN}" ${ID}
  ; where Windows keeps that someone switched the start off; left behind, it would hold for the next installation too
  DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run" ${ID}
  DeleteRegKey HKCU "${APPS}"
  RMDir /r "$LOCALAPPDATA\immascan-ripper" ; the key and the log
SectionEnd

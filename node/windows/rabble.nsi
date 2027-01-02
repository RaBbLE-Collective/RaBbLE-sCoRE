; rabble.nsi: the Windows installer for the local RaBbLE app. Built with NSIS (zlib licence):
;   makensis /DSTAGE=<folder> /DART=<folder> /DOUTFILE=<exe> rabble.nsi
; STAGE holds python\, RaBbLE-sCoRE\ and RaBbLE-Grimoire\, as node/windows/stage.py lays them out. Installs for this user only, no admin.
; ART is RaBbLE-Aether/themes/windows-installer: the pictures NeBuLA draws and the colours from the palette.

Unicode true
!include "MUI2.nsh"
!include "${ART}\colours.nsh"
!define MUI_WELCOMEFINISHPAGE_BITMAP "${ART}\welcome.bmp"
!define MUI_UNWELCOMEFINISHPAGE_BITMAP "${ART}\welcome.bmp"
!define MUI_HEADERIMAGE
!define MUI_HEADERIMAGE_RIGHT
!define MUI_HEADERIMAGE_BITMAP "${ART}\header.bmp"
!define MUI_HEADERIMAGE_UNBITMAP "${ART}\header.bmp"

Name "RaBbLE"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\Programs\RaBbLE"
RequestExecutionLevel user

!define MUI_FINISHPAGE_RUN "$INSTDIR\RaBbLE-sCoRE\node\windows\start.cmd"
!define MUI_FINISHPAGE_RUN_TEXT "Start RaBbLE now (the first start downloads about 9 GB)"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\RaBbLE"

Section "Install"
    SetOutPath "$INSTDIR"
    File /r "${STAGE}\*.*"
    WriteUninstaller "$INSTDIR\uninstall.exe"

    ; shortcuts start in the .cmd's own folder
    SetOutPath "$INSTDIR\RaBbLE-sCoRE\node\windows"
    CreateDirectory "$SMPROGRAMS\RaBbLE"
    CreateShortcut "$SMPROGRAMS\RaBbLE\RaBbLE.lnk" "$OUTDIR\start.cmd"
    CreateShortcut "$DESKTOP\RaBbLE.lnk" "$OUTDIR\start.cmd"

    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "RaBbLE"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
    WriteRegStr HKCU "${UNINSTALL_KEY}" "Publisher" "RaBbLE Collective"
SectionEnd

Section "Uninstall"
    ; only what this installer put there. Models and settings in %LOCALAPPDATA%\RaBbLE stay,
    ; so a reinstall does not download them again.
    RMDir /r "$INSTDIR\python"
    RMDir /r "$INSTDIR\RaBbLE-sCoRE"
    RMDir /r "$INSTDIR\RaBbLE-Grimoire"
    Delete "$INSTDIR\uninstall.exe"
    RMDir "$INSTDIR"
    Delete "$DESKTOP\RaBbLE.lnk"
    RMDir /r "$SMPROGRAMS\RaBbLE"
    DeleteRegKey HKCU "${UNINSTALL_KEY}"
SectionEnd

; rabble.nsi: the Windows installer for `rabble` on local models. Built with NSIS (zlib licence):
;   makensis /DSTAGE=<folder> /DOUTFILE=<exe> rabble.nsi
; STAGE holds RaBbLE-sCoRE\ and RaBbLE-Grimoire\ side by side, as the code expects them
; (.github/workflows/windows-installer.yml lays it out). Installs for this user only, no admin.

Unicode true
!include "MUI2.nsh"

Name "RaBbLE"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\Programs\RaBbLE"
RequestExecutionLevel user

!define MUI_FINISHPAGE_RUN "$INSTDIR\RaBbLE-sCoRE\node\windows\setup.cmd"
!define MUI_FINISHPAGE_RUN_TEXT "Set up now (downloads about 8 GB of models)"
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
    CreateShortcut "$SMPROGRAMS\RaBbLE\rabble.lnk" "$OUTDIR\start.cmd"
    CreateShortcut "$SMPROGRAMS\RaBbLE\rabble setup.lnk" "$OUTDIR\setup.cmd"
    CreateShortcut "$DESKTOP\rabble.lnk" "$OUTDIR\start.cmd"

    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "RaBbLE"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
    WriteRegStr HKCU "${UNINSTALL_KEY}" "Publisher" "RaBbLE Collective"
SectionEnd

Section "Uninstall"
    ; only what this installer put there. Models and settings in %LOCALAPPDATA%\RaBbLE\node stay,
    ; so a reinstall does not download them again.
    RMDir /r "$INSTDIR\RaBbLE-sCoRE"
    RMDir /r "$INSTDIR\RaBbLE-Grimoire"
    Delete "$INSTDIR\uninstall.exe"
    RMDir "$INSTDIR"
    Delete "$DESKTOP\rabble.lnk"
    RMDir /r "$SMPROGRAMS\RaBbLE"
    DeleteRegKey HKCU "${UNINSTALL_KEY}"
SectionEnd

; Per-user application binaries only. Never install, move, or delete a workspace.
#ifndef AppVersion
  #error AppVersion is required
#endif
#ifndef SourceDir
  #error SourceDir is required
#endif
#ifndef OutputDir
  #error OutputDir is required
#endif
#ifndef IconPath
  #error IconPath is required
#endif

[Setup]
AppId={{A655BD6E-1801-4F34-804E-33789B760A2D}
AppName=BIFROST VECTOR
AppVersion={#AppVersion}
AppPublisher=Spaz Industries
AppPublisherURL=https://github.com/Spaz-Industries/OVGME-Package-Builder
DefaultDirName={localappdata}\Programs\Spaz Industries\OVGME Package Builder
DefaultGroupName=BIFROST VECTOR
UsePreviousGroup=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
CloseApplications=no
RestartApplications=no
OutputDir={#OutputDir}
OutputBaseFilename=BIFROST-VECTOR-{#AppVersion}-win-x64-Setup
SetupIconFile={#IconPath}
UninstallDisplayIcon={app}\BIFROST-VECTOR.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

; Keep AppId and DefaultDirName for in-place upgrades. Remove obsolete entry points
; so upgraded users cannot accidentally start an incompatible older binary.
[InstallDelete]
Type: files; Name: "{app}\OVGME-Package-Builder.exe"
Type: files; Name: "{userprograms}\OVGME Package Builder\OVGME Package Builder.lnk"
Type: files; Name: "{autodesktop}\OVGME Package Builder.lnk"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Icons]
Name: "{group}\BIFROST VECTOR"; Filename: "{app}\BIFROST-VECTOR.exe"
Name: "{autodesktop}\BIFROST VECTOR"; Filename: "{app}\BIFROST-VECTOR.exe"; Tasks: desktopicon

; Do not automatically launch: existing Flask users can adopt their workspace first.
; Uninstall removes only installed application binaries and shortcuts.

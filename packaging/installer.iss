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
AppName=OVGME Package Builder
AppVersion={#AppVersion}
AppPublisher=Spaz Industries
AppPublisherURL=https://github.com/Spaz-Industries/OVGME-Package-Builder
DefaultDirName={localappdata}\Programs\Spaz Industries\OVGME Package Builder
DefaultGroupName=OVGME Package Builder
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
CloseApplications=no
RestartApplications=no
OutputDir={#OutputDir}
OutputBaseFilename=OVGME-Package-Builder-{#AppVersion}-win-x64-Setup
SetupIconFile={#IconPath}
UninstallDisplayIcon={app}\OVGME-Package-Builder.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Icons]
Name: "{group}\OVGME Package Builder"; Filename: "{app}\OVGME-Package-Builder.exe"
Name: "{autodesktop}\OVGME Package Builder"; Filename: "{app}\OVGME-Package-Builder.exe"; Tasks: desktopicon

; Do not automatically launch: existing Flask users can adopt their workspace first.
; Uninstall removes only installed application binaries and shortcuts.

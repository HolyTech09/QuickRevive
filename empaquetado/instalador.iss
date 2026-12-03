; Instalador de QuickRevive (antes «Recuperador») (Inno Setup 6).
;   "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" empaquetado\instalador.iss
; Necesita antes build\dist\QuickRevive (PyInstaller). Deja build\QuickRevive-1.0.0-instalador.exe

#define Nombre "QuickRevive"
#define Version "1.0.0"

[Setup]
AppId={{6F0C2A71-3B7E-4C55-9E0B-52D1A8C4F1E3}
AppName={#Nombre}
AppVersion={#Version}
AppPublisher={#Nombre}
VersionInfoDescription=Instalador de {#Nombre}
VersionInfoCompany={#Nombre}
AppVerName={#Nombre} {#Version}
DefaultDirName={autopf}\{#Nombre}
; antes se llamaba «Recuperador»: la carpeta nueva es la de QuickRevive, no la anterior
UsePreviousAppDir=no
UsePreviousGroup=no
DefaultGroupName={#Nombre}
DisableProgramGroupPage=yes
; Se instala solo para el usuario actual (sin pedir permisos); si se elige «para todos», los pide.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\build
OutputBaseFilename=QuickRevive-{#Version}-instalador
SetupIconFile=quickrevive.ico
UninstallDisplayIcon={app}\{#Nombre}.exe
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "escritorio"; Description: "Crear un acceso directo en el escritorio"; GroupDescription: "Accesos directos:"

[Files]
Source: "..\build\dist\QuickRevive\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; lo que dejó la versión anterior con el nombre «Recuperador» (solo programa y accesos; los
; ajustes viven en %APPDATA%\Recuperador y se conservan)
Type: filesandordirs; Name: "{autopf}\Recuperador"
Type: filesandordirs; Name: "{autoprograms}\Recuperador"
Type: files; Name: "{autodesktop}\Recuperador.lnk"

[Icons]
Name: "{group}\{#Nombre}"; Filename: "{app}\{#Nombre}.exe"
Name: "{autodesktop}\{#Nombre}"; Filename: "{app}\{#Nombre}.exe"; Tasks: escritorio

[Run]
Filename: "{app}\{#Nombre}.exe"; Description: "Abrir {#Nombre}"; Flags: nowait postinstall skipifsilent shellexec

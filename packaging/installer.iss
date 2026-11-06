; Instalador de Media Intelligence Studio (Inno Setup 6).
;   iscc /DMyAppVersion=0.5.0 packaging\installer.iss
; Instala para el usuario actual (sin permisos de administrador) en
; %LOCALAPPDATA%\Programs\Media Intelligence Studio. Los ajustes y trabajos
; viven fuera (%LOCALAPPDATA%\MediaIntelligenceStudio y la carpeta de trabajo):
; actualizar o desinstalar el programa no los borra.

#define MyAppName "Media Intelligence Studio"
#ifndef MyAppVersion
  #define MyAppVersion "0.0.0"
#endif
#define MyAppExe "MediaIntelligenceStudio.exe"

[Setup]
AppId={{6F0C2D9E-3B7A-4E51-9C4F-0A9B7D2E5C13}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=Albert Arellano
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename=MediaIntelligenceStudio-Setup-{#MyAppVersion}
SetupIconFile=..\src\mis\ui\assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExe}
UninstallDisplayName={#MyAppName}
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=force
RestartApplications=no
WizardStyle=modern
ShowLanguageDialog=no

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "desktopicon"; Description: "Crear un acceso directo en el Escritorio"; GroupDescription: "Accesos directos:"

[InstallDelete]
; Evita restos de versiones anteriores en las librerías (los datos del usuario no están aquí).
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\MediaIntelligenceStudio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Run]
; También tras una actualización silenciosa (/SILENT) desde la propia aplicación: vuelve a abrirla.
; Con /VERYSILENT (instalaciones desatendidas y pruebas automáticas) no se abre.
Filename: "{app}\{#MyAppExe}"; Description: "Abrir {#MyAppName}"; Flags: nowait postinstall; Check: not IsVerySilent

[Code]
function IsVerySilent: Boolean;
var
  i: Integer;
begin
  Result := False;
  for i := 1 to ParamCount do
    if CompareText(ParamStr(i), '/VERYSILENT') = 0 then
      Result := True;
end;

#define AppName "PIXORA"
#define AppVersion "0.3.0"
#define AppPublisher "PIXORA"
#define AppExeName "PIXORA.exe"
[Setup]
AppId={{A05A55A2-79E4-4F0D-8B62-DF0F6C7D75B1}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\PIXORA
DefaultGroupName=PIXORA
OutputDir=dist
OutputBaseFilename=PIXORA-Setup-{#AppVersion}
SetupIconFile=assets\pixora.ico
UninstallDisplayIcon={app}\{#AppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
[Languages]
Name: "turkish"; MessagesFile: "compiler:Languages\Turkish.isl"
[Tasks]
Name: "desktopicon"; Description: "Masa�st�ne k�sayol olu�tur"; GroupDescription: "Ek se�enekler:"; Flags: unchecked
[Files]
Source: "dist\PIXORA.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "dist\ffmpeg.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "dist\ffprobe.exe"; DestDir: "{app}"; Flags: ignoreversion
[Icons]
Name: "{autoprograms}\PIXORA"; Filename: "{app}\{#AppExeName}"
Name: "{autodesktop}\PIXORA"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon
[Run]
Filename: "{app}\{#AppExeName}"; Description: "PIXORA'y� ba�lat"; Flags: postinstall nowait skipifsilent

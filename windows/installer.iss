[Setup]
AppId=RadarVPN7
AppName=RADAR VPN
AppVersion=7.0
DefaultDirName={autopf}\RADAR VPN
DefaultGroupName=RADAR VPN
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
MinVersion=10.0
OutputBaseFilename=RadarSetup
OutputDir=..\dist
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\Radar.exe
[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"
[Files]
Source: "..\bundle\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs
[Icons]
Name: "{group}\RADAR VPN"; Filename: "{app}\Radar.exe"
Name: "{autodesktop}\RADAR VPN"; Filename: "{app}\Radar.exe"

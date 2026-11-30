[Setup]
AppId=PSD-Shelf
AppName=PSD Shelf
AppVersion={#ReleaseVersion}
DefaultDirName={localappdata}\Programs\PSD Shelf
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
SetupIconFile=AppIcon.ico
UninstallDisplayIcon={app}\PSD Shelf.exe
OutputBaseFilename=PSD-Shelf-{#ReleaseVersion}-windows-x86_64-setup

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\PSD Shelf"; Filename: "{app}\PSD Shelf.exe"

[Run]
Filename: "{app}\PSD Shelf.exe"; Description: "{cm:LaunchProgram,PSD Shelf}"; Flags: nowait postinstall skipifsilent

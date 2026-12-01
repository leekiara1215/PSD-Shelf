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

[Code]
const
  WebView2ClientKey = 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  WebView2Bootstrapper = 'MicrosoftEdgeWebview2Setup.exe';
  WebView2DownloadUrl = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703';

function HasWebView2Runtime: Boolean;
var
  Version: String;
  PackedVersion: Int64;
begin
  Result := RegQueryStringValue(HKLM32, WebView2ClientKey, 'pv', Version) and
    StrToVersion(Version, PackedVersion) and (PackedVersion > 0);
  if not Result then
    Result := RegQueryStringValue(HKCU, WebView2ClientKey, 'pv', Version) and
      StrToVersion(Version, PackedVersion) and (PackedVersion > 0);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  DownloadPage: TDownloadWizardPage;
  InstallPage: TOutputMarqueeProgressWizardPage;
  ExitCode: Integer;
begin
  Result := '';
  if HasWebView2Runtime then
  begin
    Log('WebView2 Runtime detected. Skipping its installation.');
    Exit;
  end;

  Log('WebView2 Runtime missing. Downloading the Microsoft bootstrapper.');
  DownloadPage := CreateDownloadPage('Downloading WebView2 Runtime',
    'PSD Shelf needs Microsoft Edge WebView2 Runtime.', nil);
  DownloadPage.ShowBaseNameInsteadOfUrl := True;
  DownloadPage.Clear;
  DownloadPage.Add(WebView2DownloadUrl, WebView2Bootstrapper, '');
  DownloadPage.Show;
  try
    try
      DownloadPage.Download;
    except
      Result := 'Could not download WebView2 Runtime. Check your internet connection and try again.' + #13#10 +
        GetExceptionMessage;
      Exit;
    end;
  finally
    DownloadPage.Hide;
  end;

  InstallPage := CreateOutputMarqueeProgressPage('Installing WebView2 Runtime',
    'Wait for the Microsoft installer to finish.');
  InstallPage.Show;
  try
    InstallPage.Animate;
    if not Exec(ExpandConstant('{tmp}\') + WebView2Bootstrapper, '/silent /install',
      ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, ExitCode) then
    begin
      Result := 'Could not start the WebView2 Runtime installer. ' + SysErrorMessage(ExitCode);
      Exit;
    end;
  finally
    InstallPage.Hide;
  end;

  Log(Format('WebView2 Runtime bootstrapper exited with code %d.', [ExitCode]));
  if (ExitCode = 3010) or (ExitCode = 1641) then
  begin
    NeedsRestart := True;
    Result := 'Restart Windows to finish installing WebView2 Runtime, then run PSD Shelf Setup again.';
  end
  else if not HasWebView2Runtime then
    Result := Format('WebView2 Runtime is unavailable after installation (code %d). ' +
      'Install Microsoft Edge WebView2 Runtime and run PSD Shelf Setup again.', [ExitCode])
  else
    Log('WebView2 Runtime verified after running the Microsoft bootstrapper.');
end;

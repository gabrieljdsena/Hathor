#define MyAppName "Hathor Web"
#define MyAppPublisher "Hathor"
#define MyAppURL "https://github.com/gabrieljdsena/Hathor"
#define MyAppExeName "Hathor.Api.exe"

#ifndef MyAppVersion
  #define MyAppVersion "0.0.0"
#endif
#ifndef PublishDir
  #define PublishDir "..\artifacts\web\hathor-web-0.0.0-win-x64"
#endif
#ifndef PostgresDir
  #define PostgresDir "payload\postgres"
#endif
#ifndef VCRedistDir
  #define VCRedistDir "payload\vcredist"
#endif

[Setup]
AppId={{2CEDBBA9-7751-452C-AAE0-DCEB15CFC8D7}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={autopf}\Hathor Web
DefaultGroupName=Hathor Web
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\artifacts\web
OutputBaseFilename=hathor-web-{#MyAppVersion}-win-x64-setup
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
SetupLogging=yes
UsePreviousAppDir=yes
CloseApplications=no
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked
Name: "lan"; Description: "Allow other devices on the LAN to connect"; GroupDescription: "Network:"; Flags: checkedonce
Name: "tools"; Description: "Download FFmpeg and yt-dlp now"; GroupDescription: "Media tools:"; Flags: checkedonce

[Files]
Source: "{#PublishDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "Install-HathorWeb.ps1"; DestDir: "{app}\installer"; Flags: ignoreversion
Source: "tools.json"; DestDir: "{app}\installer"; Flags: ignoreversion
Source: "THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "Install-HathorWeb.ps1"; DestDir: "{tmp}"; Flags: dontcopy
Source: "{#PostgresDir}\*"; DestDir: "{app}\postgres"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: IsLocalDatabase
Source: "{#VCRedistDir}\VC_redist.x64.exe"; DestDir: "{app}\installer"; Flags: ignoreversion; Check: IsLocalDatabase

[Icons]
Name: "{group}\Hathor Web"; Filename: "http://localhost:{code:GetPort}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\Hathor Web"; Filename: "http://localhost:{code:GetPort}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "http://localhost:{code:GetPort}"; Description: "Open Hathor Web"; Flags: shellexec nowait postinstall skipifsilent; Check: InstallSucceeded

[Code]
var
  PageServer: TInputQueryWizardPage;
  PageDatabase: TInputOptionWizardPage;
  PageExternal: TInputQueryWizardPage;
  PageAiDj: TInputQueryWizardPage;
  InstallFailed: Boolean;

function ParamValue(Name, Default: String): String;
begin
  Result := ExpandConstant('{param:' + Name + '|' + Default + '}');
end;

function ParamBool(Name: String; Default: Boolean): Boolean;
var
  Value: String;
begin
  Value := ParamValue(Name, '');
  if Value = '' then
    Result := Default
  else
    Result := (Value = '1') or (CompareText(Value, 'true') = 0) or (CompareText(Value, 'yes') = 0);
end;

function GetServiceName: String;
begin
  Result := ParamValue('SERVICE', '');
  if Result <> '' then
    Exit;
  if RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'ServiceName', Result) and (Result <> '') then
    Exit;
  Result := 'Hathor';
end;

function InstalledDatabaseIsLocal: Boolean;
var
  Mode: String;
begin
  Result := True;
  if RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'DatabaseMode', Mode) then
    Result := CompareText(Mode, 'Local') = 0;
end;

function IsLocalDatabase: Boolean;
begin
  Result := (PageDatabase = nil) or PageDatabase.Values[0];
end;

function GetPort(Param: String): String;
begin
  if PageServer = nil then
    Result := '5051'
  else
    Result := PageServer.Edits[0].Text;
end;

function GetDataRoot: String;
begin
  if PageServer = nil then
    Result := ExpandConstant('{commonappdata}\Hathor')
  else
    Result := PageServer.Edits[1].Text;
end;

function GetSongsPath: String;
begin
  if PageServer = nil then
    Result := ExpandConstant('{userappdata}\musicPlayer')
  else
    Result := PageServer.Edits[2].Text;
end;

function GetPodcastsPath: String;
begin
  if PageServer = nil then
    Result := ExpandConstant('{userappdata}\musicPlayerPodcasts')
  else
    Result := PageServer.Edits[3].Text;
end;

function GetDatabaseMode: String;
begin
  if IsLocalDatabase then
    Result := 'Local'
  else
    Result := 'External';
end;

function GetDatabaseHost: String;
begin
  if IsLocalDatabase then
    Result := '127.0.0.1'
  else
    Result := PageExternal.Edits[0].Text;
end;

function GetDatabasePort: String;
begin
  if IsLocalDatabase then
    Result := '5433'
  else
    Result := PageExternal.Edits[1].Text;
end;

function GetDatabaseName: String;
begin
  if IsLocalDatabase then
    Result := 'hathor'
  else
    Result := PageExternal.Edits[2].Text;
end;

function GetDatabaseUser: String;
begin
  if IsLocalDatabase then
    Result := 'hathor'
  else
    Result := PageExternal.Edits[3].Text;
end;

function GetDatabasePassword: String;
begin
  if IsLocalDatabase then
    Result := ''
  else
    Result := PageExternal.Edits[4].Text;
end;

function GetAssistantUrl: String;
begin
  if PageAiDj = nil then
    Result := ''
  else
    Result := PageAiDj.Edits[0].Text;
end;

function GetAssistantToken: String;
begin
  if PageAiDj = nil then
    Result := ''
  else
    Result := PageAiDj.Edits[1].Text;
end;

function InstallSucceeded: Boolean;
begin
  Result := not InstallFailed;
end;

function ValidPort(Value: String): Boolean;
var
  Port: Integer;
begin
  Port := StrToIntDef(Value, 0);
  Result := (Port > 0) and (Port <= 65535);
end;

function ConfigLine(Current: String; Key: String; Value: String): String;
begin
  Result := Current + Key + '=' + Value + #13#10;
end;

function WriteInstallConfig(FileName: String): Boolean;
var
  Content: String;
begin
  Content := '';
  Content := ConfigLine(Content, 'appDir', ExpandConstant('{app}'));
  Content := ConfigLine(Content, 'serviceName', GetServiceName);
  Content := ConfigLine(Content, 'dataRoot', GetDataRoot);
  Content := ConfigLine(Content, 'port', GetPort(''));
  Content := ConfigLine(Content, 'songsPath', GetSongsPath);
  Content := ConfigLine(Content, 'podcastsPath', GetPodcastsPath);
  Content := ConfigLine(Content, 'databaseMode', GetDatabaseMode);
  Content := ConfigLine(Content, 'databaseHost', GetDatabaseHost);
  Content := ConfigLine(Content, 'databasePort', GetDatabasePort);
  Content := ConfigLine(Content, 'databaseName', GetDatabaseName);
  Content := ConfigLine(Content, 'databaseUser', GetDatabaseUser);
  Content := ConfigLine(Content, 'databasePassword', GetDatabasePassword);
  if ParamValue('ALLOWLAN', '') <> '' then
  begin
    if ParamBool('ALLOWLAN', False) then
      Content := ConfigLine(Content, 'allowLan', '1')
    else
      Content := ConfigLine(Content, 'allowLan', '0');
  end
  else if WizardIsTaskSelected('lan') then
    Content := ConfigLine(Content, 'allowLan', '1')
  else
    Content := ConfigLine(Content, 'allowLan', '0');
  if ParamValue('SKIPTOOLS', '') <> '' then
  begin
    if ParamBool('SKIPTOOLS', False) then
      Content := ConfigLine(Content, 'skipTools', '1')
    else
      Content := ConfigLine(Content, 'skipTools', '0');
  end
  else if WizardIsTaskSelected('tools') then
    Content := ConfigLine(Content, 'skipTools', '0')
  else
    Content := ConfigLine(Content, 'skipTools', '1');
  Content := ConfigLine(Content, 'assistantBaseUrl', GetAssistantUrl);
  Content := ConfigLine(Content, 'assistantToken', GetAssistantToken);
  Content := ConfigLine(Content, 'version', '{#MyAppVersion}');
  Result := SaveStringToFile(FileName, Content, False);
end;

function WriteUninstallConfig(FileName: String; RemoveDatabase, RemoveTools, RemoveMedia: Boolean): Boolean;
var
  Content: String;
  DataRoot: String;
  SongsPath: String;
  PodcastsPath: String;
  DatabaseMode: String;
begin
  DataRoot := ExpandConstant('{commonappdata}\Hathor');
  SongsPath := ExpandConstant('{userappdata}\musicPlayer');
  PodcastsPath := ExpandConstant('{userappdata}\musicPlayerPodcasts');
  DatabaseMode := 'Local';
  RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'DataRoot', DataRoot);
  RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'SongsPath', SongsPath);
  RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'PodcastsPath', PodcastsPath);
  RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'DatabaseMode', DatabaseMode);
  Content := '';
  Content := ConfigLine(Content, 'appDir', ExpandConstant('{app}'));
  Content := ConfigLine(Content, 'dataRoot', DataRoot);
  Content := ConfigLine(Content, 'songsPath', SongsPath);
  Content := ConfigLine(Content, 'podcastsPath', PodcastsPath);
  Content := ConfigLine(Content, 'databaseMode', DatabaseMode);
  Content := ConfigLine(Content, 'serviceName', GetServiceName);
  if RemoveDatabase then
    Content := ConfigLine(Content, 'removeDatabase', '1')
  else
    Content := ConfigLine(Content, 'removeDatabase', '0');
  if RemoveTools then
    Content := ConfigLine(Content, 'removeTools', '1')
  else
    Content := ConfigLine(Content, 'removeTools', '0');
  if RemoveMedia then
    Content := ConfigLine(Content, 'removeMedia', '1')
  else
    Content := ConfigLine(Content, 'removeMedia', '0');
  Result := SaveStringToFile(FileName, Content, False);
end;

function TestExternalDatabase: Boolean;
var
  TestConfig: String;
  Content: String;
  ResultCode: Integer;
begin
  Result := True;
  if IsLocalDatabase then
    Exit;
  if (Trim(PageExternal.Edits[0].Text) = '') or
     (not ValidPort(PageExternal.Edits[1].Text)) or
     (Trim(PageExternal.Edits[2].Text) = '') or
     (Trim(PageExternal.Edits[3].Text) = '') then
  begin
    MsgBox('Enter the PostgreSQL host, port, database and user.', mbError, MB_OK);
    Result := False;
    Exit;
  end;
  try
    ExtractTemporaryFile('Install-HathorWeb.ps1');
  except
    MsgBox('Could not extract the database test helper.', mbError, MB_OK);
    Result := False;
    Exit;
  end;
  TestConfig := ExpandConstant('{tmp}\hathor-dbtest.ini');
  Content := '';
  Content := ConfigLine(Content, 'databaseMode', 'External');
  Content := ConfigLine(Content, 'databaseHost', GetDatabaseHost);
  Content := ConfigLine(Content, 'databasePort', GetDatabasePort);
  Content := ConfigLine(Content, 'databaseName', GetDatabaseName);
  Content := ConfigLine(Content, 'databaseUser', GetDatabaseUser);
  Content := ConfigLine(Content, 'databasePassword', GetDatabasePassword);
  SaveStringToFile(TestConfig, Content, False);
  Exec(
    'powershell.exe',
    '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\Install-HathorWeb.ps1') + '" -Action TestDatabase -ConfigFile "' + TestConfig + '"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  if ResultCode <> 0 then
  begin
    MsgBox('Could not reach the PostgreSQL server. Check the host and port, then try again. Details: ' + ExpandConstant('{tmp}\HathorWebInstall.log'), mbError, MB_OK);
    Result := False;
  end;
end;

procedure InitializeWizard;
var
  Value: String;
begin
  PageServer := CreateInputQueryPage(wpSelectDir,
    'Hathor server',
    'Choose the local HTTP port and folders.',
    'The service listens on this port. Songs and podcasts can live in any folder.');
  PageServer.Add('HTTP port:', False);
  PageServer.Add('Data folder:', False);
  PageServer.Add('Songs folder:', False);
  PageServer.Add('Podcasts folder:', False);
  PageServer.Edits[0].Text := '5051';
  PageServer.Edits[1].Text := ExpandConstant('{commonappdata}\Hathor');
  PageServer.Edits[2].Text := ExpandConstant('{userappdata}\musicPlayer');
  PageServer.Edits[3].Text := ExpandConstant('{userappdata}\musicPlayerPodcasts');

  PageDatabase := CreateInputOptionPage(PageServer.ID,
    'Database',
    'Choose where Hathor stores its database.',
    'A local PostgreSQL instance is installed and managed by Hathor. Choose an existing server if you already run PostgreSQL.',
    True, False);
  PageDatabase.Add('Install a local PostgreSQL database (recommended)');
  PageDatabase.Add('Use an existing PostgreSQL server');
  PageDatabase.Values[0] := True;

  PageExternal := CreateInputQueryPage(PageDatabase.ID,
    'Existing PostgreSQL',
    'Enter the PostgreSQL connection details.',
    'The database user must be able to create the Hathor database, or the database must already exist.');
  PageExternal.Add('Host:', False);
  PageExternal.Add('Port:', False);
  PageExternal.Add('Database:', False);
  PageExternal.Add('User:', False);
  PageExternal.Add('Password:', True);
  PageExternal.Edits[0].Text := '127.0.0.1';
  PageExternal.Edits[1].Text := '5432';
  PageExternal.Edits[2].Text := 'hathor';
  PageExternal.Edits[3].Text := 'hathor';

  PageAiDj := CreateInputQueryPage(PageExternal.ID,
    'AI DJ (optional)',
    'Connect Hathor to a Vohithe assistant.',
    'Leave both fields blank if you do not use the AI DJ.');
  PageAiDj.Add('Assistant URL:', False);
  PageAiDj.Add('Assistant token:', True);

  if RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'Port', Value) then
    PageServer.Edits[0].Text := Value;
  if RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'DataRoot', Value) then
    PageServer.Edits[1].Text := Value;
  if RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'SongsPath', Value) then
    PageServer.Edits[2].Text := Value;
  if RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'PodcastsPath', Value) then
    PageServer.Edits[3].Text := Value;
  if RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'DatabaseMode', Value) and (Value = 'External') then
    PageDatabase.Values[1] := True;
  if RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'DatabaseHost', Value) then
    PageExternal.Edits[0].Text := Value;
  if RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'DatabasePort', Value) then
    PageExternal.Edits[1].Text := Value;
  if RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'DatabaseName', Value) then
    PageExternal.Edits[2].Text := Value;
  if RegQueryStringValue(HKLM, 'Software\Hathor\Web', 'DatabaseUser', Value) then
    PageExternal.Edits[3].Text := Value;

  if ParamValue('PORT', '') <> '' then
    PageServer.Edits[0].Text := ParamValue('PORT', '');
  if ParamValue('DATAROOT', '') <> '' then
    PageServer.Edits[1].Text := ParamValue('DATAROOT', '');
  if ParamValue('SONGS', '') <> '' then
    PageServer.Edits[2].Text := ParamValue('SONGS', '');
  if ParamValue('PODCASTS', '') <> '' then
    PageServer.Edits[3].Text := ParamValue('PODCASTS', '');
  if CompareText(ParamValue('DBMODE', ''), 'External') = 0 then
  begin
    PageDatabase.Values[0] := False;
    PageDatabase.Values[1] := True;
  end
  else if CompareText(ParamValue('DBMODE', ''), 'Local') = 0 then
  begin
    PageDatabase.Values[1] := False;
    PageDatabase.Values[0] := True;
  end;
  if ParamValue('DBHOST', '') <> '' then
    PageExternal.Edits[0].Text := ParamValue('DBHOST', '');
  if ParamValue('DBPORT', '') <> '' then
    PageExternal.Edits[1].Text := ParamValue('DBPORT', '');
  if ParamValue('DBNAME', '') <> '' then
    PageExternal.Edits[2].Text := ParamValue('DBNAME', '');
  if ParamValue('DBUSER', '') <> '' then
    PageExternal.Edits[3].Text := ParamValue('DBUSER', '');
  if ParamValue('DBPASSWORD', '') <> '' then
    PageExternal.Edits[4].Text := ParamValue('DBPASSWORD', '');
  if ParamValue('ASSISTANTURL', '') <> '' then
    PageAiDj.Edits[0].Text := ParamValue('ASSISTANTURL', '');
  if ParamValue('ASSISTANTOKEN', '') <> '' then
    PageAiDj.Edits[1].Text := ParamValue('ASSISTANTOKEN', '');
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = PageExternal.ID) and IsLocalDatabase;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = PageServer.ID then
  begin
    if not ValidPort(PageServer.Edits[0].Text) then
    begin
      MsgBox('Enter a valid HTTP port (1-65535).', mbError, MB_OK);
      Result := False;
    end
    else if Trim(PageServer.Edits[1].Text) = '' then
    begin
      MsgBox('Enter a data folder.', mbError, MB_OK);
      Result := False;
    end
    else if Trim(PageServer.Edits[2].Text) = '' then
    begin
      MsgBox('Enter a songs folder.', mbError, MB_OK);
      Result := False;
    end
    else if Trim(PageServer.Edits[3].Text) = '' then
    begin
      MsgBox('Enter a podcasts folder.', mbError, MB_OK);
      Result := False;
    end;
  end
  else if CurPageID = PageExternal.ID then
    Result := TestExternalDatabase;
end;

procedure StopServiceByName(Name: String);
var
  ResultCode: Integer;
  Command: String;
begin
  Command := 'if (Get-Service -Name ''' + Name + ''' -ErrorAction SilentlyContinue) { Stop-Service -Name ''' + Name + ''' -Force; (Get-Service -Name ''' + Name + ''').WaitForStatus(''Stopped'', ''00:01:00'') }';
  Exec(
    'powershell.exe',
    '-NoProfile -ExecutionPolicy Bypass -Command "' + Command + '"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ConfigFile: String;
begin
  Result := '';
  StopServiceByName(GetServiceName);
  StopServiceByName('HathorPostgres');
  ConfigFile := ExpandConstant('{tmp}\hathor-install.ini');
  if not WriteInstallConfig(ConfigFile) then
    Result := 'Could not write the installer configuration file.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
begin
  if CurStep = ssPostInstall then
  begin
    if not Exec(
      'powershell.exe',
      '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\installer\Install-HathorWeb.ps1') + '" -Action Install -ConfigFile "' + ExpandConstant('{tmp}\hathor-install.ini') + '"',
      '', SW_HIDE, ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then
    begin
      InstallFailed := True;
      if not WizardSilent then
        MsgBox('Hathor was installed, but service configuration failed. See ' + ExpandConstant('{tmp}\HathorWebInstall.log'), mbError, MB_OK);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
  ConfigFile: String;
  RemoveDatabase: Boolean;
  RemoveTools: Boolean;
  RemoveMedia: Boolean;
begin
  if CurUninstallStep <> usUninstall then
    Exit;
  if UninstallSilent then
  begin
    RemoveDatabase := InstalledDatabaseIsLocal;
    RemoveTools := True;
    RemoveMedia := False;
  end
  else
  begin
    if InstalledDatabaseIsLocal then
      RemoveDatabase := MsgBox('Remove the local PostgreSQL database and service? Choose No to keep the database for a later reinstall.', mbConfirmation, MB_YESNO) = IDYES
    else
      RemoveDatabase := False;
    RemoveTools := MsgBox('Remove downloaded FFmpeg and yt-dlp binaries?', mbConfirmation, MB_YESNO) = IDYES;
    RemoveMedia := MsgBox('Remove your songs and podcasts folders? This deletes the files in those folders and cannot be undone.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
  end;
  ConfigFile := ExpandConstant('{tmp}\hathor-uninstall.ini');
  if WriteUninstallConfig(ConfigFile, RemoveDatabase, RemoveTools, RemoveMedia) then
  begin
    if not Exec(
      'powershell.exe',
      '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\installer\Install-HathorWeb.ps1') + '" -Action Uninstall -ConfigFile "' + ConfigFile + '"',
      '', SW_HIDE, ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then
    begin
      if not UninstallSilent then
        MsgBox('Hathor uninstall cleanup reported an error. See ' + ExpandConstant('{tmp}\HathorWebInstall.log'), mbError, MB_OK);
    end;
  end
  else if not UninstallSilent then
    MsgBox('Could not write the uninstall configuration file.', mbError, MB_OK);
end;

[Code]

var
  DataDir: string;
  DataDirPage: TInputDirWizardPage;
  PortPage: TInputQueryWizardPage;
  ChosenPort: Integer;

// Single source for the default data directory. Referenced by StartDataDir
// and the uninstall prompt — keep it the only
// place this path literal appears.
function DefaultDataDir(): string;
begin
  Result := ExpandConstant('{localappdata}\NinjaFuturesLogger\data');
end;

// On an update, start from the folder the user already has. The launcher reads
// this value, and the installer rewrites it, so starting from the default would
// silently move anyone with a custom folder to an empty database.
function StartDataDir(): string;
begin
  if not RegQueryStringValue(HKCU, 'Software\NinjaFuturesLogger', 'DataDir', Result) or (Result = '') then
    Result := DefaultDataDir();
end;

procedure InitializeWizard();
begin
  DataDirPage := CreateInputDirPage(
    wpSelectDir,
    'Select Data Directory',
    'Where should NinjaFuturesLogger keep your trade data?',
    'Your SQLite database, imported CSVs, archive, and logs will be stored here.' + #13#10 +
    'You can accept the default or choose a custom location (e.g., a secondary drive).',
    False,
    ''
  );
  DataDirPage.Add('Data directory:');
  DataDirPage.Values[0] := StartDataDir();

  PortPage := CreateInputQueryPage(
    DataDirPage.ID,
    'Select Network Port',
    'Which local TCP port should NinjaFuturesLogger listen on?',
    'The app runs a local web server bound to 127.0.0.1 and opens it in a WebView2 window.' + #13#10 +
    'Pick any free port between 1024 and 65535. Default: 8003.' + #13#10 +
    'If the chosen port is busy at launch the app falls back to the next number.'
  );
  PortPage.Add('Port:', False);
  PortPage.Values[0] := '8003';
  ChosenPort := 8003;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Value: Integer;
begin
  Result := True;
  if (CurPageID = DataDirPage.ID) then
  begin
    DataDir := DataDirPage.Values[0];
    if not ForceDirectories(DataDir) then
    begin
      MsgBox('Could not create data directory: ' + DataDir, mbError, MB_OK);
      Result := False;
    end
    else
    begin
      ForceDirectories(DataDir + '\config');
      ForceDirectories(DataDir + '\inbox');
      ForceDirectories(DataDir + '\archive');
      ForceDirectories(DataDir + '\logs');
    end;
  end
  else if (CurPageID = PortPage.ID) then
  begin
    Value := StrToIntDef(Trim(PortPage.Values[0]), -1);
    if (Value < 1024) or (Value > 65535) then
    begin
      MsgBox('Port must be a whole number between 1024 and 65535.', mbError, MB_OK);
      Result := False;
    end
    else
      ChosenPort := Value;
  end;
end;

function GetDataDir(Param: string): string;
begin
  if DataDir = '' then
    DataDir := StartDataDir();
  Result := DataDir;
end;

// Seed a default app.json in the chosen data dir so first launch has a
// valid Pydantic-loadable config. Idempotent: if app.json already exists,
// leave it alone (user re-installs keep their customizations).
procedure SeedAppJsonIfMissing();
var
  ConfigPath: String;
  Lines: TStringList;
  DirForward: String;
begin
  DataDir := GetDataDir('');
  ConfigPath := DataDir + '\config\app.json';
  if FileExists(ConfigPath) then
    Exit;

  ForceDirectories(DataDir + '\config');
  // JSON strings use forward slashes for Windows paths — both Python
  // pathlib and SQLite handle them fine, and forward slashes skip the
  // backslash-escaping that would otherwise be required in JSON.
  // StringChangeEx mutates its first arg in place and returns a count.
  DirForward := DataDir;
  StringChangeEx(DirForward, '\', '/', True);

  Lines := TStringList.Create;
  try
    Lines.Add('{');
    Lines.Add('  "data_dir": "' + DirForward + '",');
    Lines.Add('  "db_path": "' + DirForward + '/app.db",');
    Lines.Add('  "inbox_dir": "' + DirForward + '/inbox",');
    Lines.Add('  "archive_dir": "' + DirForward + '/archive",');
    Lines.Add('  "log_dir": "' + DirForward + '/logs",');
    Lines.Add('  "session": {');
    Lines.Add('    "exchange_timezone": "America/Chicago",');
    Lines.Add('    "trade_date_rollover": "17:00",');
    Lines.Add('    "archive_job_time": "18:00",');
    Lines.Add('    "source_timezone": "America/Chicago"');
    Lines.Add('  },');
    Lines.Add('  "thread_pool": { "max_workers": 4 },');
    Lines.Add('  "scheduler": { "heartbeat_seconds": 60 },');
    Lines.Add('  "theme": "dark",');
    Lines.Add('  "windows": { "port": ' + IntToStr(ChosenPort) + ' }');
    Lines.Add('}');
    Lines.SaveToFile(ConfigPath);
  finally
    Lines.Free;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    SeedAppJsonIfMissing();
end;

function NeedsWebView2(): Boolean;
var
  Version: string;
begin
  Result := True;
  if RegQueryStringValue(HKLM,
      'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}',
      'pv', Version) then
  begin
    if Version <> '' then Result := False;
  end;
  if Result and RegQueryStringValue(HKCU,
      'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}',
      'pv', Version) then
  begin
    if Version <> '' then Result := False;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  UserDataDir: string;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    // Note: at uninstall time we can't easily read the registry (it's
    // already removed by uninsdeletevalue). Prompt based on the default
    // location only. Users with custom paths will need to remove those
    // manually — documented in windows/README.md.
    UserDataDir := DefaultDataDir();
    if DirExists(UserDataDir) then
    begin
      if MsgBox(
          'Also delete your trade data and logs?' + #13#10 + #13#10 +
          'This will permanently remove ' + UserDataDir + ',' + #13#10 +
          'including your SQLite database, imported CSVs, and all logs.' + #13#10 + #13#10 +
          'This cannot be undone.',
          mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DelTree(UserDataDir, True, True, True);
      end;
    end;
  end;
end;

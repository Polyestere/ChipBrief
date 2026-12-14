#define Title "ChipBrief · 반도체 뉴스 분석"
#define Bundle "..\.build\release22"
#define AppFiles Bundle + "\app\NewsWorker"
#define AppHash GetSHA256OfFile(SourcePath + "\" + AppFiles + "\ChipBrief.exe")
#define GuiHash GetSHA256OfFile(SourcePath + "\" + AppFiles + "\ChipBrief.dll")
#define WorkerHash GetSHA256OfFile(SourcePath + "\" + AppFiles + "\NewsWorker.exe")
#define LauncherHash GetSHA256OfFile(SourcePath + "\" + Bundle + "\Launcher.exe")
[Setup]
AppId=ChipBriefDesktop
AppName={#Title}
AppVersion={#ReleaseVersion}
VersionInfoVersion={#ReleaseVersion}.0
AppMutex=ChipBriefDesktopRunning
SetupMutex=ChipBriefDesktopSetup
UsePreviousAppDir=yes
DefaultDirName={localappdata}\Programs\ChipBriefDesktop
DefaultGroupName={#Title}
PrivilegesRequired=lowest
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
DisableWelcomePage=yes
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
DisableFinishedPage=yes
AllowNoIcons=no
CloseApplications=no
RestartApplications=no
SetupIconFile={#Bundle}\Report.ico
UninstallDisplayIcon={app}\ChipBrief.exe
UninstallDisplayName={#Title}
OutputDir=..\dist
OutputBaseFilename=ChipBrief-Setup-{#ReleaseVersion}-x64
Compression=lzma2/fast
SolidCompression=no
DiskSpanning=no

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Files]
Source: "{#AppFiles}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "{#Bundle}\Report.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Bundle}\ai\*"; DestDir: "{app}\ai"; Flags: recursesubdirs ignoreversion nocompression
Source: "{#Bundle}\Launcher.exe"; DestDir: "{userdesktop}"; DestName: "{#Title}.exe"; Flags: ignoreversion

[Icons]
Name: "{group}\{#Title}"; Filename: "{app}\ChipBrief.exe"; WorkingDir: "{app}"
Name: "{group}\사용 설명서"; Filename: "{app}\_internal\news_report\manual\index.html"; IconFilename: "{app}\ChipBrief.exe"
Name: "{group}\프로그램 제거"; Filename: "{uninstallexe}"

[UninstallDelete]
; Only remove generated metadata for the two bundled model blobs.
Type: files; Name: "{app}\ai\models\metadata\sha256-a9d0a3e1d8c91732a3812becd31f8d4a8ff57414903f226306069f0437e2ac50.json"
Type: files; Name: "{app}\ai\models\metadata\sha256-e56a899b1540860385465756dd308c84417410b94dbc1c380adffd20a921ca60.json"
Type: dirifempty; Name: "{app}\ai\models\metadata"

[Code]
const
  AppKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\ChipBriefDesktop_is1';
  Incoming = '{#ReleaseVersion}';
var
  ExistingDir, Launcher: String;

function VersionOrder(const A, B: String): Integer;
var
  Left, Right: Int64;
begin
  Result := 2;
  if StrToVersion(A, Left) and StrToVersion(B, Right) then
    Result := ComparePackedVersion(Left, Right);
end;

function CorrectFile(const Name, Digest: String): Boolean;
begin
  Result := False;
  if not FileExists(Name) then exit;
  try
    Result := CompareText(GetSHA256OfFile(Name), Digest) = 0;
  except
    Log('Cannot verify ' + Name);
  end;
end;

function ExpectedSize(const Name: String; Expected: Int64): Boolean;
var
  Actual: Int64;
begin
  Result := FileSize64(Name, Actual) and (Actual = Expected);
end;

function Healthy(): Boolean;
var
  Dir: String;
begin
  Dir := AddBackslash(ExistingDir);
  Result := CorrectFile(Dir + 'ChipBrief.exe', '{#AppHash}') and
            CorrectFile(Dir + 'ChipBrief.dll', '{#GuiHash}') and
            CorrectFile(Dir + 'NewsWorker.exe', '{#WorkerHash}') and
            CorrectFile(Launcher, '{#LauncherHash}') and
            FileExists(Dir + 'ChipBrief.runtimeconfig.json') and
            FileExists(Dir + 'ChipBrief.deps.json') and
            FileExists(Dir + 'coreclr.dll') and
            FileExists(Dir + 'hostfxr.dll') and
            FileExists(Dir + 'PresentationFramework.dll') and
            ExpectedSize(Dir + '_internal\local_model\model.onnx', 118453870) and
            ExpectedSize(Dir + '_internal\local_model\tokenizer.json', 9081518) and
            FileExists(Dir + '_internal\news_report\manual\index.html') and
            FileExists(Dir + 'ai\ollama.exe') and
            ExpectedSize(Dir + 'ai\models\blobs\sha256-a9d0a3e1d8c91732a3812becd31f8d4a8ff57414903f226306069f0437e2ac50', 2648593216) and
            ExpectedSize(Dir + 'ai\models\blobs\sha256-e56a899b1540860385465756dd308c84417410b94dbc1c380adffd20a921ca60', 675569120) and
            FileExists(Dir + 'ai\models\manifests\registry.ollama.ai\library\qwen3.5\4b-q4_K_M') and
            FileExists(Dir + 'unins000.exe');
end;

function ChoiceButton(Form: TSetupForm; X: Integer; Text: String; Code: Integer): TNewButton;
begin
  Result := TNewButton.Create(Form);
  Result.Parent := Form;
  Result.Caption := Text;
  Result.SetBounds(ScaleX(X), ScaleY(105), ScaleX(116), ScaleY(32));
  Result.ModalResult := Code;
end;

function ExistingChoice(Version: String; Valid: Boolean): Integer;
var
  Form: TSetupForm;
  Heading, Description: TNewStaticText;
  Launch, Repair, CloseButton: TNewButton;
begin
  Form := CreateCustomForm(412, 155, False, True);
  try
    Form.Caption := '{#Title}';
    Heading := TNewStaticText.Create(Form);
    Heading.Parent := Form;
    Heading.Font.Style := [fsBold];
    Heading.Font.Size := 11;
    Heading.Caption := '이미 설치된 프로그램입니다.';
    Heading.Left := ScaleX(20);
    Heading.Top := ScaleY(16);
    Description := TNewStaticText.Create(Form);
    Description.Parent := Form;
    Description.Left := ScaleX(20);
    Description.Top := ScaleY(50);
    if Valid then
      Description.Caption := '현재 버전 ' + Version + '이 설치되어 있습니다.'#13#10'프로그램을 실행하시겠습니까?'
    else
      Description.Caption := '버전 ' + Version + '의 설치 파일이 없거나 변경되었습니다.'#13#10'복구 설치를 선택하면 설정과 보고서를 유지하고 복구합니다.';
    Launch := ChoiceButton(Form, 20, '프로그램 실행', mrYes);
    Launch.Enabled := Valid;
    Launch.Default := Valid;
    Repair := ChoiceButton(Form, 148, '복구 설치', mrNo);
    CloseButton := ChoiceButton(Form, 276, '닫기', mrCancel);
    CloseButton.Cancel := True;
    if Valid then Form.ActiveControl := Launch else Form.ActiveControl := CloseButton;
    Result := Form.ShowModal();
  finally
    Form.Free();
  end;
end;

function InitializeSetup(): Boolean;
var
  Previous, Path, DefaultPath: String;
  Stamp: AnsiString;
  Order, Choice, ExitCode: Integer;
  Registered, Valid: Boolean;
begin
  Result := False;
  Launcher := ExpandConstant('{userdesktop}\{#Title}.exe');
  DefaultPath := ExpandConstant('{localappdata}\Programs\ChipBriefDesktop');
  Registered := RegKeyExists(HKCU, AppKey);
  RegQueryStringValue(HKCU, AppKey, 'DisplayVersion', Previous);
  RegQueryStringValue(HKCU, AppKey, 'InstallLocation', ExistingDir);
  if ExistingDir = '' then ExistingDir := DefaultPath;
  ExistingDir := RemoveBackslashUnlessRoot(ExistingDir);
  Path := AddBackslash(ExistingDir);
  if LoadStringFromFile(Path + 'release.version', Stamp) then begin
    if (Previous = '') or (VersionOrder(Trim(String(Stamp)), Previous) = 1) then
      Previous := Trim(String(Stamp));
  end;
  if not Registered and (Previous = '') then begin
    ExistingDir := '';
    Result := not FileExists(Launcher);
    if not Result then
      SuppressibleMsgBox('바탕화면에 같은 이름의 파일이 있습니다. 기존 파일의 이름을 바꾸고 다시 설치해 주세요.', mbError, MB_OK, IDOK);
    exit;
  end;
  Order := VersionOrder(Previous, Incoming);
  Log('Version check: installed=' + Previous + ' setup=' + Incoming + ' order=' + IntToStr(Order));
  if Order = 2 then begin
    SuppressibleMsgBox('설치된 버전을 확인할 수 없습니다. 기존 설치 정보를 확인하세요.', mbError, MB_OK, IDOK);
    exit;
  end;
  if Order > 0 then begin
    SuppressibleMsgBox('현재 설치된 버전 ' + Previous + '이 더 최신입니다.'#13#10'하위 버전 ' + Incoming + '으로 설치할 수 없습니다.', mbInformation, MB_OK, IDOK);
    exit;
  end;
  if Order < 0 then begin
    if WizardSilent then Result := ExpandConstant('{param:UPDATE|0}') = '1'
    else Result := MsgBox('버전 ' + Previous + '에서 ' + Incoming + '으로 업데이트하시겠습니까?'#13#10'기존 설정과 보고서는 유지됩니다.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
    exit;
  end;
  if WizardSilent then begin
    Result := ExpandConstant('{param:REPAIR|0}') = '1';
    exit;
  end;
  Valid := Registered and Healthy();
  Choice := ExistingChoice(Previous, Valid);
  if (Choice = mrYes) and Valid then begin
    if not Exec(Path + 'ChipBrief.exe', '', ExistingDir, SW_SHOWNORMAL, ewNoWait, ExitCode) then
      MsgBox('프로그램 실행에 실패했습니다. 복구 설치를 선택하세요.', mbError, MB_OK);
  end;
  Result := Choice = mrNo;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if (ExistingDir <> '') and (CompareText(RemoveBackslashUnlessRoot(ExpandConstant('{app}')), ExistingDir) <> 0) then
    Result := '설치된 프로그램과 같은 경로에서만 업데이트 또는 복구할 수 있습니다.';
end;

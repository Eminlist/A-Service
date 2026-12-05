; A-SERVICE Setup (Inno Setup 6). Build: ISCC.exe A-Service.iss
; VendorDir must contain platform-tools\ and drivers\ (not stored in git).
#ifndef VendorDir
  #define VendorDir "E:\Claude\_analiz_td"
#endif
#define AppName "A-SERVICE"
#define AppExe "TelefonDetektoru.exe"

[Setup]
AppId={{6F1B7A52-5C0E-4B8D-9A57-A5E2C1D4B0F3}
AppName={#AppName}
AppVersion=1.0
DefaultDirName=E:\Claude\A-Service
DisableDirPage=no
DirExistsWarning=auto
UsePreviousAppDir=yes
DefaultGroupName={#AppName}
OutputDir=..\out
OutputBaseFilename=Setup
SetupIconFile=..\assets\logo.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "autostart"; Description: "Windows ilə avtomatik başlasın (proqramda açıb-bağlamaq olur)"; GroupDescription: "Əlavə:"
Name: "desktopicon"; Description: "Masaüstü qısayolu"; GroupDescription: "Əlavə:"; Flags: unchecked

[Files]
Source: "..\out\dist\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion
; adb/sürücülər Setup-ın içindədir (oflayn). VendorDir-də platform-tools yoxdursa, quraşdırma
; zamanı Google-dan avtomatik yüklənir (aşağıdakı [Code]).
#ifexist VendorDir + "\platform-tools\adb.exe"
  #define BUNDLED_TOOLS
Source: "{#VendorDir}\platform-tools\*"; DestDir: "{app}\platform-tools"; Flags: ignoreversion recursesubdirs
#endif
#ifexist VendorDir + "\drivers\VC_redist.x64.exe"
Source: "{#VendorDir}\drivers\*"; DestDir: "{app}\drivers"; Flags: ignoreversion recursesubdirs
#endif

[Dirs]
; Baza (DB) proqramla eyni qovluqda saxlanır; hər istifadəçi yaza bilsin
Name: "{app}\DB"; Permissions: users-modify

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Sil ({#AppName})"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
; Avto-başlatma: UAC soruşmayan Task Scheduler tapşırığı (proqram admin hüquqla işləyir)
Filename: "schtasks.exe"; Parameters: "/Create /TN A-SERVICE /TR ""\""{app}\{#AppExe}\"""" /SC ONLOGON /RL HIGHEST /F"; Flags: runhidden; Tasks: autostart
Filename: "{app}\{#AppExe}"; Description: "{#AppName} başlat"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "schtasks.exe"; Parameters: "/Delete /TN A-SERVICE /F"; Flags: runhidden; RunOnceId: "DelTask"
Filename: "taskkill.exe"; Parameters: "/F /IM {#AppExe}"; Flags: runhidden; RunOnceId: "KillApp"

[UninstallDelete]
Type: filesandordirs; Name: "{userappdata}\A-SERVICE"
Type: filesandordirs; Name: "{app}\platform-tools"

[Code]
// Açıq A-SERVICE (admin hüquqla işləyən də) quraşdırmadan əvvəl söndürülür
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  RC: Integer;
begin
  Exec('taskkill.exe', '/F /T /IM TelefonDetektoru.exe', '', SW_HIDE, ewWaitUntilTerminated, RC);
  Sleep(1500);
  Result := '';
end;

#ifndef BUNDLED_TOOLS
var
  DownloadPage: TDownloadWizardPage;

procedure InitializeWizard;
begin
  DownloadPage := CreateDownloadPage(SetupMessage(msgWizardPreparing), SetupMessage(msgPreparingDesc), nil);
end;

// adb (platform-tools) Setup-da yoxdursa, "Hazırdır" səhifəsindən sonra Google-dan yüklənir.
function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = wpReady then
  begin
    DownloadPage.Clear;
    DownloadPage.Add('https://dl.google.com/android/repository/platform-tools-latest-windows.zip', 'platform-tools.zip', '');
    DownloadPage.Show;
    try
      try
        DownloadPage.Download;
      except
        SuppressibleMsgBox('adb yüklənmədi (internet?): ' + GetExceptionMessage, mbError, MB_OK, IDOK);
        Result := False;
      end;
    finally
      DownloadPage.Hide;
    end;
  end;
end;
#endif

// Autostart seçilməyibsə proqram qısayolu özü yenidən yaratmasın deyə "söndürülüb" markeri yazılır.
procedure CurStepChanged(CurStep: TSetupStep);
var
  Dir: String;
  ResultCode: Integer;
begin
#ifndef BUNDLED_TOOLS
  if CurStep = ssInstall then
    Exec('powershell.exe', '-NoProfile -Command "Expand-Archive -Force -LiteralPath ''' + ExpandConstant('{tmp}\platform-tools.zip') + ''' -DestinationPath ''' + ExpandConstant('{app}') + '''"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
#endif
  if CurStep = ssPostInstall then
  begin
    Dir := ExpandConstant('{userappdata}\A-SERVICE');
    ForceDirectories(Dir);
    if WizardIsTaskSelected('autostart') then
      DeleteFile(Dir + '\autostart_off')
    else
      SaveStringToFile(Dir + '\autostart_off', '', False);
  end;
end;

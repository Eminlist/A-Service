; A-SERVICE Setup (Inno Setup 6). Build: ISCC.exe A-Service.iss
; VendorDir must contain platform-tools\ and drivers\ (not stored in git).
#ifndef VendorDir
  #define VendorDir "E:\Claude\_analiz_td"
#endif
#define AppName "A-SERVICE"
#define AppVer "3.1.3 Rev. 003"
#define AppExe "TelefonDetektoru.exe"

[Setup]
AppId={{6F1B7A52-5C0E-4B8D-9A57-A5E2C1D4B0F3}
AppName={#AppName}
AppVersion={#AppVer}
AppVerName={#AppName} {#AppVer}
AppPublisher=A-SERVICE
AppComments=Telefon aşkarlama və diaqnostika proqramı
VersionInfoVersion=3.1.3.3
VersionInfoCompany=A-SERVICE
VersionInfoDescription=A-SERVICE quraşdırma sihirbazı
VersionInfoProductName={#AppName}
DefaultDirName={autopf}\A-SERVICE
DisableDirPage=no
DirExistsWarning=no
UsePreviousAppDir=yes
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
InfoBeforeFile=Melumat.txt
OutputDir=..\out
OutputBaseFilename=Setup
SetupIconFile=..\assets\logo.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no
WizardStyle=modern
ShowLanguageDialog=no

[Languages]
Name: "azeri"; MessagesFile: "Azeri.isl"

[Tasks]
Name: "startmenu"; Description: "Start menyusuna qısayol əlavə et"; GroupDescription: "Əlavə:"
Name: "desktopicon"; Description: "Masaüstü qısayolu yarat"; GroupDescription: "Əlavə:"; Flags: unchecked
Name: "autostart"; Description: "Windows ilə avtomatik başlasın"; GroupDescription: "Əlavə:"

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
; Bütün data (DB, tarixçə, ayarlar, CSC bazası) quraşdırma qovluğundadır; istifadəçi yaza bilsin
; (həm data, həm yeniləmə üçün). Standart yol Program Files-dır.
Name: "{app}"; Permissions: users-modify
Name: "{app}\DB"; Permissions: users-modify

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: startmenu
Name: "{autoprograms}\{#AppName} proqramını sil"; Filename: "{uninstallexe}"; Tasks: startmenu
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
; Avto-başlatma: UAC soruşmayan Task Scheduler tapşırığı (proqram admin hüquqla işləyir)
Filename: "schtasks.exe"; Parameters: "/Create /TN A-SERVICE /TR ""\""{app}\{#AppExe}\"""" /SC ONLOGON /RL HIGHEST /F"; Flags: runhidden; Tasks: autostart
Filename: "{app}\{#AppExe}"; Description: "{#AppName} proqramını indi başlat"; Flags: nowait postinstall skipifsilent runascurrentuser

[UninstallRun]
Filename: "schtasks.exe"; Parameters: "/Delete /TN A-SERVICE /F"; Flags: runhidden; RunOnceId: "DelTask"
Filename: "taskkill.exe"; Parameters: "/F /T /IM {#AppExe}"; Flags: runhidden; RunOnceId: "KillApp"

[UninstallDelete]
; Zombi silmə: quraşdırma qovluğu və köhnə LOCALAPPDATA/APPDATA qalıqları
Type: filesandordirs; Name: "{app}"
Type: filesandordirs; Name: "{localappdata}\A-SERVICE"
Type: filesandordirs; Name: "{localappdata}\TelefonDetektoru"
Type: filesandordirs; Name: "{userappdata}\A-SERVICE"

[Code]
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
        SuppressibleMsgBox('adb yüklənmədi (internet yoxdur?): ' + GetExceptionMessage, mbError, MB_OK, IDOK);
        Result := False;
      end;
    finally
      DownloadPage.Hide;
    end;
  end;
end;
#endif

// A-SERVICE işləyirsə (admin hüquqla və ya "zombi" proses kimi də) True qaytarır.
function AppIsRunning: Boolean;
var
  RC: Integer;
begin
  Result := Exec(ExpandConstant('{cmd}'),
    '/C tasklist /FI "IMAGENAME eq TelefonDetektoru.exe" | find /I "TelefonDetektoru.exe"',
    '', SW_HIDE, ewWaitUntilTerminated, RC) and (RC = 0);
end;

procedure KillApp;
var
  RC: Integer;
begin
  Exec('taskkill.exe', '/F /T /IM TelefonDetektoru.exe', '', SW_HIDE, ewWaitUntilTerminated, RC);
  Sleep(1000);
  if AppIsRunning then
  begin
    // inadkar (zombi) proses: PowerShell ilə də söndür
    Exec('powershell.exe', '-NoProfile -Command "Get-Process TelefonDetektoru -ErrorAction SilentlyContinue | Stop-Process -Force"',
      '', SW_HIDE, ewWaitUntilTerminated, RC);
    Sleep(1000);
  end;
end;

// Quraşdırmadan əvvəl: proqram açıqdırsa istifadəçiyə göstər və bağlamağa məcbur et.
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  while AppIsRunning do
  begin
    if SuppressibleMsgBox('A-SERVICE hazırda açıqdır.' + #13#10 + #13#10 +
         'Quraşdırma üçün proqram bağlanmalıdır. İndi bağlansın?',
         mbConfirmation, MB_YESNO, IDYES) = IDNO then
    begin
      Result := 'A-SERVICE açıq olduğu üçün quraşdırma davam edə bilməz. Proqramı bağlayıb quraşdırmanı yenidən işə salın.';
      Exit;
    end;
    KillApp;
    if AppIsRunning then
    begin
      if SuppressibleMsgBox('Proqramı bağlamaq mümkün olmadı.' + #13#10 +
           'Tapşırıq menecerində TelefonDetektoru.exe prosesini özünüz bağlayın, sonra "Bəli" basın. Ləğv etmək üçün "Xeyr" basın.',
           mbError, MB_YESNO, IDYES) = IDNO then
      begin
        Result := 'A-SERVICE bağlanmadığı üçün quraşdırma ləğv edildi.';
        Exit;
      end;
    end;
  end;
end;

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
    Dir := ExpandConstant('{app}');
    if WizardIsTaskSelected('autostart') then
      DeleteFile(Dir + '\autostart_off')
    else
      SaveStringToFile(Dir + '\autostart_off', '', False);
  end;
end;

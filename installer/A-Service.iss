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
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
OutputDir=..\out
OutputBaseFilename=Setup
SetupIconFile=..\assets\logo.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "autostart"; Description: "Windows ilə avtomatik başlasın (proqramda açıb-bağlamaq olur)"; GroupDescription: "Əlavə:"
Name: "desktopicon"; Description: "Masaüstü qısayolu"; GroupDescription: "Əlavə:"; Flags: unchecked

[Files]
Source: "..\out\dist\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#VendorDir}\platform-tools\*"; DestDir: "{app}\platform-tools"; Flags: ignoreversion recursesubdirs
Source: "{#VendorDir}\drivers\*"; DestDir: "{app}\drivers"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Sil ({#AppName})"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon
Name: "{userstartup}\TelefonDetektoru"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: autostart

[Run]
Filename: "{app}\{#AppExe}"; Description: "{#AppName} başlat"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "taskkill.exe"; Parameters: "/F /IM {#AppExe}"; Flags: runhidden; RunOnceId: "KillApp"

[UninstallDelete]
Type: files; Name: "{userstartup}\TelefonDetektoru.lnk"
Type: filesandordirs; Name: "{userappdata}\A-SERVICE"

[Code]
// Autostart seçilməyibsə proqram qısayolu özü yenidən yaratmasın deyə "söndürülüb" markeri yazılır.
procedure CurStepChanged(CurStep: TSetupStep);
var
  Dir: String;
begin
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

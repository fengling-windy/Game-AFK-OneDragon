#ifndef AppVersion
  #define AppVersion "2.4.0"
#endif

#define AppName "Game-AFK-OneDragon"
#define AppPublisher "fengling-windy"
#define AppURL "https://github.com/fengling-windy/Game-AFK-OneDragon"
#define AppExeName "Game-AFK-OneDragon.exe"
#define AppAdminExeName "Game-AFK-OneDragon-Admin.exe"
#define AppCliExeName "Game-AFK-OneDragon-CLI.exe"

[Setup]
AppId={{8E2D7D3F-5A18-4D9E-B1F6-4F92C19E7B20}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} v{#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}/issues
AppUpdatesURL={#AppURL}/releases
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
AllowNoIcons=yes
LicenseFile=..\LICENSE
OutputDir=output
OutputBaseFilename=Game-AFK-OneDragon-Setup-v{#AppVersion}
SetupIconFile=..\gui\afk.ico
UninstallDisplayIcon={app}\{#AppExeName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DisableProgramGroupPage=yes

[Languages]
#if FileExists(CompilerPath + "Languages\ChineseSimplified.isl")
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
#endif
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut (Game-AFK-OneDragon)"; GroupDescription: "Additional icons:"; Flags: unchecked
Name: "desktopadmin"; Description: "Create an administrator desktop shortcut (Game-AFK-OneDragon Admin)"; GroupDescription: "Additional icons:"; Flags: unchecked

[Dirs]
Name: "{app}\logs"
Name: "{app}\configs\core"

[Files]
; PyInstaller 单文件主程序、管理员启动器与 CLI 入口
Source: "..\dist\Game-AFK-OneDragon.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\Game-AFK-OneDragon-Admin.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\Game-AFK-OneDragon-CLI.exe"; DestDir: "{app}"; Flags: ignoreversion

; 开源协议与文档
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

; 默认核心配置：升级安装时不覆盖用户已有配置
Source: "..\configs\core\afk_projects.yaml"; DestDir: "{app}\configs\core"; Flags: onlyifdoesntexist
Source: "..\configs\core\repair_rules.yaml"; DestDir: "{app}\configs\core"; Flags: onlyifdoesntexist
Source: "..\configs\core\settings.yaml"; DestDir: "{app}\configs\core"; Flags: onlyifdoesntexist

; 监控注入套件、脚本与批处理入口
Source: "..\monitor_kit\*"; DestDir: "{app}\monitor_kit"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "__pycache__,*.pyc"
Source: "..\setup\*"; DestDir: "{app}\setup"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "__pycache__,*.pyc"
Source: "..\tools\*"; DestDir: "{app}\tools"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "__pycache__,*.pyc"
Source: "..\Game-AFK-OneDragon.bat"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\Game-AFK-OneDragon-Admin.bat"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\Game-AFK-OneDragon-CLI.bat"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Game-AFK-OneDragon"; Filename: "{app}\{#AppExeName}"
Name: "{group}\Game-AFK-OneDragon (Admin)"; Filename: "{app}\{#AppAdminExeName}"
Name: "{group}\Uninstall Game-AFK-OneDragon"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Game-AFK-OneDragon"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon
Name: "{autodesktop}\Game-AFK-OneDragon (Admin)"; Filename: "{app}\{#AppAdminExeName}"; Tasks: desktopadmin

[Run]
Filename: "{app}\{#AppExeName}"; Description: "Launch Game-AFK-OneDragon"; Flags: nowait postinstall skipifsilent

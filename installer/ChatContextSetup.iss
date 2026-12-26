; Chat Context — Per-User Windows Installer (Inno Setup)
; Requires: Inno Setup 6.x
#define MyAppName "Chat Context"
#ifexist "..\VERSION"
  #define VerFile FileOpen("..\VERSION")
  #define MyAppVersion Trim(FileRead(VerFile))
  #expr FileClose(VerFile)
#else
  #define MyAppVersion "2.11.9"
#endif
#define MyAppPublisher "Chat Context"
#define MyAppExe ".venv\Scripts\pythonw.exe"

[Setup]
AppId={{8E7B9F4D-4C2A-4D88-9F1E-3B2C4A123456}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\ChatContext
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=ChatContextSetup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\ui\icon.ico

[Files]
Source: "..\*"; DestDir: "{app}"; Excludes: ".venv,.venv\*,.git,.git\*,__pycache__,*\__pycache__\*,*.pyc,data\*,workspaces\*,logs\*,installer\dist\*,drawing_board\*"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{app}\Chat Context"; Filename: "{app}\{#MyAppExe}"; Parameters: "-m ctx.control_panel"; WorkingDir: "{app}"; IconFilename: "{app}\ui\icon.ico"
Name: "{app}\Chat Context Tray"; Filename: "{app}\{#MyAppExe}"; Parameters: "-B -m ctx.tray"; WorkingDir: "{app}"; IconFilename: "{app}\ui\icon.ico"
Name: "{group}\Chat Context"; Filename: "{app}\{#MyAppExe}"; Parameters: "-B -m ctx.tray"; WorkingDir: "{app}"; IconFilename: "{app}\ui\icon.ico"
Name: "{userstartup}\Chat Context"; Filename: "{app}\{#MyAppExe}"; Parameters: "-B -m ctx.tray"; WorkingDir: "{app}"; IconFilename: "{app}\ui\icon.ico"; Tasks: autostart

[Tasks]
Name: "autostart"; Description: "Start Chat Context silently in the system tray at login"; Flags: checkedonce
Name: "setupmcp"; Description: "Auto-configure Claude Desktop, Cursor, Windsurf, Claude Code, and Gemini CLI"; Flags: checkedonce

[Registry]
Root: HKCU; Subkey: "Software\Google\Chrome\NativeMessagingHosts\com.chatcontext.host"; ValueType: string; ValueData: "{app}\data\com.chatcontext.host.json"; Flags: uninsdeletekey

[Run]
Filename: "{app}\installer\bootstrap.bat"; Parameters: "--quiet --skip-mcp"; Description: "Set up Python 3.12 runtime and dependencies"; Flags: runhidden waituntilterminated
Filename: "{app}\{#MyAppExe}"; Parameters: "-B -m ctx.native_host --install"; Description: "Generate Chrome Native Messaging host manifest"; Flags: runhidden waituntilterminated
Filename: "{app}\{#MyAppExe}"; Parameters: "-B -m ctx.setup_mcp --all"; Tasks: setupmcp; Flags: runhidden waituntilterminated
Filename: "{app}\{#MyAppExe}"; Parameters: "-B -m ctx.tray"; Description: "Launch Chat Context in system tray"; Flags: nowait postinstall skipifsilent

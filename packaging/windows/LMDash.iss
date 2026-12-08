; Built by packaging/build_windows.py with the reviewed, one-directory payload.
#define AppGuid "{5BCC2206-5C25-449F-B1FF-8A7918988335}"

[Setup]
AppId={{#AppGuid}
AppName=LMDash
AppVersion={#PackageVersion}
AppPublisher=LMDash
VersionInfoVersion={#PackageVersion}
UninstallDisplayName=LMDash
UninstallDisplayIcon={app}\LMDash.exe
DefaultDirName={localappdata}\Programs\LMDash
DefaultGroupName=LMDash
DisableProgramGroupPage=yes
DirExistsWarning=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible and not arm64
ArchitecturesInstallIn64BitMode=x64compatible and not arm64
; Technical floor, not a claim of supported or physically qualified desktops.
MinVersion=10.0.26100
AppMutex=Global\LMDash.Windows.Running.v1
CloseApplications=no
RestartApplications=no
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
OutputBaseFilename={#OutputStem}
#ifdef ReleaseSign
SignTool=lmdash
SignedUninstaller=yes
SignedUninstallerDir=.
#endif

[Messages]
SetupAppRunningError=%1 is running.%n%nChoose Quit LMDash from the LMDash notification-area icon, then click OK to continue or Cancel to exit.
UninstallAppRunningError=%1 is running.%n%nChoose Quit LMDash from the LMDash notification-area icon, then click OK to continue or Cancel to exit.

[Files]
Source: "{#BundleDir}\LMDash.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BundleDir}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{userprograms}\LMDash"; Filename: "{app}\LMDash.exe"; WorkingDir: "{app}"

[InstallDelete]
; PrepareToInstall checks ownership and refuses linked targets before this runs.
Type: filesandordirs; Name: "{app}\_internal"

[Code]
const
  PackageGateName = 'Global\LMDash.Windows.PackageGate.v1';
  PackageVersion = '{#PackageVersion}';
  SourceRevision = '{#SourceRevision}';
  PackageKey = 'Software\LMDash\WindowsPackage';
  FloorValue = 'VersionAndRevision';
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#AppGuid}_is1';
  ErrorAlreadyExists = 183;
  ErrorFileNotFound = 2;
  ErrorPathNotFound = 3;
  ReparsePoint = $400;
  InvalidAttributes = $FFFFFFFF;

var
  PackageGateHandle: THandle;

function CreateMutexW(Attributes: LongWord; InitialOwner: BOOL; Name: String): THandle;
  external 'CreateMutexW@kernel32.dll stdcall';
procedure SetLastError(Code: LongWord);
  external 'SetLastError@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';
function GetFileAttributesW(Name: String): LongWord;
  external 'GetFileAttributesW@kernel32.dll stdcall';

procedure ReportBlocked(const Reason: String);
begin
  Log(Reason);
  SuppressibleMsgBox(Reason, mbError, MB_OK, IDOK);
end;

function ReservePackageGate: Boolean;
var
  Handle: THandle;
  Status: Integer;
begin
  { CreateMutex is atomic; its existence is the reservation, not thread ownership. }
  SetLastError(0);
  Handle := CreateMutexW(0, False, PackageGateName);
  Status := DllGetLastError;
  Result := (Handle <> 0) and (Status <> ErrorAlreadyExists);
  if Result then begin
    { Do not close an accepted reservation in Deinitialize: the OS closes it at exit. }
    PackageGateHandle := Handle;
  end else begin
    if Handle <> 0 then
      CloseHandle(Handle);
    ReportBlocked('Cannot change LMDash while it is running or another installer is active. ' +
      'Choose Quit LMDash from the notification-area icon, close any other LMDash setup window, and try again.');
  end;
end;

function CheckVersionFloor: String;
var
  Stored, PreviousVersion, PreviousRevision: String;
  Divider, Order: Integer;
  Previous, Incoming: Int64;
begin
  Result := 'The saved LMDash installer version cannot be verified. No files were changed.';
  if not RegQueryStringValue(HKCU64, PackageKey, FloorValue, Stored) then begin
    if not RegKeyExists(HKCU64, PackageKey) and not RegKeyExists(HKCU64, UninstallKey) then
      Result := '';
    exit;
  end;
  Divider := Pos('|', Stored);
  if Divider = 0 then
    exit;
  PreviousVersion := Copy(Stored, 1, Divider - 1);
  PreviousRevision := Copy(Stored, Divider + 1, Length(Stored));
  if not StrToVersion(PreviousVersion, Previous) or not StrToVersion(PackageVersion, Incoming) then
    exit;
  if (VersionToStr(Previous) <> PreviousVersion) or (Length(PreviousRevision) <> Length(SourceRevision)) then
    exit;
  Order := ComparePackedVersion(Previous, Incoming);
  if (Order > 0) or ((Order = 0) and (PreviousRevision <> SourceRevision)) then begin
    Result := 'This installer cannot replace the newer or different LMDash build recorded for this user (' +
      PreviousVersion + '). Use that version or a later LMDash installer.';
    exit;
  end;
  Result := '';
end;

function InitializeSetup: Boolean;
var
  Reason: String;
begin
  Result := ReservePackageGate;
  if not Result then
    exit;
  Reason := CheckVersionFloor;
  Result := Reason = '';
  if not Result then
    ReportBlocked(Reason);
end;

function SafePath(const Path: String): Boolean;
var
  Current, Parent: String;
  Attributes: LongWord;
  Status: Integer;
begin
  Result := False;
  Current := RemoveBackslashUnlessRoot(Path);
  repeat
    Attributes := GetFileAttributesW(Current);
    Status := DllGetLastError;
    if Attributes = InvalidAttributes then begin
      if (Status <> ErrorFileNotFound) and (Status <> ErrorPathNotFound) then
        exit;
    end else if (Attributes and ReparsePoint) <> 0 then
      exit;
    Parent := RemoveBackslashUnlessRoot(ExtractFileDir(Current));
    if (Parent = '') or (CompareText(Parent, Current) = 0) then
      break;
    Current := Parent;
  until False;
  Result := True;
end;

function CheckPrivateTree(const Path: String): Boolean;
var
  Entry: TFindRec;
begin
  Result := False;
  if not FindFirst(AddBackslash(Path) + '*', Entry) then
    exit;
  try
    repeat
      if (Entry.Name <> '.') and (Entry.Name <> '..') then begin
        if (Entry.Attributes and ReparsePoint) <> 0 then
          exit;
        if ((Entry.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0) and
            not CheckPrivateTree(AddBackslash(Path) + Entry.Name) then
          exit;
      end;
    until not FindNext(Entry);
  finally
    FindClose(Entry);
  end;
  Result := True;
end;

function InitializeUninstall: Boolean;
var
  PrivateDir: String;
begin
  { Check only after reserving the same interlock as Setup and the launcher. }
  Result := ReservePackageGate;
  if not Result then
    exit;
  PrivateDir := ExpandConstant('{app}\_internal');
  Result := SafePath(PrivateDir) and SafePath(ExpandConstant('{app}\LMDash.exe')) and
    (not DirExists(PrivateDir) or CheckPrivateTree(PrivateDir));
  if not Result then
    ReportBlocked('LMDash program files contain a linked or unreadable folder. ' +
      'Restore the original install folder before uninstalling. No files were removed.');
end;

function Overlaps(const A, B: String): Boolean;
var
  Left, Right: String;
begin
  Left := AddBackslash(A);
  Right := AddBackslash(B);
  Result := (CompareText(Copy(Left, 1, Length(Right)), Right) = 0) or
    (CompareText(Copy(Right, 1, Length(Left)), Left) = 0);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Target, Existing, PrivateDir, NewFloor, Readback: String;
  Registered: Boolean;
begin
  Result := CheckVersionFloor;
  if Result <> '' then
    exit;
  Target := RemoveBackslashUnlessRoot(ExpandFileName(WizardDirValue));
  PrivateDir := AddBackslash(Target) + '_internal';
  Registered := RegQueryStringValue(HKCU64, UninstallKey, 'InstallLocation', Existing);
  Result := 'Use a separate local LMDash program folder, not the profile or a linked path.';
  if Overlaps(Target, ExpandConstant('{localappdata}\LMDash')) or not SafePath(PrivateDir) or
      not SafePath(AddBackslash(Target) + 'LMDash.exe') then
    exit;
  Result := 'LMDash is already registered in another folder. Uninstall it before moving the program.';
  if (Registered and (CompareText(Target, RemoveBackslashUnlessRoot(Existing)) <> 0)) or
      (not Registered and RegKeyExists(HKCU64, UninstallKey)) then
    exit;
  Result := 'The selected folder contains unverified LMDash program files. Choose a new folder.';
  if FileExists(PrivateDir) or (not Registered and FileExists(AddBackslash(Target) + 'LMDash.exe')) or
      (DirExists(PrivateDir) and (not Registered or not CheckPrivateTree(PrivateDir))) then
    exit;
  { Reserve the version floor before file deletion. If setup is interrupted, rerun this exact
    installer or a newer one; an incomplete upgrade must not permit a profile downgrade. }
  Result := 'Could not save and read back the LMDash installer version for this user.';
  NewFloor := PackageVersion + '|' + SourceRevision;
  if not RegWriteStringValue(HKCU64, PackageKey, FloorValue, NewFloor) then
    exit;
  if not RegQueryStringValue(HKCU64, PackageKey, FloorValue, Readback) or (Readback <> NewFloor) then
    exit;
  Result := '';
end;

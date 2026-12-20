@echo off
setlocal
cd /d "%~dp0"

set "PY_EXE=.venv\Scripts\python.exe"
if not exist "%PY_EXE%" set "PY_EXE=python"

set "NO_PAUSE=0"
set "BUMP_MODE=patch"
for %%A in (%*) do (
  if /I "%%~A"=="--no-pause" set "NO_PAUSE=1"
  if /I "%%~A"=="--no-bump" set "BUMP_MODE=none"
  if /I "%%~A"=="--minor" set "BUMP_MODE=minor"
  if /I "%%~A"=="--major" set "BUMP_MODE=major"
)

"%PY_EXE%" -c "import json, pathlib, re; vf=pathlib.Path('VERSION'); cur=(vf.read_text().strip() if vf.exists() else '1.6.1'); parts=[int(x) for x in cur.split('.')]; parts=(parts+[0,0,0])[:3]; m='%BUMP_MODE%'; parts=([parts[0]+1,0,0] if m=='major' else ([parts[0],parts[1]+1,0] if m=='minor' else ([parts[0],parts[1],parts[2]+1] if m=='patch' else parts))); nv='.'.join(str(x) for x in parts); vf.write_text(nv+'\n', encoding='utf-8'); [mp.write_text(json.dumps({**json.loads(mp.read_text(encoding='utf-8')), 'version': nv}, indent=2)+'\n', encoding='utf-8') for mp in (pathlib.Path('extension/chrome_extension/manifest.json'), pathlib.Path('mcpb/manifest.json')) if mp.is_file()]; iss=pathlib.Path('installer/ChatContextSetup.iss'); q=chr(34); iss.write_text(re.sub(r'(#define\s+MyAppVersion\s+'+q+r')[^'+q+r']+('+q+r')', lambda mo: mo.group(1)+nv+mo.group(2), iss.read_text(encoding='utf-8')), encoding='utf-8') if iss.is_file() else None"
if errorlevel 1 goto :err

set /p NEW_VER=<VERSION

echo [1/2] Packing v%NEW_VER% MCP skill pack...
"%PY_EXE%" -c "import zipfile, pathlib; v='%NEW_VER%'; root=pathlib.Path('mcp_skill_pack'); skip_parts={'chat-context-vft-research'}; out=f'chat_context_mcp_pack_v{v}.zip'; zf=zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED); files=sorted(p for p in root.rglob('*') if p.is_file() and not (set(p.parts)&skip_parts)); [zf.write(p, p.relative_to(root).as_posix()) for p in files]; zf.write('VERSION', 'VERSION'); zf.close(); print(f'  Packed {len(files)+1} files -> {out} ({pathlib.Path(out).stat().st_size:,} bytes)')"
if errorlevel 1 goto :err

echo [2/2] Packing v%NEW_VER% full release...
"%PY_EXE%" -c "import zipfile, pathlib; v='%NEW_VER%'; dirs=['ctx','ui','extension','mcp_skill_pack','docs','tests','installer','mcpb']; root_files=['VERSION','README.md','requirements.txt','config.example.json','setup_sync.py','start_chat_context.bat','.gitignore']; skip={'__pycache__','.DS_Store','Thumbs.db','plugins','chat-context-vft-research'}; skip_rel={'ctx/timeline.py','ui/timeline.html'}; files=[]; [files.append(pathlib.Path(f)) for f in root_files if pathlib.Path(f).is_file()]; [files.extend(p for p in pathlib.Path(d).rglob('*') if p.is_file() and not (set(p.parts)&skip) and p.as_posix() not in skip_rel and p.suffix not in {'.pyc','.pyo','.sqlite','.db','.zip'}) for d in dirs if pathlib.Path(d).is_dir()]; files=sorted(set(files)); out=f'chat_context_release_v{v}.zip'; zf=zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED); [zf.write(p, p.as_posix()) for p in files]; zf.close(); print(f'  Packed {len(files)} files -> {out} ({pathlib.Path(out).stat().st_size:,} bytes)')"
if errorlevel 1 goto :err

echo Done! Built version v%NEW_VER%.
if "%NO_PAUSE%"=="0" pause
exit /b 0

:err
echo Build failed with exit code %errorlevel%.
if "%NO_PAUSE%"=="0" pause
exit /b 1

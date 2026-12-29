@echo off
setlocal

rem The rFactor 2 SDK headers (InternalsPlugin.hpp, PluginObjects.hpp) are
rem Studio 397's and not in this repository. The first folder holding both:
rem   1. RF2_SDK_DIR, if set
rem   2. the default Steam folder
rem   3. the sdk folder in this repository
set "SDK="
if defined RF2_SDK_DIR call :try_sdk "%RF2_SDK_DIR%"
if not defined SDK call :try_sdk "C:\Program Files (x86)\Steam\steamapps\common\rFactor 2\Support\Tools\Plugins"
if not defined SDK call :try_sdk "%~dp0..\sdk"
if not defined SDK goto no_sdk
echo SDK headers: "%SDK%"

call "C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\VC\Auxiliary\Build\vcvars64.bat"

rem vcvars changes the working directory, so anchor back to this script's folder.
cd /d "%~dp0"

if not exist build mkdir build

rem Stamp the build version (YY.MM.DD.<build of day>) into src/Version.h.
rem Non-fatal: a missing Python must not stop the build, it just leaves the
rem previous header in place.
python "%~dp0tools\genversion.py"

cd build

cl.exe /nologo /EHsc /std:c++17 /LD /O2 /I"%SDK%" ^
  ..\src\Plugin.cpp ^
  ..\src\Telemetry.cpp ^
  ..\src\Frames.cpp ^
  ..\src\Log.cpp ^
  /Fe:rF2SkrTelemetry.dll ^
  /link user32.lib kernel32.lib cabinet.lib
if errorlevel 1 exit /b 1

cd ..
echo.
echo Build finished. Check build\rF2SkrTelemetry.dll
exit /b 0

:no_sdk
echo InternalsPlugin.hpp and PluginObjects.hpp were not found. Copy both into
echo the sdk folder, or set RF2_SDK_DIR to the folder they are in. See README.md.
exit /b 1

:try_sdk
if not exist "%~1\InternalsPlugin.hpp" exit /b 0
if not exist "%~1\PluginObjects.hpp" exit /b 0
set "SDK=%~f1"
exit /b 0

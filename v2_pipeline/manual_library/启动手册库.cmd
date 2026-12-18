@echo off
setlocal
pushd "%~dp0..\.."
python -m v2_pipeline.manual_library desktop %*
if errorlevel 1 pause
popd
endlocal

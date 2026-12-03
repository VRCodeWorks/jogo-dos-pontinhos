@echo off
rem Abre o Jogo dos Pontinhos. De dois cliques neste arquivo.
rem Fechar esta janela (no X) encerra o jogo e libera a porta.
cd /d "%~dp0"
set PORT=8080
if not "%~1"=="" set PORT=%~1
title Jogo dos Pontinhos - porta %PORT%

rem Se um jogo antigo (python) ainda estiver usando a porta, encerra ele.
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":%PORT% .*LISTENING"') do (
  tasklist /fi "pid eq %%p" | findstr /i "python" >nul && (
    echo Encerrando jogo antigo que estava na porta %PORT%...
    taskkill /f /pid %%p >nul
  )
)

python pontinhos4.py %PORT%
pause

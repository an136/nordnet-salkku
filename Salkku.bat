@echo off
rem Salkku - kaksoisnapsauta avataksesi ohjelman.
cd /d "%~dp0"
if not "%~1"=="" goto console
rem Ilman argumentteja: ikkunaton pythonw, ettei komentoikkuna jaa auki.
rem Ei erillista tarkistusajoa (se hidasti kaynnistysta ~0,1 s): puuttuvasta
rem PySide6:sta ohjelma kertoo omassa ilmoitusikkunassaan, ja puuttuvasta
rem pythonw:sta Windows nayttaa oman virheikkunansa.
start "" pythonw main.py
exit /b 0
:console
python main.py %*
if errorlevel 1 pause

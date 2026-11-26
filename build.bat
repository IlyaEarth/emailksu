@echo off
chcp 65001 >nul
title Сборка YandexDrafts.exe
echo === Сборка YandexDrafts.exe ===
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ОШИБКА] Python не найден.
    echo Для Windows 7/8 скачайте Python 3.8.10: https://www.python.org/downloads/release/python-3810/
    echo Для Windows 10/11 подойдёт любой: https://www.python.org/downloads/
    echo При установке обязательно поставьте галочку "Add python.exe to PATH"!
    echo.
    pause
    exit /b 1
)

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)"
if errorlevel 1 (
    echo [ОШИБКА] Нужен Python 3.8 или новее.
    echo Для Windows 7/8 скачайте Python 3.8.10: https://www.python.org/downloads/release/python-3810/
    pause
    exit /b 1
)

python -c "import sys; print('Используется Python', sys.version.split()[0])"
echo.
echo Устанавливаю зависимости...
python -m pip install --upgrade pip >nul
python -m pip install pyinstaller openpyxl
if errorlevel 1 (
    echo [ОШИБКА] Не удалось установить зависимости.
    pause
    exit /b 1
)

echo.
echo Собираю программу...
python -m PyInstaller --noconfirm --clean --onefile --windowed --name "YandexDrafts" yandex_drafts_app.py
if errorlevel 1 (
    echo [ОШИБКА] Сборка не удалась.
    pause
    exit /b 1
)

echo.
echo === Готово! Файл программы: dist\YandexDrafts.exe ===
echo Его можно скопировать куда угодно и запускать двойным кликом.
echo.
pause

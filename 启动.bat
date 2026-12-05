@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0"
title FlowCourse - 学习通刷课

echo.
echo   ============================================
echo      FlowCourse  ·  Flow for course
echo   ============================================
echo.

if not exist "requirements.txt" (
    echo   [错误] 没找到 requirements.txt
    echo   请把整个文件夹完整解压后再运行本文件。
    echo.
    pause
    exit /b 1
)

rem ---------- 1. 找 Python ----------
set "PYEXE="
if exist ".venv\Scripts\python.exe" (
    set "PYEXE=.venv\Scripts\python.exe"
    goto HAVE_PY
)

echo   [1/5] 检查 Python 环境...
where python >nul 2>nul
if not errorlevel 1 (
    set "PYEXE=python"
    goto MAKE_VENV
)
where py >nul 2>nul
if not errorlevel 1 (
    set "PYEXE=py -3"
    goto MAKE_VENV
)

echo.
echo   [错误] 这台电脑没有装 Python。
echo.
echo   请先安装 Python 3.10 或更高版本：
echo     https://www.python.org/downloads/
echo.
echo   安装时务必勾选 "Add Python to PATH"，装完再双击本文件。
echo.
pause
exit /b 1

:MAKE_VENV
echo         找到 Python，正在创建独立环境（只需一次）...
%PYEXE% -m venv .venv
if errorlevel 1 (
    echo   [错误] 创建虚拟环境失败。请重装 Python 并勾选 Add to PATH。
    pause
    exit /b 1
)
set "PYEXE=.venv\Scripts\python.exe"

:HAVE_PY
echo   [1/5] Python 就绪

rem ---------- 2. 装依赖 ----------
if not exist ".venv\.deps_ok" (
    echo   [2/5] 首次安装依赖，约需 1-3 分钟，请耐心等待...
    "%PYEXE%" -m pip install --upgrade pip >nul 2>nul
    "%PYEXE%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo.
        echo   [错误] 依赖安装失败，通常是网络问题。
        echo   可以试试国内镜像后重新运行：
        echo     pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple
        echo.
        pause
        exit /b 1
    )
    echo ok> ".venv\.deps_ok"
) else (
    echo   [2/5] 依赖已安装
)

rem ---------- 3. 配置文件 ----------
if not exist "config.ini" (
    if exist "config.example.ini" (
        copy "config.example.ini" "config.ini" >nul
        echo   [3/5] 已生成默认配置 config.ini
    )
) else (
    echo   [3/5] 配置文件就绪
)

rem ---------- 4. 浏览器 ----------
set "CHROME="
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set "CHROME=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if exist "%LocalAppData%\Google\Chrome\Application\chrome.exe" set "CHROME=%LocalAppData%\Google\Chrome\Application\chrome.exe"

if defined CHROME (
    echo   [4/5] 已检测到 Chrome
) else (
    echo   [4/5] 没找到 Chrome，正在下载（约 150MB，只需一次）...
    "%PYEXE%" -m playwright install chrome
    if errorlevel 1 (
        echo   [警告] 浏览器下载失败，刷视频会跑不起来。
        echo          可以手动安装 Chrome 后重新运行本文件。
    )
)

rem ---------- 5. 启动 ----------
echo   [5/5] 正在启动控制台...
echo.
echo   浏览器会自动打开 http://127.0.0.1:8766
echo   首次使用请按页面提示登录并选择要刷的课程。
echo.
echo   ** 关闭本窗口即停止程序 **
echo.

if /i "%~1"=="check" (
    echo   [check] 环境自检通过，未启动服务。
    exit /b 0
)

set FLOWCOURSE_OPEN_BROWSER=1
"%PYEXE%" dashboard.py

echo.
echo   程序已退出。若上方有红色报错，请截图反馈。
pause

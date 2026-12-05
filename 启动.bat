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
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import sys, venv; raise SystemExit(sys.version_info < (3, 10))" >nul 2>nul
    if not errorlevel 1 (
        set "PYEXE=py -3"
        goto MAKE_VENV
    )
)
where python >nul 2>nul
if not errorlevel 1 (
    python -c "import sys, venv; raise SystemExit(sys.version_info < (3, 10))" >nul 2>nul
    if not errorlevel 1 (
        set "PYEXE=python"
        goto MAKE_VENV
    )
)

echo.
echo   [错误] 没找到可用的 Python 3.10 或更高版本。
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
    "%PYEXE%" -m pip install --disable-pip-version-check --timeout 35 --upgrade pip >nul 2>nul
    "%PYEXE%" -m pip install --disable-pip-version-check --timeout 35 -r requirements.txt
    if errorlevel 1 (
        echo.
        echo   [错误] 依赖安装失败，通常是网络问题。
        echo   检查上面的错误后重试。本脚本只安装到项目的虚拟环境。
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
        if errorlevel 1 (
            echo   [错误] 无法写入 config.ini。请解压到你有写入权限的目录。
            pause
            exit /b 1
        )
        echo   [3/5] 已生成默认配置 config.ini
    )
) else (
    echo   [3/5] 配置文件就绪
)

rem ---------- 4. 浏览器 ----------
echo   [4/5] 控制台使用系统默认浏览器。
echo         Chromium 等浏览器依赖如有需要，请按 INSTALL.md 单独安装。

rem ---------- 5. 启动 ----------
echo   [5/5] 正在启动控制台...
echo.
echo   服务就绪后会自动打开引导页。实际地址会打印在下方。
echo   首次使用请按页面提示登录并选择要刷的课程。
echo.
echo   ** 关闭本窗口即停止程序 **
echo.

if /i "%~1"=="check" (
    echo   [check] 环境自检通过，未启动服务。
    exit /b 0
)

set "FLOWCOURSE_OPEN_BROWSER=1"
"%PYEXE%" -u dashboard.py
set "FLOWCOURSE_EXIT_CODE=%ERRORLEVEL%"

echo.
echo   程序已退出。若上方有红色报错，请截图反馈。
pause
exit /b %FLOWCOURSE_EXIT_CODE%

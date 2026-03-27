@echo off
chcp 65001 > nul
echo ==================================
echo   OAC PMO AI Agent - 啟動中
echo ==================================

where node >nul 2>&1
if %errorlevel% neq 0 (
    echo ❌ 找不到 Node.js，請先安裝：https://nodejs.org
    pause
    exit /b 1
)

echo 📦 安裝 Python 套件...
pip install -r requirements.txt -q

echo.
echo ✅ 啟動 Streamlit...
echo 📌 請開啟瀏覽器前往：http://localhost:8501
echo.
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
streamlit run app.py
pause

#!/bin/bash
# VM 啟動腳本 - 在 VM 上執行此腳本啟動 OAC PMO Agent
# 使用方式：bash start.sh

echo "=================================="
echo "  OAC PMO AI Agent - 啟動中"
echo "=================================="

# 檢查 Node.js
if ! command -v node &> /dev/null; then
    echo "❌ 找不到 Node.js，請先安裝：https://nodejs.org"
    exit 1
fi

# 檢查 Python
if ! command -v python3 &> /dev/null; then
    echo "❌ 找不到 Python 3，請先安裝"
    exit 1
fi

# 安裝 Python 依賴
echo "📦 安裝 Python 套件..."
pip install -r requirements.txt -q

echo ""
echo "✅ 啟動 Streamlit..."
echo "📌 請開啟瀏覽器前往：http://localhost:8501"
echo "   （若在遠端 VM，請使用 VM 的 IP：http://<VM_IP>:8501）"
echo ""
echo "按 Ctrl+C 停止服務"
echo "=================================="

streamlit run app.py

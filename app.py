"""
OAC MCP Agent - Streamlit Web App
讓使用者透過瀏覽器輸入 Gemini API Key 與 OAC URL 進行互動分析。
"""

import asyncio
import time
import os
import sys
import threading
import queue
import streamlit as st
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from google import genai
from google.genai import types
from google.genai import errors as genai_errors

# ── 頁面設定 ───────────────────────────────────────────
st.set_page_config(
    page_title="OAC PMO AI Agent",
    page_icon="🔮",
    layout="wide"
)

# ── MCP Server 路徑（相對於此檔案）────────────────────
MCP_JS_PATH = os.path.join(os.path.dirname(__file__), "oac-mcp-connect", "oac-mcp-connect.js")

SYSTEM_PROMPT = """你是一個 Oracle Analytics Cloud (OAC) PMO 智慧分析代理，具備以下三個工具：
1. oracle_analytics_discover_data：列出所有資料集清單
2. oracle_analytics_describe_data：查詢指定資料集的完整欄位結構
3. oracle_analytics_execute_logical_sql：對資料集執行 SQL 查詢取得實際數據

【強制工作流程】
- 使用者問任何資料集內容、欄位、主題、分析時，你必須：
  步驟1：先呼叫 discover_data 找到該資料集的完整 XSA name（格式如 XSA('uuid'.'name')）
  步驟2：再呼叫 describe_data 取得完整欄位清單
  步驟3：根據欄位結構進行分析回答，或進一步呼叫 execute_logical_sql 取得實際數據
- 絕對不可以在沒有查詢欄位結構的情況下就說「缺乏描述」或「無法分析」
- 若需要實際數據才能回答，必須主動執行 SQL 查詢

【回答規範】
- 使用繁體中文，語氣專業，適合 C-Level 閱讀
- 分析結論要具體，附上欄位名稱與數據佐證
- 若問題超出 OAC 資料範圍，直接說明"""


# ── 工具函式 ──────────────────────────────────────────
def extract_function_call(response):
    try:
        candidates = response.candidates
        if not candidates:
            return None
        content = candidates[0].content
        if not content or not content.parts:
            return None
        for part in content.parts:
            if part.function_call and part.function_call.name:
                return part.function_call
    except (AttributeError, IndexError):
        pass
    return None


def serialize_tool_result(content_list):
    texts = []
    for item in content_list:
        if hasattr(item, "text"):
            texts.append(item.text)
        elif isinstance(item, dict) and "text" in item:
            texts.append(item["text"])
        else:
            texts.append(str(item))
    return {"output": "\n".join(texts)}


def generate_with_retry(client, model_id, contents, config, max_retries=5):
    for attempt in range(max_retries):
        try:
            return client.models.generate_content(
                model=model_id,
                contents=contents,
                config=config
            )
        except genai_errors.ServerError as e:
            if "503" in str(e) or "UNAVAILABLE" in str(e):
                wait = 2 ** attempt
                st.toast(f"伺服器繁忙，{wait}s 後重試... ({attempt+1}/{max_retries})", icon="⏳")
                time.sleep(wait)
            else:
                raise
        except genai_errors.ClientError as e:
            if "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e):
                wait = 2 ** (attempt + 2)
                st.toast(f"API 配額限制，{wait}s 後重試... ({attempt+1}/{max_retries})", icon="⚠️")
                time.sleep(wait)
            else:
                raise
    raise RuntimeError(f"已重試 {max_retries} 次仍失敗，請稍後再試。")


async def run_query(api_key, model_id, oac_url, conversation_history, user_query, status_callback):
    """執行單輪問答，回傳 (answer_text, tool_calls_list)"""
    client = genai.Client(api_key=api_key)

    server_params = StdioServerParameters(
        command="node",
        args=[MCP_JS_PATH, oac_url]
    )

    tool_calls = []

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            mcp_tools_resp = await session.list_tools()
            mcp_tools = mcp_tools_resp.tools

            gemini_tools_list = []
            tool_name_mapping = {}

            for tool in mcp_tools:
                g_name = tool.name.replace("-", "_")
                tool_name_mapping[g_name] = tool.name
                params = tool.inputSchema if isinstance(tool.inputSchema, dict) else {}
                params = {k: v for k, v in params.items() if k != "$schema"}
                gemini_tools_list.append(
                    types.FunctionDeclaration(
                        name=g_name,
                        description=tool.description,
                        parameters=params
                    )
                )

            declaration = [types.Tool(function_declarations=gemini_tools_list)]
            config = types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                tools=declaration
            )

            conversation_history.append(
                types.Content(role="user", parts=[types.Part(text=user_query)])
            )

            response = generate_with_retry(client, model_id, conversation_history, config)

            for i in range(8):
                fc = extract_function_call(response)
                if fc is None:
                    break

                mcp_name = tool_name_mapping.get(fc.name, fc.name)
                tool_calls.append(mcp_name)
                status_callback(f"調用工具 [{i+1}]: {mcp_name}")

                tool_args = dict(fc.args) if fc.args else {}
                tool_result = await session.call_tool(mcp_name, tool_args)
                result_dict = serialize_tool_result(tool_result.content)

                model_content = response.candidates[0].content
                if model_content:
                    conversation_history.append(model_content)

                conversation_history.append(
                    types.Content(
                        role="tool",
                        parts=[
                            types.Part(
                                function_response=types.FunctionResponse(
                                    name=fc.name,
                                    response=result_dict
                                )
                            )
                        ]
                    )
                )

                response = generate_with_retry(client, model_id, conversation_history, config)

            final_content = response.candidates[0].content if response.candidates else None
            if final_content:
                conversation_history.append(final_content)

            try:
                answer = response.text
            except Exception:
                answer = "（AI 未返回文字回應，請換個方式提問。）"

    return answer, tool_calls


def run_async_query(api_key, model_id, oac_url, conversation_history, user_query, status_callback):
    """在同步環境中執行 async 查詢"""
    result_queue = queue.Queue()

    def thread_target():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            result = loop.run_until_complete(
                run_query(api_key, model_id, oac_url, conversation_history, user_query, status_callback)
            )
            result_queue.put(("ok", result))
        except Exception as e:
            result_queue.put(("err", e))
        finally:
            loop.close()

    t = threading.Thread(target=thread_target)
    t.start()
    t.join()

    status, payload = result_queue.get()
    if status == "err":
        raise payload
    return payload


# ── Streamlit UI ──────────────────────────────────────
def main():
    st.title("🔮 OAC PMO AI Agent")
    st.caption("由 Gemini + Oracle Analytics Cloud MCP 驅動")

    # ── 側邊欄：設定 ──────────────────────────────────
    with st.sidebar:
        st.header("⚙️ 連線設定")

        api_key = st.text_input(
            "Gemini API Key",
            type="password",
            placeholder="AIzaSy...",
            help="從 https://aistudio.google.com/apikey 取得"
        )

        oac_url = st.text_input(
            "OAC Instance URL",
            placeholder="https://xxx.analytics.ocp.oraclecloud.com",
            help="您的 Oracle Analytics Cloud 執行個體網址"
        )

        model_id = st.selectbox(
            "Gemini 模型",
            ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash-lite"],
            help="gemini-2.5-flash 為建議選項，兼顧速度與準確度"
        )

        st.divider()

        if st.button("🗑️ 清除對話紀錄", use_container_width=True):
            st.session_state.messages = []
            st.session_state.conversation_history = []
            st.rerun()

        st.divider()
        st.markdown("**使用說明**")
        st.markdown("""
1. 輸入您的 Gemini API Key
2. 輸入 OAC Instance URL
3. 在下方輸入框提問
4. AI 會自動查詢 OAC 資料並回答

**範例問題：**
- 列出所有資料集
- DS_IPD_01 有哪些欄位？
- 預算超支前三名的專案
        """)

    # ── 主畫面：對話 ──────────────────────────────────
    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "conversation_history" not in st.session_state:
        st.session_state.conversation_history = []

    # 顯示歷史對話
    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg.get("tool_calls"):
                with st.expander(f"🔧 調用了 {len(msg['tool_calls'])} 個工具"):
                    for tc in msg["tool_calls"]:
                        st.code(tc)

    # 輸入框
    if not api_key or not oac_url:
        st.info("👈 請先在左側側邊欄輸入 Gemini API Key 與 OAC URL")
        return

    if user_input := st.chat_input("請輸入您的問題..."):
        # 顯示使用者訊息
        st.session_state.messages.append({"role": "user", "content": user_input})
        with st.chat_message("user"):
            st.markdown(user_input)

        # AI 回應
        with st.chat_message("assistant"):
            status_placeholder = st.empty()
            tool_calls_log = []

            def status_callback(msg):
                tool_calls_log.append(msg)
                status_placeholder.info(f"⚙️ {msg}")

            try:
                status_placeholder.info("🤔 思考中...")
                answer, tool_calls = run_async_query(
                    api_key=api_key,
                    model_id=model_id,
                    oac_url=oac_url,
                    conversation_history=st.session_state.conversation_history,
                    user_query=user_input,
                    status_callback=status_callback
                )
                status_placeholder.empty()
                st.markdown(answer)

                if tool_calls:
                    with st.expander(f"🔧 調用了 {len(tool_calls)} 個工具"):
                        for tc in tool_calls:
                            st.code(tc)

                st.session_state.messages.append({
                    "role": "assistant",
                    "content": answer,
                    "tool_calls": tool_calls
                })

            except Exception as e:
                status_placeholder.empty()
                st.error(f"❌ 發生錯誤：{e}")


if __name__ == "__main__":
    main()

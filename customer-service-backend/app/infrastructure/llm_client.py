import os
import dotenv
from langchain.chat_models import init_chat_model

dotenv.load_dotenv()

llm = init_chat_model(
    model=os.getenv("LLM_MODEL"),
    # model_provider="openai",
    base_url=os.getenv("LLM_BASE_URL"),
    api_key=os.getenv("LLM_API_KEY"),
    temperature = 0,
    timeout = 120,
)


if __name__ == '__main__':
    res = llm.invoke("你好，请介绍一下自己")
    print(res)



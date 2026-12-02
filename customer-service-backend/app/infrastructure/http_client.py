"""
定义Http客户端
IO/网络传输使用异步
同步、异步
"""

import asyncio
from httpx import AsyncClient


http_client = AsyncClient(timeout=120,trust_env=False)


# http_client: AsyncClient | None = None
# def init_http_client():
#     global http_client
#
#     http_client = AsyncClient(timeout=120,trust_env=False)
#
#
# async def dispose_http_client():
#     await http_client.aclose()
#
#
# async def main():
#     init_http_client()
#
#     # response = await http_client.get(url="http://111.228.53.183:18081/orders/A20260410001")
#     response = await http_client.get(url="http://192.168.200.125:18081/orders/A20260410001")
#
#
#     print(response)

# 异步调用 get方法
async def get_http_client(url:str):

    result = await http_client.get(url=url)

    # 如果http_client 存在，将其关闭
    if http_client is not None:
        await http_client.aclose()

    return result

if __name__ == '__main__':
    res = asyncio.run(get_http_client("http://192.168.200.10:18081/products/SKU10001"))
    print(res.json())
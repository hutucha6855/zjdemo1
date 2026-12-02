# from sentry_sdk.integrations.openai_agents.spans import execute_tool
#
#
# async def agent_loop(messages,tools,max_rounds=5):
#     for message in messages:
#         for _ in range(max_rounds):
#             res = await llm(message,tools)
#             if not res.tool_calls:
#                 return res
#             messages.append(res)
#             for call in res.tool_calls:
#                 try:
#                     result = await execute_tool(call.name, call.args, call.kwargs)
#                 except Exception as e:
#                     result = {}
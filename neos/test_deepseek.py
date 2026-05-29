from openai import OpenAI

client = OpenAI(
    api_key="sk-8a7ded52efa54a83a7ac7cd01787d3e1",
    base_url="https://api.deepseek.com"
)

resp = client.chat.completions.create(
    model="deepseek-chat",
    messages=[
        {"role": "user", "content": "分析这份 AppSAT 实验结果，并给出下一轮策略"}
    ],
    temperature=0.2
)

print(resp.choices[0].message.content)

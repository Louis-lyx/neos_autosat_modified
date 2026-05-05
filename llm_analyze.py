import pandas as pd
from openai import OpenAI

client = OpenAI(
    api_key="sk-8a7ded52efa54a83a7ac7cd01787d3e1",
    base_url="https://api.deepseek.com"
)

df = pd.read_csv("appsat_summary.csv")
prompt = open("llm_strategy_prompt.txt", "r", encoding="utf-8").read()

full_prompt = prompt + "\n\n下面是实验CSV数据：\n" + df.to_csv(index=False)

resp = client.chat.completions.create(
    model="deepseek-chat",
    messages=[
        {"role": "user", "content": full_prompt}
    ],
    temperature=0.2
)

print(resp.choices[0].message.content)

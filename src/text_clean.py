#!/usr/bin/env python3
"""把 pi 回复文本清洗成适合 TTS 播报的纯文本。"""
import re


def clean_markdown(text, max_len=400):
    if not text:
        return ""
    # 有些模型（如 deepseek-flash）偶尔把原生工具调用标记漏进正文，形如：
    #   <｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="bash">…
    # 这是解析失败的残留，必须从首个标记处整段截掉，否则会被 TTS 原样念出来。
    text = re.split(r"<[｜|]{1,2}|[｜|]{2}DSML|DSML[｜|]{2}", text)[0]
    # 代码块整体略过
    text = re.sub(r"```.*?```", "（代码略）", text, flags=re.S)
    # 行内代码去掉反引号
    text = re.sub(r"`([^`]*)`", r"\1", text)
    # 图片去掉
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    # 链接 [文字](url) -> 文字
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    # 删除表格分隔行（如 |--|--| 或 |:--:|--:|）
    text = re.sub(r"^\s*\|[\s\-:|]+\|\s*$", "", text, flags=re.M)
    # 表格分隔线 | 变逗号
    text = re.sub(r"\|", "，", text)
    # 去掉标题/列表/引用等行首符号
    text = re.sub(r"^[#>\-\*\+\s]+", "", text, flags=re.M)
    # 去掉加粗/斜体/删除线符号
    text = re.sub(r"\*\*?|__|~~", "", text)
    # 去掉 emoji 等不可朗读字符
    text = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", "", text)
    # 合并空白，换行转句号
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n+", "。", text)
    text = re.sub(r"。+", "。", text)
    text = text.strip(" 。，,;；、\n")
    if len(text) > max_len:
        text = text[:max_len] + "……后面省略"
    return text


if __name__ == "__main__":
    import sys
    sample = """# 结果
- 今天**天气**很好 [链接](http://x.com)
```python
print(1)
```
| 项 | 值 |
|--|--|
| a | 1 |
✅ 完成 😀
"""
    print("原文:\n", sample)
    print("清洗后:\n", clean_markdown(sys.argv[1] if len(sys.argv) > 1 else sample))

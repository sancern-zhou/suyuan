---
name: office-document-reading
description: 在对话里直接读取 Word 与 PPT 文档并回答、摘录或整理，区分轻量阅读与需要 DAG 办公节点的格式化制作和批量加工。
plugin: office_reader
required_tools:
  - read_docx
  - read_pptx
aliases:
  - 读文档
  - 办公文档摘录
---

# 办公文档阅读

轻量阅读直接做，不要为读一份文档去委派子 Agent：委派的冷启动和结果回传比阅读本身更慢。

1. 用户给的 Word 用 `read_docx`、PPT 用 `read_pptx`，优先使用本轮附件和会话资源引用，不让用户重复上传。只有实际读到内容时才回答文档细节；读取失败要说明失败，不能凭文件名猜测内容。
2. 回答时给出对应文档名与位置（章节、页码或幻灯片序号），摘录保持原文含义。多份文档逐个读取后再合并结论，避免只读第一份就概括全部。
3. 需要改写格式、批量生成、套用模板或制作正式文档时，不要逐个文件在主会话里硬做：用 `run_agent_workflow` 组织 office 节点，把原始目标、文件、模板和验收要求完整交给它，主助手负责核对与交付。
4. `edit_file` 只用于纯文本文件的精确编辑，不用于修改 Word、Excel、PDF 二进制文档。

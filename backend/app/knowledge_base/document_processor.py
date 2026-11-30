"""
文档处理器

使用PyMuPDF快速解析PDF，使用Unstructured解析其他文档，LlamaIndex进行智能分块。
支持格式：PDF, DOCX, XLSX, PPTX, HTML, TXT, MD, CSV, JSON

分块策略：
- llm: LLM智能分块（默认，质量最高）
- sentence: 按句子边界分块
- semantic: 基于Embedding语义相似度分块
- markdown: 按Markdown标题层级分块
- hybrid: 多层级混合分块
- llm: LLM智能分块（最精准但较慢）
"""

import os
import json
import re
from typing import List, Dict, Any, Optional, Literal
from pathlib import Path
from enum import Enum
import structlog
from config.settings import settings
from app.services.llm_service import llm_service

logger = structlog.get_logger()

# 是否在日志中完整输出LLM返回内容/JSON片段（默认开启，便于排查分块解析问题）
LLM_CHUNK_LOG_FULL = os.getenv("LLM_CHUNK_LOG_FULL", "true").lower() == "true"


class LLMMode(str, Enum):
    """LLM分块模式"""
    ONLINE = "online"  # 线上API（DeepSeek/MiniMax/Mimo等）


# LLM分块的最大字符数限制（从.env配置读取）
# Keep individual JSON responses below the provider's output-token ceiling.  The
# previous 60k default routinely produced truncated JSON (max_tokens reached),
# which then caused the whole document to fall back to sentence chunking.
LLM_CHUNK_MAX_CHARS_ONLINE = int(os.getenv("LLM_CHUNK_MAX_CHARS_ONLINE", "30000"))
# Knowledge-base chunks contain source text plus JSON escaping and metadata.
# GPT-5.6 Luna officially supports 128K output and both production Flash
# candidates accept this request value. Keep it configurable so a
# future provider with a lower output cap can override it without code changes.
LLM_CHUNK_MAX_OUTPUT_TOKENS = int(os.getenv("LLM_CHUNK_MAX_OUTPUT_TOKENS", "128000"))

# 逐页判定：低于该字符数且页面无实质排版层的页视为无文本层（封面、扫描页、
# 仅含水印的页）。封面通常只有标准号，扫描页正文远比该值长。
PDF_PAGE_MIN_TEXT_CHARS = int(os.getenv("KNOWLEDGE_BASE_PDF_PAGE_MIN_TEXT_CHARS", "30"))

# 扫描件常见“有文本层但文本层是乱码”的坑：旧版扫描软件用 GBK 高位字节按 Latin-1
# 写入文本层（如 ° C 变成 `¡ã C`，℃ 变成 `¡æ`），页面上看是正常内容，但文本层
# 不可检索。这类页字符数足够，会被字符数阈值判为有效，从而静默跳过 OCR。
# × ÷ · £ ® 在老标准原件里合法（第×页、±、目录引导符、□ 复选项），必须排除，
# 否则目录页会被整页误判为乱码。
PDF_PAGE_MOJIBAKE_RATIO = float(os.getenv("KNOWLEDGE_BASE_PDF_MOJIBAKE_RATIO", "0.01"))
_MOJIBAKE_CHARS = frozenset(
    "¡¢¤¦§¨©ª«¬¯´µ¶¸¹º»¼½¾¿"
    "ÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞß"
    "àáâãäåæçèéêëìíîïðñòóôõöøùúûüýþÿ"
)


def _page_text_is_mojibake(
    text: str,
    ratio: float = PDF_PAGE_MOJIBAKE_RATIO,
    min_chars: int = PDF_PAGE_MIN_TEXT_CHARS,
) -> bool:
    """判断页面文本层是否为编码错乱的高置信乱码。

    只在乱码字符占比达到阈值时返回 True；正文里偶发的带音标字母、全角标点
    不会触发。调用方仍需确认该页有可 OCR 的图像层。
    """
    visible = re.sub(r"[\s\u3000]+", "", text or "")
    if len(visible) < min_chars:
        return False
    bad = sum(1 for ch in visible if ch in _MOJIBAKE_CHARS)
    return bad / len(visible) >= ratio


def _page_text_is_substantive(text: str, min_chars: int = PDF_PAGE_MIN_TEXT_CHARS) -> bool:
    """判断页面文本层是否包含可入库的正文。

    PDF 常出现同一文档内文本页与扫描页混合（例如正文有文本层、附件页是图片），
    以及整页只有下载站水印的情况。仅按整篇文档判断会让这些页静默丢内容。
    """
    stripped = (text or "").strip()
    if len(stripped) < min_chars:
        return False
    visible = re.sub(r"[\s\u3000]+", "", stripped)
    if len(visible) < min_chars:
        return False
    return not _page_text_is_mojibake(stripped, min_chars=min_chars)


def _table_text_is_substantive(table_text: str, min_cells: int = 2) -> bool:
    """判断 pdfplumber 提取出的表格是否真的带内容。

    矢量轮廓字或扫描页上，pdfplumber 只按线框识别出表格骨架，单元格全空
    （形如 ``| | | |``）。这种“表格”不代表该页有可用文本层，不能让页面
    跳过 OCR，否则整页内容会以空表格 + 空白的形式静默丢失。
    """
    content_cells = 0
    for line in (table_text or "").splitlines():
        if line.lstrip().startswith("[表格"):
            continue
        for cell in line.split("|"):
            if re.search(r"[0-9A-Za-z\u4e00-\u9fff]", cell):
                content_cells += 1
                if content_cells >= min_cells:
                    return True
    return False


class DocumentProcessor:
    """
    文档处理器

    使用 Unstructured 进行文档解析
    使用 LlamaIndex 进行智能分块
    """

    # 支持的文件类型
    SUPPORTED_TYPES = {
        ".pdf": "pdf",
        ".docx": "docx",
        ".doc": "doc",
        ".xlsx": "xlsx",
        ".xls": "xls",
        ".pptx": "pptx",
        ".ppt": "ppt",
        ".html": "html",
        ".htm": "html",
        ".txt": "txt",
        ".md": "markdown",
        ".csv": "csv",
        ".json": "json",
        ".xml": "xml",
        ".rtf": "rtf"
    }

    # Scanned-document OCR is handled by the configured multimodal model.  The
    # production default is the same vision-capable model used by the main LLM
    # route; it must not depend on a local Tesseract executable or on the
    # separate Bailian OCR endpoint.
    OCR_PROVIDER = os.getenv("KNOWLEDGE_BASE_OCR_PROVIDER", "doubao").strip().lower()
    OCR_MODEL = os.getenv(
        "KNOWLEDGE_BASE_OCR_MODEL",
        getattr(settings, "doubao_model", "gpt-5.6-luna"),
    ).strip()
    OCR_MAX_CONCURRENT = int(os.getenv("OCR_MAX_CONCURRENT", "2"))
    OCR_TIMEOUT = int(os.getenv("OCR_TIMEOUT", "120"))
    
    def __init__(self):
        self._unstructured = None
        self._embedding_model = None


    def _extract_tables_with_pdfplumber(self, file_path: str) -> List[str]:
        """使用 pdfplumber 从 PDF 中提取表格"""
        try:
            import pdfplumber
            
            tables_text = []
            with pdfplumber.open(file_path) as pdf:
                for page_num, page in enumerate(pdf.pages):
                    page_tables = page.extract_tables()
                    for table_idx, table in enumerate(page_tables):
                        if not table:
                            continue
                        
                        # 将表格转换为文本格式
                        rows = []
                        for row in table:
                            # 清理单元格内容
                            cells = []
                            for cell in row:
                                if cell is None:
                                    cells.append("")
                                else:
                                    # 移除换行符，保持单元格内容在一行
                                    cells.append(str(cell).replace('\n', ' ').strip())
                            rows.append(' | '.join(cells))
                        
                        table_text = '\n'.join(rows)
                        if table_text.strip():
                            tables_text.append(f"[表格 - 第{page_num+1}页]\n{table_text}")
            
            if tables_text:
                logger.info("pdfplumber_tables_extracted", table_count=len(tables_text))
            
            return tables_text
            
        except Exception as e:
            logger.warning("pdfplumber_extraction_failed", error=str(e))
            return []

    def _render_pdf_page(
        self,
        file_path: str,
        page_num: int,
        scale: float = 2.0,
    ) -> bytes:
        """渲染单页为 PNG 字节。

        逐页渲染而不是一次性转全部页，避免长文档（数百页）在内存里驻留整份
        图片列表。
        """
        import fitz  # PyMuPDF

        with fitz.open(file_path) as doc:
            page = doc[page_num]
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale))
            return pix.tobytes("png")

    def _pdf_page_count(self, file_path: str) -> int:
        import fitz  # PyMuPDF

        with fitz.open(file_path) as doc:
            return doc.page_count

    # OCR 提示词（共享多模态模型）
    OCR_PROMPT_DEFAULT = """完整识别当前页面，并按页面视觉布局恢复可阅读的 Markdown 文本。

内容保真要求：
1. 保留所有正文、标题、条款号、列表项、表名、图名、注释、数值、单位、变量和公式；禁止总结、概括、改写、删减或补充原文信息。
2. 只依据图片中能够看清的内容校正 OCR 识别错误；无法确认的字符保持原样或标记为〔无法辨认〕，不得猜测。

版式与公式校正要求：
3. 按正常阅读顺序重建段落。修复因 PDF/OCR 排版造成的错误断行，尤其不得让一个汉字、一个英文字母、一个数字或一个公式符号单独占一行；标题、真实分段、列表和表格换行除外。
4. 合并被拆开的英文单词、化学式、上下标和单位，例如将分行的“NO2”与“-”恢复为同一个表达式；不得改变字符、数值、正负号、上下标含义或单位。
5. 数学公式和化学式按图片校正结构，并使用标准 LaTeX：行内公式用 $...$，独立公式用 $$...$$；准确保留分式、根号、上下标、希腊字母、运算符、公式编号及变量大小写。
6. 表格恢复为 Markdown 表格，保持表名、表头、行列对应关系、每个单元格、单位和注释完整；无法可靠判断合并单元格时，优先保留全部文字，不要臆造对应关系。
7. 删除重复页眉页脚和独立页码，不要输出 ``` 代码块标记，也不要解释处理过程。"""
    
    async def _call_ocr_api_single(
        self,
        image_bytes: bytes,
        page_num: int,
        prompt: str = None,
        max_retries: int = 3
    ) -> tuple:
        """
        调用多模态模型处理单张图片。

        The image is sent through the shared LLM service so the configured
        provider/model (by default ``doubao/gpt-5.6-luna``) is used.  This is
        intentionally separate from the legacy Bailian OCR helper: the
        knowledge-base scan path must use the same multimodal model as the
        rest of the application.

        Args:
            image_bytes: 图片字节数据
            page_num: 页码
            prompt: 提示词
            max_retries: 最大重试次数

        Returns:
            (page_num, extracted_text)
        """
        import base64
        import asyncio
        
        # 使用默认的 OCR 提示词
        if prompt is None:
            prompt = self.OCR_PROMPT_DEFAULT
        
        base64_image = base64.b64encode(image_bytes).decode("ascii")
        
        for attempt in range(max_retries):
            try:
                with llm_service.use_provider_model(self.OCR_PROVIDER, self.OCR_MODEL):
                    response = await llm_service.chat_anthropic(
                        messages=[
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "image",
                                        "source": {
                                            "type": "base64",
                                            "media_type": "image/png",
                                            "data": base64_image,
                                        },
                                    },
                                    {"type": "text", "text": prompt},
                                ],
                            }
                        ],
                        max_tokens=7000,
                        temperature=0.1,
                        system=(
                            "你是知识库扫描文档 OCR 与版式恢复助手。以页面图像为唯一依据，完整转写并修复明显的错误断行、"
                            "表格错位和公式排版；保持所有原文信息、数值和符号不变，禁止总结、改写、删减或猜测。直接输出结果，不要解释。"
                        ),
                    )
                content = "\n".join(
                    str(getattr(block, "text", ""))
                    for block in response.get("content", [])
                    if getattr(block, "type", None) == "text"
                ).strip()
                if not content:
                    raise RuntimeError("multimodal OCR returned no text")
                content = self._clean_repeated_substrings(content)
                logger.debug(
                    "ocr_page_success",
                    page_num=page_num,
                    content_length=len(content),
                    provider=self.OCR_PROVIDER,
                    model=self.OCR_MODEL,
                )
                return (page_num, content)
                    
            except Exception as e:
                if attempt < max_retries - 1:
                    logger.warning("ocr_retrying", page_num=page_num, attempt=attempt + 1, error=str(e))
                    await asyncio.sleep(2 * (attempt + 1))
                    continue
                logger.warning("ocr_failed", page_num=page_num, error=str(e), error_type=type(e).__name__)
                return (page_num, f"[OCR失败: {str(e)} - 第{page_num + 1}页]")
        
        return (page_num, f"[OCR失败: 重试{max_retries}次后仍失败 - 第{page_num + 1}页]")

    def _clean_repeated_substrings(self, text: str) -> str:
        """清理视觉模型偶尔产生的重复子串。"""
        n = len(text)
        if n < 8000:
            return text
            
        for length in range(2, n // 10 + 1):
            candidate = text[-length:]
            count = 0
            i = n - length
            
            while i >= 0 and text[i:i + length] == candidate:
                count += 1
                i -= length
                
            if count >= 10:
                return text[:n - length * (count - 1)]
                
        return text

    async def _process_pdf_with_ocr(
        self,
        file_path: str,
        page_indices: Optional[List[int]] = None,
    ) -> Dict[int, str]:
        """
        使用共享多模态模型识别指定页（默认全部页）。

        Args:
            file_path: PDF 文件路径
            page_indices: 需要 OCR 的页（0 基），None 表示全部页

        Returns:
            {page_num: text}，按页返回，便于与文本层页合并
        """
        import asyncio
        
        # 1. 只渲染需要 OCR 的页，逐页转图避免长文档整份图片驻留内存
        targets = (
            list(range(self._pdf_page_count(file_path)))
            if page_indices is None
            else list(page_indices)
        )
        if not targets:
            logger.warning("pdf_no_pages", file_path=file_path)
            return {}
        
        logger.info("ocr_starting", page_count=len(targets), file_path=file_path)
        
        # 2. 使用信号量限制并发
        semaphore = asyncio.Semaphore(self.OCR_MAX_CONCURRENT)
        
        async def process_page(page_num: int):
            async with semaphore:
                img_bytes = await asyncio.to_thread(
                    self._render_pdf_page, file_path, page_num
                )
                return await self._call_ocr_api_single(img_bytes, page_num)
        
        # 3. 并发调用 OCR
        results = await asyncio.gather(*(process_page(page_num) for page_num in targets))
        
        # 4. 收集文本，跳过识别失败页（失败信息不能进入知识库内容）
        page_texts: Dict[int, str] = {}
        failed_pages: List[int] = []
        for page_num, text in results:
            if text and not text.startswith("[OCR"):
                page_texts[page_num] = text
            else:
                failed_pages.append(page_num + 1)
        
        logger.info(
            "ocr_completed",
            file_path=file_path,
            page_count=len(targets),
            success_pages=len(page_texts),
            failed_pages=failed_pages,
            content_length=sum(len(t) for t in page_texts.values()),
        )
        
        return page_texts

    def _get_unstructured(self):
        """延迟加载Unstructured"""
        if self._unstructured is None:
            from unstructured.partition.auto import partition
            self._unstructured = partition
        return self._unstructured

    def _get_embedding_model(self):
        """延迟加载Embedding模型（用于语义分块）：配置了远程服务则不再本地加载权重"""
        if self._embedding_model is None:
            from app.knowledge_base.remote_embedding import (
                RemoteEmbeddingModel,
                build_llama_index_embedding,
            )

            remote = RemoteEmbeddingModel.from_env()
            if remote is not None:
                self._embedding_model = build_llama_index_embedding(remote)
                logger.info(
                    "embedding_using_remote_service",
                    url=remote.api_url,
                    purpose="semantic_chunking",
                )
                return self._embedding_model

            from llama_index.embeddings.huggingface import HuggingFaceEmbedding

            local_path = os.getenv("BGE_M3_MODEL_PATH")
            if local_path and os.path.exists(local_path):
                self._embedding_model = HuggingFaceEmbedding(model_name=local_path)
            else:
                self._embedding_model = HuggingFaceEmbedding(model_name="BAAI/bge-m3")

        return self._embedding_model

    def get_file_type(self, file_path: str) -> Optional[str]:
        """
        获取文件类型

        Args:
            file_path: 文件路径

        Returns:
            文件类型字符串，不支持则返回None
        """
        ext = Path(file_path).suffix.lower()
        return self.SUPPORTED_TYPES.get(ext)

    def is_supported(self, file_path: str) -> bool:
        """检查文件是否支持"""
        return self.get_file_type(file_path) is not None

    async def parse(self, file_path: str) -> str:
        """
        解析文档

        Args:
            file_path: 文件路径

        Returns:
            提取的文本内容

        Raises:
            ValueError: 文件类型不支持
            Exception: 解析失败
        """
        import asyncio
        
        if not self.is_supported(file_path):
            raise ValueError(f"Unsupported file type: {Path(file_path).suffix}")
        
        file_ext = Path(file_path).suffix.lower()
        
        # PDF 文件特殊处理：逐页判定文本层，缺文本层的页走多模态 OCR
        if file_ext == ".pdf":
            page_texts, tables_by_page, graphic_pages = await asyncio.to_thread(
                self._try_fast_pdf_parse, file_path
            )
            # 只有真正可能含内容的页才 OCR：纯空白页（无文字、无图像、无矢量
            # 图形）调用多模态模型既浪费请求，也容易被模型凭空补出内容。
            # 空表格骨架不算有效文本层：矢量轮廓字/扫描页上 pdfplumber 只能
            # 提出空单元格，若因此跳过 OCR，整页正文与表格都会静默丢失。
            missing_pages = sorted(
                page_num
                for page_num, text in page_texts.items()
                if not _page_text_is_substantive(text)
                and not _table_text_is_substantive(tables_by_page.get(page_num, ""))
                and (page_num in graphic_pages or bool((text or "").strip()))
            )

            if missing_pages:
                logger.info(
                    "pdf_pages_missing_text_layer_using_multimodal_ocr",
                    file_path=file_path,
                    page_count=len(page_texts),
                    missing_page_count=len(missing_pages),
                    provider=self.OCR_PROVIDER,
                    model=self.OCR_MODEL,
                )
                ocr_texts = await self._process_pdf_with_ocr(file_path, missing_pages)
                for page_num, text in ocr_texts.items():
                    page_texts[page_num] = text

            content_parts = []
            for page_num in sorted(page_texts):
                text = (page_texts[page_num] or "").strip()
                if page_num in tables_by_page and _table_text_is_substantive(
                    tables_by_page[page_num]
                ):
                    text = "\n\n".join(
                        part for part in (text, tables_by_page[page_num]) if part
                    )
                if text:
                    content_parts.append(f"<!-- 第{page_num + 1}页 -->\n{text}")

            content = "\n\n".join(content_parts)

            # 部分 PDF（如 GB 3096-2008 的排版字体）文本层是全角 ASCII：
            # “ＧＢ３０９６”“７０”“４ａ类”会让 “GB 3096”“70” 等检索词完全命中不到。
            # 在解析出口统一归一化，对所有分块策略（llm/sentence 等）都生效；
            # 中文标点保留原样。
            content = self._normalize_fullwidth_ascii(content)
            # 国标编号用一字线（GB 3096—2008），归一化为半角连字符，
            # 让 “GB 3096-2008” 这类常见检索词能命中。
            content = self._normalize_dash_in_standard_numbers(content)

            logger.info(
                "document_parsed",
                file_path=file_path,
                page_count=len(page_texts),
                ocr_page_count=len(missing_pages),
                content_length=len(content),
                table_count=len(tables_by_page),
            )
            return content
        else:
            # 其他文件类型使用同步解析
            return await asyncio.to_thread(self._parse_sync, file_path)

    def _try_fast_pdf_parse(self, file_path: str) -> tuple:
        """
        尝试使用 fast 策略解析 PDF，按页返回文本层与表格。

        Returns:
            ({page_num: page_text}, {page_num: tables_text}, {page_num})：
            缺文本层的页文本为空串；第三个集合是含图像或矢量图形的页。
        """
        tables_by_page: Dict[int, str] = {}
        page_texts: Dict[int, str] = {}
        graphic_pages: set = set()

        try:
            import fitz  # PyMuPDF

            with fitz.open(file_path) as document:
                for page_num, page in enumerate(document):
                    page_texts[page_num] = page.get_text("text").strip()
                    if page.get_images() or page.get_drawings():
                        graphic_pages.add(page_num)
        except Exception as e:
            logger.warning("fast_pdf_parse_failed", error=str(e), file_path=file_path)
            page_texts = {page_num: "" for page_num in range(self._pdf_page_count(file_path))}
            graphic_pages = set(page_texts)

        # 整份 PDF 都没有可用文本层（纯扫描/矢量轮廓字）时，pdfplumber 只能
        # 提出空表格骨架，且逐页探测极慢（大文件可达数十分钟）。这类文档
        # 全部页都要 OCR，表格交给 OCR 还原，无需再跑表格提取。
        if not any(_page_text_is_substantive(text) for text in page_texts.values()):
            logger.info(
                "fast_pdf_skip_table_extraction_no_text_layer",
                file_path=file_path,
                page_count=len(page_texts),
            )
            return (page_texts, tables_by_page, graphic_pages)

        try:
            for table_text in self._extract_tables_with_pdfplumber(file_path):
                match = re.search(r"\[表格 - 第(\d+)页\]", table_text)
                if not match:
                    continue
                page_num = int(match.group(1)) - 1
                tables_by_page[page_num] = (
                    f"{tables_by_page[page_num]}\n\n{table_text}"
                    if page_num in tables_by_page
                    else table_text
                )
        except Exception as e:
            logger.warning("fast_pdf_table_parse_failed", error=str(e), file_path=file_path)

        return (page_texts, tables_by_page, graphic_pages)

    def _parse_sync(self, file_path: str) -> str:
        """同步解析文档（非 PDF 文件）"""
        # 纯文本/Markdown 直接读取，保留原始结构并避免加载重量级解析依赖
        if Path(file_path).suffix.lower() in (".md", ".txt"):
            content = Path(file_path).read_text(encoding="utf-8")
            logger.info(
                "document_parsed",
                file_path=file_path,
                element_count=1,
                content_length=len(content)
            )
            return content

        partition = self._get_unstructured()

        try:
            # 其他文件类型使用默认配置
            elements = partition(filename=file_path)
            content = self._process_elements(elements)
            
            logger.info(
                "document_parsed",
                file_path=file_path,
                element_count=len(elements),
                content_length=len(content)
            )

            return content

        except Exception as e:
            logger.error(
                "document_parse_failed",
                file_path=file_path,
                error=str(e)
            )
            raise

    def _process_elements(self, elements: list) -> str:
        """
        处理 Unstructured 提取的元素，转换为文本
        
        Args:
            elements: Unstructured 元素列表
            
        Returns:
            合并后的文本内容
        """
        content_parts = []
        for el in elements:
            el_type = type(el).__name__
            
            # 表格元素特殊处理
            if el_type == "Table":
                text = str(el).strip()
                # 只保留 pdfplumber 提取的表格（以 "[表格 - 第" 开头）
                # 过滤掉 unstructured 提取的混乱表格文本
                if text.startswith("[表格 - 第"):
                    content_parts.append(text)
                # unstructured 识别的表格跳过
            else:
                text = str(el).strip()
                if text:
                    content_parts.append(text)

        return "\n\n".join(content_parts)

    async def chunk(
        self,
        content: str,
        strategy: str = "llm",
        chunk_size: int = 1200,
        chunk_overlap: int = 100,
        filename: str = "",
        llm_mode: str = "online"
    ) -> List[Dict[str, Any]]:
        """
        文档分块

        Args:
            content: 文档内容
            strategy: 分块策略 (llm/sentence/semantic/markdown/hybrid)
            chunk_size: 分块大小（字符数）
            chunk_overlap: 分块重叠
            filename: 文件名（用于LLM分块的上下文生成）
            llm_mode: LLM模式，仅支持 "online"（线上API）

        Returns:
            分块列表 [{"id": str, "content": str, "metadata": dict, ...}, ...]
        """
        import asyncio
        
        # LLM策略需要异步调用
        if strategy == "llm":
            return await self.chunk_with_llm(content, chunk_size, filename, llm_mode)
        
        # 其他策略在线程池中执行同步分块
        return await asyncio.to_thread(
            self._chunk_sync, content, strategy, chunk_size, chunk_overlap
        )

    def _chunk_sync(
        self,
        content: str,
        strategy: str = "llm",
        chunk_size: int = 800,
        chunk_overlap: int = 100
    ) -> List[Dict[str, Any]]:
        """同步分块（非LLM策略）"""
        if not content.strip():
            return []

        try:
            from llama_index.core.node_parser import SentenceSplitter
            from llama_index.core import Document

            doc = Document(text=content)

            # 选择分块策略
            if strategy == "semantic":
                parser = self._create_semantic_parser()
            elif strategy == "markdown":
                parser = self._create_markdown_parser()
            elif strategy == "hybrid":
                parser = self._create_hybrid_parser()
            else:  # sentence (默认)
                parser = SentenceSplitter(
                    chunk_size=chunk_size,
                    chunk_overlap=chunk_overlap
                )

            nodes = parser.get_nodes_from_documents([doc])

            # 转换为标准格式
            chunks = []
            for i, node in enumerate(nodes):
                chunks.append({
                    "id": f"chunk_{i}",
                    "content": node.text,
                    "metadata": node.metadata or {},
                    "start_char": getattr(node, "start_char_idx", None),
                    "end_char": getattr(node, "end_char_idx", None)
                })

            avg_size = sum(len(c["content"]) for c in chunks) / len(chunks) if chunks else 0

            logger.info(
                "document_chunked",
                strategy=strategy,
                chunk_count=len(chunks),
                avg_chunk_size=round(avg_size, 1)
            )

            return chunks

        except Exception as e:
            logger.error(
                "document_chunk_failed",
                strategy=strategy,
                error=str(e)
            )
            raise

    # LLM分块并发数
    LLM_CHUNK_MAX_CONCURRENT = int(os.getenv("LLM_CHUNK_MAX_CONCURRENT", "3"))

    # LLM 分块允许清洗页眉页脚、页码、目录和乱码，但不得丢正文。低于该覆盖率
    # 视为模型静默删内容，改回确定性分块，避免整段条文/表格行消失。
    LLM_CHUNK_MIN_COVERAGE = float(
        os.getenv("LLM_CHUNK_MIN_COVERAGE", "0.85")
    )

    @staticmethod
    def _content_coverage(source: str, produced: str) -> float:
        """按字符多重集计算 source 内容被 produced 保留的比例。

        只统计字母、数字和汉字，忽略标点、空白与表格管道符，因此 LLM 把
        扁平表格重排成 Markdown 表格不会误判；而整行/整段被删除会被计入。
        """
        from collections import Counter

        def bag(text: str) -> Counter:
            return Counter(
                ch for ch in text if ch.isalnum() or "\u4e00" <= ch <= "\u9fff"
            )

        src = bag(source)
        total = sum(src.values())
        if total == 0:
            return 1.0
        out = bag(produced)
        kept = sum(min(count, out[ch]) for ch, count in src.items())
        return kept / total

    def _guard_segment_coverage(
        self,
        segment: str,
        chunks: List[Dict[str, Any]],
        segment_index: int,
        doc_context: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """校验 LLM 分块对原文的覆盖度，过低时退回确定性分块。

        模型被要求“保留全部正文”，但面对多列拼排的对照表等复杂版式时
        仍可能静默删掉整行。覆盖率低于阈值说明内容真的丢了，此时用句子
        分块保底，宁可粒度差也不能丢内容。
        """
        produced = "\n".join(str(c.get("content") or "") for c in chunks)
        coverage = self._content_coverage(segment, produced)
        if coverage >= self.LLM_CHUNK_MIN_COVERAGE:
            return chunks

        logger.warning(
            "llm_chunk_coverage_below_threshold",
            segment_index=segment_index,
            coverage=round(coverage, 3),
            threshold=self.LLM_CHUNK_MIN_COVERAGE,
            source_length=len(segment),
            chunk_count=len(chunks),
        )
        fallback = self._chunk_sync(segment, "sentence", 1200, 300)
        # 回退分块同样需要携带文档上下文与分段信息，否则上下文前缀增强会
        # 因缺少 doc_context 而静默丢掉“来源/主题”标注。
        for chunk in fallback:
            metadata = chunk.setdefault("metadata", {})
            metadata.setdefault("segment_index", segment_index)
            if doc_context is not None:
                metadata.setdefault("doc_context", doc_context)
        return fallback

    async def chunk_with_llm(
        self,
        content: str,
        chunk_size: int = 1200,
        filename: str = "",
        llm_mode: str = "online"
    ) -> List[Dict[str, Any]]:
        """
        使用线上LLM进行智能分块

        Args:
            content: 文档内容
            chunk_size: 目标分块大小（字符数，仅作参考）
            filename: 文件名（用于生成上下文）
            llm_mode: LLM模式，仅支持 "online"（线上API）

        Returns:
            分块列表（包含完整元数据）
        """
        if llm_mode != "online":
            raise ValueError(f"Unsupported LLM mode: {llm_mode}")
        if not content.strip():
            return []

        try:
            import asyncio

            max_chars = LLM_CHUNK_MAX_CHARS_ONLINE

            logger.info(
                "llm_chunking_started",
                llm_mode=llm_mode,
                max_chars=max_chars,
                content_length=len(content),
                filename=filename
            )
            
            # 判断是否需要分段
            needs_segmentation = len(content) > max_chars
            
            if needs_segmentation:
                # 需要分段：先生成文档上下文，再分段处理
                doc_context = await self._generate_doc_context_for_chunking(
                    content=content,
                    filename=filename,
                    llm_mode=llm_mode
                )
                
                segments = self._split_into_segments(content, max_chars)
                
                logger.info(
                    "document_segmented",
                    segment_count=len(segments),
                    doc_title=doc_context.get("title", "")
                )
                
                # 并发处理各segment
                semaphore = asyncio.Semaphore(self.LLM_CHUNK_MAX_CONCURRENT)
                
                async def process_segment(seg_idx: int, segment: str, retry_depth: int = 0):
                    try:
                        async with semaphore:
                            chunks = await self._llm_chunk_segment_with_context(
                                segment=segment,
                                chunk_size=chunk_size,
                                doc_context=doc_context,
                                segment_index=seg_idx,
                                total_segments=len(segments),
                                llm_mode=llm_mode
                            )
                    except Exception:
                        # A response may still hit the provider output limit.
                        # Retry the same content in smaller semantic windows,
                        # keeping LLM chunking instead of silently degrading
                        # the entire document to sentence boundaries.
                        retry_limit = 2
                        if retry_depth >= retry_limit or len(segment) <= 8000:
                            raise
                        smaller = self._split_into_segments(segment, max(8000, len(segment) // 2))
                        logger.warning(
                            "llm_chunk_segment_retry_split",
                            segment_index=seg_idx,
                            retry_depth=retry_depth + 1,
                            original_length=len(segment),
                            retry_segments=len(smaller),
                        )
                        nested_results = []
                        for part_idx, part in enumerate(smaller):
                            nested_results.append(await process_segment(
                                seg_idx * 100 + part_idx,
                                part,
                                retry_depth + 1,
                            ))
                        chunks = [chunk for _, result_chunks in nested_results for chunk in result_chunks]
                    chunks = self._guard_segment_coverage(segment, chunks, seg_idx, doc_context)
                    return (seg_idx, chunks)
                
                tasks = [process_segment(i, seg) for i, seg in enumerate(segments)]
                results = await asyncio.gather(*tasks)
                results.sort(key=lambda x: x[0])
                
                all_chunks = []
                for seg_idx, chunks in results:
                    for chunk in chunks:
                        chunk["id"] = f"chunk_{len(all_chunks)}"
                        chunk["metadata"]["segment_index"] = seg_idx
                        chunk["metadata"]["doc_context"] = doc_context
                        all_chunks.append(chunk)
            else:
                # 不需要分段：一次调用完成分块和上下文生成
                try:
                    all_chunks = await self._llm_chunk_single_pass(
                        content=content,
                        chunk_size=chunk_size,
                        filename=filename,
                        llm_mode=llm_mode
                    )
                    all_chunks = self._guard_segment_coverage(content, all_chunks, 0)
                except Exception:
                    # A single-pass response can also be truncated.  Re-enter
                    # the contextual segment path before considering any
                    # deterministic fallback.
                    logger.warning("llm_single_pass_retry_as_segments")
                    doc_context = await self._generate_doc_context_for_chunking(
                        content=content, filename=filename, llm_mode=llm_mode
                    )
                    retry_segments = self._split_into_segments(content, max(8000, len(content) // 2))
                    all_chunks = []
                    for seg_idx, segment in enumerate(retry_segments):
                        seg_chunks = await self._llm_chunk_segment_with_context(
                            segment=segment,
                            chunk_size=chunk_size,
                            doc_context=doc_context,
                            segment_index=seg_idx,
                            total_segments=len(retry_segments),
                            llm_mode=llm_mode,
                        )
                        all_chunks.extend(
                            self._guard_segment_coverage(segment, seg_chunks, seg_idx, doc_context)
                        )

            # LLM偶尔会把标准/附录合成大块，入库前按条款/表格边界做确定性细拆。
            all_chunks = self._split_large_chunks(all_chunks, max_size=max(1800, chunk_size))

            # 添加上下文前缀增强（Contextual Chunking）
            all_chunks = self._enhance_chunks_with_context_prefix(all_chunks, filename)

            avg_size = sum(len(c["content"]) for c in all_chunks) / len(all_chunks) if all_chunks else 0

            logger.info(
                "document_chunked_with_llm",
                llm_mode=llm_mode,
                chunk_count=len(all_chunks),
                avg_chunk_size=round(avg_size, 1),
                needs_segmentation=needs_segmentation
            )

            return all_chunks

        except Exception as e:
            logger.error("llm_chunk_failed", error=str(e), llm_mode=llm_mode)
            logger.warning("falling_back_to_sentence_chunking")
            return self._chunk_sync(content, "sentence", chunk_size, chunk_size // 4)

    async def _llm_chunk_single_pass(
        self,
        content: str,
        chunk_size: int,
        filename: str,
        llm_mode: str
    ) -> List[Dict[str, Any]]:
        """
        单次LLM调用完成分块和上下文生成（文档较短时使用）
        
        优点：只调用1次LLM，效率高
        """
        import httpx
        
        content = self._preprocess_content(content)
        
        if self._is_toc_content(content):
            logger.info("skipping_toc_content", content_length=len(content))
            return []
        
        # 构建prompt：同时提取文档信息和分块
        prompt = f"""分析并分块以下文档，用于知识库检索。

## 文件名
{filename}

## 文档内容
{content}

        ## 最高优先级：内容保真与版式校正
        - chunks.content 必须来自文档原文，完整保留正文信息和原有顺序。
        - 禁止总结、概括、释义、压缩、补充、推断或把多个条款重写成概要。
        - 不得省略任何正文段落、条款、定义、公式、数值、单位、注释、列表项或表格单元格。
        - 除下述明确允许清洗的内容外，所有正文必须且只能在某一个chunk中出现一次。
        - 允许清洗的内容仅限：纯目录、重复页眉页脚、独立页码，以及能够确定为解析噪声的乱码、重复字符和错误断行。
        - 无法确定是否属于噪声时必须保留，不要删除。
        - 允许且必须修复纯排版错误：合并段落内的错误断行、被逐字/逐字母拆行的文本、被拆开的英文单词、化学式、单位和上下标；不得借版式校正改变任何事实、措辞、字符、数值、符号或顺序。
        - 公式应在含义可由原文确定时恢复为标准 LaTeX（行内 $...$、独立 $$...$$），准确保留分式、根号、上下标、希腊字母、运算符、公式编号及变量大小写；无法确定结构时保留原始字符顺序，不得猜测。

        ## 任务
        1. 分析文档并提取标题、类型、主题等元数据；元数据不得替代正文。
        2. 在不改变原文内容的前提下校正版式并按语义边界分块，普通正文每块800-1500字符，最长不要超过1800字符；输出不得出现由解析错误造成的一个字/字母/数字/公式符号单独占一行。
        3. 技术标准/规范类文档优先按章节号、条款号、表号、公式号切分。
        4. 定义、适用范围、评价项目、分级标准、计算公式、限值表、附录应尽量独立成块；短条款必须保留，不能因长度不足删除。

        ## 表格处理规则（重要）
如果识别到表格内容（即使格式混乱），必须：
1. 必须将能够确定行列关系的表格整理成Markdown格式，同时完整保留表名、表头、每一行、每个单元格、单位和注释，不得归纳、合并或删减；无法可靠确定行列关系时保留全部原始文字和顺序，不得臆造，如：
   | 污染物 | 限值(mg/m³) | 监测方法 |
   |--------|------------|---------|
   | SO2 | 50 | HJ/T 57 |
2. 表格前的说明文字（如"表1 排放限值"）与表格合并为一个chunk
        3. type字段标记为"table"
        4. 表头必须完整，不能遗漏列
        5. 长表格可拆成多个chunk，但每个chunk必须重复表名和完整表头

        ## 输出要求（严格约束，务必遵守，否则系统将解析失败）
        你必须严格按照以下要求输出：
        1. 只输出一个完整的JSON对象，不要输出任何其他内容（包括思考过程、解释、Markdown代码块标记等）。
        2. 只可过滤纯目录、重复页眉页脚、独立页码和能够确定的解析噪声；禁止过滤、概括或改写正文。无法确定时保留原文。
        3. 不要在JSON前或后添加任何文字说明。
        4. 不要在JSON中加入注释。
        5. 直接输出JSON，不要用```json```包裹。
        6. **必须输出“严格JSON”**：所有字符串必须符合JSON转义规则。
           - 字符串里的换行必须写成 \\n（不要输出真实换行到引号内部）。
           - 字符串里的反斜杠必须写成 \\\\（特别是出现公式/LaTeX时，如 \\mu、\\mathrm、\\text）。
           - 字符串里的英文双引号必须转义为 \\"，或改用中文引号/书名号，避免破坏JSON。
{{
    "doc_context": {{
        "title": "文档完整标题（如：广东省大气污染物排放限值 DB44/27-2001）",
        "doc_type": "文档类型（地方标准/国家标准/法律法规/技术规范/政策文件/研究报告）",
        "issuing_authority": "发布机构",
        "main_topics": ["主题1", "主题2"],
        "keywords": ["关键词1", "关键词2", "关键词3"]
    }},
    "chunks": [
        {{
            "content": "忠实保留全部原文信息并校正错误断行、公式和表格排版；不得总结、概括或遗漏",
            "topic": "具体主题（要体现文档名称，如：DB44/27-2001工业锅炉排放限值）",
            "type": "paragraph|table|list",
            "section": "所属章节（如：第三章 排放限值）"
        }}
    ]
}}"""

        try:
            result = await self._call_llm_api(prompt, llm_mode)

            # 调试：记录原始返回内容，便于分析JSON解析失败原因
            try:
                if LLM_CHUNK_LOG_FULL:
                    result_preview = result
                else:
                    preview_len = 400
                    result_preview = (result[:preview_len] + "...") if len(result) > preview_len else result
                logger.info(
                    "llm_single_pass_raw_result_preview",
                    preview=result_preview,
                    total_length=len(result),
                    llm_mode=llm_mode,
                    filename=filename,
                )
            except Exception:
                # 日志本身不能影响主流程
                pass

            # 改进的JSON提取逻辑：优先匹配最后一个完整的JSON对象，避免匹配到思考内容
            raw_json_text = None
            parsed = None
            
            # 辅助函数：尝试修复常见的JSON格式问题
            def fix_json_common_issues(text: str) -> str:
                """修复常见的JSON格式问题"""
                # 移除单行注释（// 注释）
                text = re.sub(r'//.*?$', '', text, flags=re.MULTILINE)
                # 移除多行注释（/* 注释 */）
                text = re.sub(r'/\*.*?\*/', '', text, flags=re.DOTALL)
                # 移除尾随逗号（在 } 或 ] 之前）
                text = re.sub(r',(\s*[}\]])', r'\1', text)
                # 修复非法反斜杠转义（常见于LaTeX：\mu, \mathrm, \text 等）
                # JSON只允许 \" \\ \/ \b \f \n \r \t \uXXXX，其它如 \m 会导致 json.loads 失败
                # 这里将“不是合法JSON转义”的反斜杠补成双反斜杠：\mu -> \\mu
                text = re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', text)
                return text.strip()
            
            # 策略1：尝试从后往前找最后一个完整的JSON对象（通常思考内容在前，JSON在后）
            json_candidates = list(re.finditer(r'\{[\s\S]*\}', result))
            if json_candidates:
                # 从最后一个候选开始尝试解析
                for candidate in reversed(json_candidates):
                    candidate_text = candidate.group()
                    # 检查是否包含预期的字段（提高准确性）
                    if '"doc_context"' in candidate_text and '"chunks"' in candidate_text:
                        # 先尝试直接解析
                        try:
                            parsed = json.loads(candidate_text)
                            raw_json_text = candidate_text
                            logger.debug("llm_json_extracted_from_last_candidate", candidate_index=len(json_candidates) - json_candidates.index(candidate))
                            break
                        except json.JSONDecodeError as e:
                            # 尝试修复后解析
                            try:
                                fixed_text = fix_json_common_issues(candidate_text)
                                parsed = json.loads(fixed_text)
                                raw_json_text = fixed_text
                                logger.debug("llm_json_extracted_from_last_candidate_fixed", candidate_index=len(json_candidates) - json_candidates.index(candidate))
                                break
                            except json.JSONDecodeError:
                                continue
            
            # 策略2：如果策略1失败，尝试所有候选，找到第一个能成功解析的
            if parsed is None and json_candidates:
                for candidate in json_candidates:
                    candidate_text = candidate.group()
                    # 先尝试直接解析
                    try:
                        test_parsed = json.loads(candidate_text)
                        # 验证结构是否符合预期
                        if isinstance(test_parsed, dict) and "doc_context" in test_parsed and "chunks" in test_parsed:
                            parsed = test_parsed
                            raw_json_text = candidate_text
                            logger.debug("llm_json_extracted_from_fallback_candidate")
                            break
                    except json.JSONDecodeError:
                        # 尝试修复后解析
                        try:
                            fixed_text = fix_json_common_issues(candidate_text)
                            test_parsed = json.loads(fixed_text)
                            if isinstance(test_parsed, dict) and "doc_context" in test_parsed and "chunks" in test_parsed:
                                parsed = test_parsed
                                raw_json_text = fixed_text
                                logger.debug("llm_json_extracted_from_fallback_candidate_fixed")
                                break
                        except json.JSONDecodeError:
                            continue
            
            # 如果仍然失败，记录详细的调试信息
            if parsed is None:
                # 记录所有候选的片段和错误信息
                error_details = []
                for i, candidate in enumerate(json_candidates[:5]):  # 只记录前5个候选
                    candidate_text = candidate.group()
                    error_details.append({
                        "index": i,
                        "length": len(candidate_text),
                        "preview": candidate_text[:200] + "..." if len(candidate_text) > 200 else candidate_text,
                        "has_doc_context": '"doc_context"' in candidate_text,
                        "has_chunks": '"chunks"' in candidate_text
                    })
                
                logger.error(
                    "llm_json_parse_failed_detailed",
                    total_candidates=len(json_candidates),
                    result_length=len(result),
                    result_preview=result[:500] + "..." if len(result) > 500 else result,
                    candidates_preview=error_details
                )
                raise ValueError("LLM返回结果无法解析为JSON，请重试")
            
            # 记录提取到的JSON片段（用于调试）
            try:
                logger.info(
                    "llm_single_pass_json_snippet",
                    snippet=raw_json_text if LLM_CHUNK_LOG_FULL else ((raw_json_text[:400] + "...") if len(raw_json_text) > 400 else raw_json_text),
                    snippet_length=len(raw_json_text),
                )
            except Exception:
                pass
            doc_context = parsed.get("doc_context", {})
            doc_context["filename"] = filename
            
            chunks = []
            for i, item in enumerate(parsed.get("chunks", [])):
                chunk_content = item.get("content", "").strip()
                if chunk_content:
                    chunks.append({
                        "id": f"chunk_{i}",
                        "content": chunk_content,
                        "original_content": chunk_content,
                        "metadata": {
                            "topic": item.get("topic", ""),
                            "type": item.get("type", "paragraph"),
                            "section": item.get("section", ""),
                            "doc_context": doc_context,
                            "chunking_method": f"llm_{llm_mode}_single_pass"
                        },
                        "start_char": None,
                        "end_char": None
                    })
            
            chunks = self._merge_small_chunks(chunks, min_size=150)
            chunks = self._split_large_chunks(chunks, max_size=max(1800, chunk_size))
            if not chunks:
                raise ValueError("LLM分块结果为空，请重试")
            return chunks
            
        except Exception as e:
            logger.error(
                "llm_single_pass_failed",
                error=str(e),
                llm_mode=llm_mode,
                filename=filename,
            )
            raise RuntimeError(f"LLM分块失败: {str(e)}")

    async def _generate_doc_context_for_chunking(
        self,
        content: str,
        filename: str,
        llm_mode: str
    ) -> Dict[str, Any]:
        """
        生成文档级上下文（用于多segment分块场景）
        """
        # 取开头3000字符 + 结尾1000字符
        head = content[:3000]
        tail = content[-1000:] if len(content) > 4000 else ""
        sample = f"{head}\n...(中间省略)...\n{tail}" if tail else head
        
        prompt = f"""分析以下文档，提取关键信息用于后续分块。

文件名: {filename}

文档内容（开头和结尾）:
{sample}

## 输出要求（严格约束，务必遵守，否则系统将解析失败）
1. 只输出一个完整的JSON对象，不要输出任何其他内容（包括解释、思考过程、Markdown代码块标记等）。
2. 不要在JSON前或后添加任何文字说明。
3. 不要在JSON中加入注释。
4. 直接输出JSON，不要用```json```包裹。
5. 必须输出严格JSON：字符串中的英文双引号请使用 \\" 转义；反斜杠请使用 \\\\；不要在引号内部输出真实换行（如有需要用 \\n）。

请用JSON格式返回：
{{
    "title": "文档完整标题（如：广东省大气污染物排放限值 DB44/27-2001）",
    "doc_type": "文档类型（地方标准/国家标准/法律法规/技术规范/政策文件/研究报告/其他）",
    "issuing_authority": "发布机构（如有）",
    "main_topics": ["主题1", "主题2", "主题3"],
    "structure_hint": "文档结构说明（如：按章节组织/按附录组织/按污染物分类）",
    "keywords": ["关键词1", "关键词2", "关键词3", "关键词4", "关键词5"]
}}"""

        try:
            result = await self._call_llm_api(prompt, llm_mode)
            
            json_match = re.search(r'\{[\s\S]*\}', result)
            if json_match:
                doc_context = json.loads(json_match.group())
                doc_context["filename"] = filename
                return doc_context
                
        except Exception as e:
            logger.warning("generate_doc_context_failed", error=str(e))
        
        return {
            "filename": filename,
            "title": Path(filename).stem if filename else "",
            "doc_type": "",
            "main_topics": [],
            "keywords": []
        }

    async def _llm_chunk_segment_with_context(
        self,
        segment: str,
        chunk_size: int,
        doc_context: Dict[str, Any],
        segment_index: int,
        total_segments: int,
        llm_mode: str
    ) -> List[Dict[str, Any]]:
        """
        对单个segment进行分块（携带文档级上下文）
        """
        segment = self._preprocess_content(segment)
        
        if self._is_toc_content(segment):
            return []
        
        # 构建文档上下文提示
        doc_title = doc_context.get("title", "")
        doc_type = doc_context.get("doc_type", "")
        main_topics = ", ".join(doc_context.get("main_topics", []))
        keywords = ", ".join(doc_context.get("keywords", []))
        
        context_hint = f"""## 文档信息（重要！请在生成topic时参考）
- 文档标题: {doc_title}
- 文档类型: {doc_type}
- 主要主题: {main_topics}
- 关键词: {keywords}
- 当前位置: 第{segment_index + 1}部分，共{total_segments}部分
"""

        prompt = f"""{context_hint}

## 任务
将以下文档片段按语义分块，用于知识库检索。

## 最高优先级：内容保真与版式校正
- chunks.content 必须完整保留“当前片段”的正文信息和原有顺序，禁止总结、概括、释义、压缩、补充或推断。
- 不得省略任何正文段落、条款、定义、公式、数值、单位、注释、列表项或表格单元格。
- 除纯目录、重复页眉页脚、独立页码和能够确定的解析噪声外，当前片段的所有正文必须且只能输出一次。
- 无法确定是否属于噪声时必须保留。短条款也必须保留，不能因长度不足删除。
- 允许且必须修复纯排版错误：合并段落内错误断行、被逐字/逐字母拆行的文本、被拆开的英文单词、化学式、单位和上下标；不得改变任何事实、措辞、字符、数值、符号或顺序。
- 公式应在结构可由当前片段确定时恢复为标准 LaTeX（行内 $...$、独立 $$...$$），准确保留分式、根号、上下标、希腊字母、运算符、公式编号和变量大小写；无法确定时保留原始字符顺序，不得猜测。

## 规则
1. 分块大小是次要目标：普通正文尽量800-1500字符，最长不要超过1800字符；不得为了满足长度而删减或语义改写原文。输出不得出现由解析错误造成的一个字、字母、数字或公式符号单独占一行。
2. 只跳过纯目录、重复页眉页脚、独立页码和能够确定的解析噪声。
3. topic要具体：结合文档信息，写明"某某法/标准的某某条款"
4. 列表/步骤保持完整
5. 避免重复：本段只覆盖“当前片段”内容，不要生成前一段或后一段内容，也不要增加承接句。
6. 技术标准/规范类文档优先按章节号、条款号、表号、公式号切分；定义、评价项目、分级标准、计算公式、附录独立成块。

## 表格处理规则（重要）
如果识别到表格内容（即使OCR后格式混乱），必须：
1. 必须将能够确定行列关系的内容整理成Markdown表格，同时完整保留表名、表头、每一行、每个单元格、单位和注释，不得归纳、合并或删减；无法可靠确定行列关系时保留全部原始文字和顺序，不得臆造，如：
   | 污染物 | 限值 | 单位 |
   |--------|------|------|
   | SO2 | 50 | mg/m³ |
2. 表格前的说明（如"表1 排放限值"）与表格合并为一个chunk
3. type标记为"table"
4. 表头必须完整，不能遗漏

## 输出要求（严格约束，务必遵守，否则系统将解析失败）
1. 只输出一个完整JSON对象，不要输出任何其他内容（包括解释、思考过程、Markdown代码块标记等）。
2. 不要在JSON前或后添加任何文字说明。
3. 不要在JSON中加入注释。
4. 直接输出JSON，不要用```json```包裹。
5. 必须输出严格JSON：字符串中的英文双引号请使用 \\" 转义；反斜杠请使用 \\\\（尤其是公式/LaTeX：\\\\mu、\\\\mathrm、\\\\text）；不要在引号内部输出真实换行（如有需要用 \\n）。

## 输出JSON（只需要输出chunks，不要输出doc_context）
{{"chunks":[{{"content":"完整保留原文信息并校正错误断行、公式和表格排版；不得总结、概括或遗漏","topic":"具体主题","type":"paragraph|table|list","section":"章节"}}]}}

## 文档片段
{segment}"""

        try:
            result = await self._call_llm_api(prompt, llm_mode)
            
            json_match = re.search(r'\{[\s\S]*\}', result)
            if not json_match:
                raise ValueError(f"LLM返回结果无法解析为JSON（segment {segment_index + 1}），请重试")
            
            parsed = json.loads(json_match.group())
            
            chunks = []
            for i, item in enumerate(parsed.get("chunks", [])):
                chunk_content = item.get("content", "").strip()
                if chunk_content:
                    chunks.append({
                        "id": f"chunk_{i}",
                        "content": chunk_content,
                        "metadata": {
                            "topic": item.get("topic", ""),
                            "type": item.get("type", "paragraph"),
                            "section": item.get("section", ""),
                            "chunking_method": f"llm_{llm_mode}_contextual"
                        },
                        "start_char": None,
                        "end_char": None
                    })
            
            if not chunks:
                raise ValueError(f"LLM分块结果为空（segment {segment_index + 1}），请重试")
            chunks = self._merge_small_chunks(chunks, min_size=150)
            return self._split_large_chunks(chunks, max_size=900)
            
        except Exception as e:
            logger.error("llm_chunk_segment_failed", error=str(e), segment_index=segment_index)
            raise RuntimeError(f"LLM分块失败（segment {segment_index + 1}）: {str(e)}")

    async def _call_llm_api(self, prompt: str, llm_mode: str) -> str:
        """
        统一的LLM API调用接口
        
        Args:
            prompt: 提示词
            llm_mode: 仅支持 "online"
            
        Returns:
            LLM响应文本
        """
        if llm_mode != "online":
            raise ValueError(f"Unsupported LLM mode: {llm_mode}")
        return await self._call_online_llm(prompt)

    async def _call_online_llm(self, prompt: str) -> str:
        """Call the shared LLM service using the knowledge-base model tier."""
        tier = settings.knowledge_base_llm_model_tier
        selector = getattr(
            llm_service,
            "use_balanced_model_tier",
            None,
        ) or getattr(llm_service, "use_model_tier")
        with selector(tier):
            response = await llm_service.chat_anthropic(
                messages=[{"role": "user", "content": prompt}],
                max_tokens=LLM_CHUNK_MAX_OUTPUT_TOKENS,
                temperature=0.1,
                system=(
                    "你是知识库内容保真与版式校正分块助手。必须完整保留原文信息和顺序，禁止总结、概括、"
                    "语义改写、压缩或遗漏正文；只允许修复确定的错误断行、公式和表格排版，不得改变字符、"
                    "数值、符号或含义。只返回严格JSON，不要解释。"
                ),
            )
        stop_reason = response.get("stop_reason")
        if stop_reason in {"max_tokens", "length"}:
            raise RuntimeError(
                f"LLM document chunking response truncated (stop_reason={stop_reason})"
            )
        content = "\n".join(
            str(getattr(block, "text", ""))
            for block in response.get("content", [])
            if getattr(block, "type", None) == "text"
        ).strip()
        if not content:
            raise RuntimeError("Knowledge-base document chunking response contained no text")
        return content

    def _enhance_chunks_with_context_prefix(
        self,
        chunks: List[Dict[str, Any]],
        filename: str
    ) -> List[Dict[str, Any]]:
        """
        为分块添加上下文前缀（Contextual Chunking）
        """
        enhanced_chunks = []
        
        for chunk in chunks:
            metadata = chunk.get("metadata", {})
            doc_context = metadata.get("doc_context", {})
            
            # 构建上下文前缀
            context_parts = []
            
            # 文档标题
            title = doc_context.get("title", "") or Path(filename).stem if filename else ""
            if title:
                context_parts.append(f"来源: {title}")
            
            # 主题
            topic = metadata.get("topic", "")
            if topic:
                context_parts.append(f"主题: {topic}")
            
            # 章节
            section = metadata.get("section", "")
            if section:
                context_parts.append(f"章节: {section}")
            
            # 类型
            type_map = {"paragraph": "正文", "table": "表格", "list": "列表"}
            chunk_type = metadata.get("type", "paragraph")
            context_parts.append(f"类型: {type_map.get(chunk_type, chunk_type)}")
            
            # 构建增强后的chunk：content保持原文，embedding_text用于检索增强
            original_content = chunk.get("original_content") or chunk.get("content", "")
            enhanced_chunk = chunk.copy()
            enhanced_chunk["content"] = original_content
            enhanced_chunk["original_content"] = original_content

            if context_parts:
                context_prefix = f"[{' | '.join(context_parts)}]\n"
                enhanced_chunk["context_prefix"] = context_prefix
                enhanced_chunk["embedding_text"] = context_prefix + original_content
            else:
                enhanced_chunk["context_prefix"] = ""
                enhanced_chunk["embedding_text"] = original_content

            enhanced_chunks.append(enhanced_chunk)
        
        return enhanced_chunks

    _FULLWIDTH_ASCII_MAP = {
        **{chr(0xFF10 + i): str(i) for i in range(10)},
        **{chr(0xFF21 + i): chr(ord("A") + i) for i in range(26)},
        **{chr(0xFF41 + i): chr(ord("a") + i) for i in range(26)},
        **{
            "\uff0e": ".",
            "\uff0f": "/",
            "\uff0d": "-",
            "\uff08": "(",
            "\uff09": ")",
            "\uff05": "%",
            "\uff0b": "+",
            "\uff1d": "=",
            "\uff1c": "<",
            "\uff1e": ">",
            "\uff3c": "\\",
        },
    }

    @classmethod
    def _normalize_fullwidth_ascii(cls, content: str) -> str:
        """把全角数字/字母与常用符号转半角，保留中文标点（，；：！？）。

        部分 PDF（如 GB 3096-2008）文本层全角化，“ＧＢ３０９６”“７０”
        “４ａ类”会让 “GB 3096”“70” 等检索词完全命中不到。中文标点不在
        转换表内，正文可读性不受影响。
        """
        if not any(ch in cls._FULLWIDTH_ASCII_MAP for ch in content):
            return content
        table = str.maketrans(cls._FULLWIDTH_ASCII_MAP)
        return content.translate(table).replace("\u3000", " ")

    @staticmethod
    def _normalize_dash_in_standard_numbers(content: str) -> str:
        """把数字之间的破折号（— –）转成半角连字符。

        国标正文用 “GB 3096—2008”“GB 3096—93” 这类一字线，检索时用户
        通常输入 “GB 3096-2008”，不归一化则完全命中不到。只处理两侧都是
        数字的位置，中文正文里的 “—— 修订说明” 等不受影响。
        """
        return re.sub(r"(?<=\d)\s*[—–]\s*(?=\d)", "-", content)

    def _preprocess_content(self, content: str) -> str:
        """轻量清洗：去掉常见网页噪声、目录块和页码，不判断正文结构。"""
        import re
        
        # 统一换行并移除控制字符
        content = content.replace("\r", "")
        content = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', ' ', content)
        # 去掉不间断空格
        content = content.replace("\u00a0", " ")

        # HTML may survive parsing for uploaded web pages. Keep visible text
        # and discard elements that are never useful for retrieval.
        # Only a real HTML document (doctype or <html> root) qualifies: standards
        # such as HJ 660/HJ 212 quote XML examples (<Head>/<Data>/<Item>) and
        # mention <Body>/<script> in prose. Running BeautifulSoup on those would
        # silently strip the quoted markup that the standard itself defines.
        if re.search(r"<\s*(!doctype\s+html|html)\b", content, re.I):
            try:
                from bs4 import BeautifulSoup

                soup = BeautifulSoup(content, "html.parser")
                for node in soup(["script", "style", "nav", "header", "footer"]):
                    node.decompose()
                content = soup.get_text("\n")
            except Exception as exc:
                logger.debug("html_cleanup_skipped", error=str(exc))

        # 预防LLM直接照抄反斜杠导致JSON非法：先把反斜杠双写
        content = content.replace("\\", "\\\\")

        # 移除页码标记: <!-- 第N页 -->
        content = re.sub(r'<!--\s*第\d+页\s*-->', '', content)
        
        # 移除markdown代码块标记
        content = re.sub(r'```(?:text|markdown|latex)?\s*', '', content)
        
        # 移除单独的页码行 (如 "- 2 -", "第3页", "Page 5")
        content = re.sub(r'^\s*[-—]\s*\d+\s*[-—]\s*$', '', content, flags=re.MULTILINE)
        content = re.sub(r'^\s*第\s*\d+\s*页\s*$', '', content, flags=re.MULTILINE)
        content = re.sub(r'^\s*Page\s*\d+\s*$', '', content, flags=re.MULTILINE | re.IGNORECASE)

        # 只删除能够高置信度识别的目录行，不再通过“猜测正文起点”删除整段文本。
        # PDF 经常把章节号和标题拆成两行；旧逻辑会把表格中的“24 h 漂移”
        # 误认为正文起点，进而连同前言和前六章一起删除。目录残留只会给 LLM
        # 增加少量噪声，而误删正文无法恢复，因此这里有意采用保守策略。
        lines = content.split("\n")
        lines = [
            "目次" if line.strip() == "目" and i + 1 < len(lines) and lines[i + 1].strip() == "次" else line
            for i, line in enumerate(lines)
            if not (line.strip() == "次" and i > 0 and lines[i - 1].strip() == "目")
        ]
        toc_start = next(
            (i for i, line in enumerate(lines)
             if re.match(r"^\s*(目录|目\s*次|contents?)\s*$", line, re.I)),
            None,
        )
        if toc_start is not None:
            removable = {toc_start}
            # 目录通常位于文档前部。即使没有找到结束边界，也只逐行删除同时具备
            # “点引导符 + 末尾页码”特征的行，绝不删除两点之间的整个区间。
            scan_end = min(len(lines), toc_start + 250)
            toc_entry_pattern = re.compile(
                r"(?:\.{3,}|…{2,}).*(?:\d+|[ivxlcdm]+)\s*$",
                re.I,
            )
            split_entry_prefix_pattern = re.compile(
                r"^(?:\d+(?:\.\d+)*|前|附录\s*[A-ZＡ-Ｚ0-9一二三四五六七八九十]*)$",
                re.I,
            )
            for i in range(toc_start + 1, scan_end):
                if not toc_entry_pattern.search(lines[i].strip()):
                    continue
                removable.add(i)

                # PyMuPDF 可能把“1 适用范围……1”拆成“1”和
                # “适用范围……1”两行；只移除紧邻的纯编号/附录/“前”行。
                previous = i - 1
                while previous > toc_start and not lines[previous].strip():
                    previous -= 1
                if split_entry_prefix_pattern.fullmatch(lines[previous].strip()):
                    removable.add(previous)

            if len(removable) > 1:
                logger.debug(
                    "high_confidence_toc_lines_removed",
                    removed_line_count=len(removable),
                )
            lines = [line for i, line in enumerate(lines) if i not in removable]
            content = "\n".join(lines)
        
        # 移除连续空行（保留最多一个空行）
        content = re.sub(r'\n{3,}', '\n\n', content)
        
        return content.strip()

    def _is_toc_content(self, content: str) -> bool:
        """检测是否为目录内容"""
        # Only dotted leaders plus a trailing page reference are reliable
        # enough to classify a whole segment as a table of contents.  Counting
        # every line ending in a digit misclassifies formula- and table-heavy
        # standards as ToC and can silently produce zero chunks.
        toc_entry_pattern = re.compile(
            r"(?:\.{3,}|…{2,}).*(?:\d+|[ivxlcdm]+)\s*$",
            re.I,
        )
        
        lines = content.strip().split('\n')
        if len(lines) < 3:
            return False
        
        meaningful_lines = [line.strip() for line in lines if line.strip()]
        if len(meaningful_lines) < 3:
            return False

        toc_line_count = sum(bool(toc_entry_pattern.search(line)) for line in meaningful_lines)
        has_toc_heading = any(
            re.fullmatch(r"(?:目录|目\s*次|contents?)", line, re.I)
            for line in meaningful_lines[:20]
        )

        # A heading plus several dotted entries, or an overwhelmingly dotted
        # standalone segment, is required.  Uncertain content is retained.
        ratio = toc_line_count / len(meaningful_lines)
        return (has_toc_heading and toc_line_count >= 3 and ratio >= 0.35) or (
            toc_line_count >= 5 and ratio > 0.75
        )

    def _split_large_chunks(self, chunks: List[Dict[str, Any]], max_size: int = 900) -> List[Dict[str, Any]]:
        """按条款、段落和表格行拆分过大的LLM chunk，避免粗粒度影响召回。"""
        if not chunks:
            return chunks

        split_chunks = []
        for chunk in chunks:
            content = (chunk.get("content") or "").strip()
            if len(content) <= max_size:
                split_chunks.append(chunk)
                continue

            parts = self._split_large_chunk_content(content, max_size=max_size)
            if len(parts) <= 1:
                split_chunks.append(chunk)
                continue

            metadata = dict(chunk.get("metadata", {}) or {})
            for idx, part in enumerate(parts):
                new_chunk = chunk.copy()
                new_metadata = dict(metadata)
                topic = new_metadata.get("topic", "")
                if topic:
                    new_metadata["topic"] = f"{topic}（续{idx + 1}）"
                new_metadata["split_from"] = chunk.get("id")
                new_metadata["split_index"] = idx
                new_metadata["split_count"] = len(parts)
                new_chunk["id"] = f"{chunk.get('id', 'chunk')}_part_{idx}"
                new_chunk["content"] = part
                new_chunk["original_content"] = part
                new_chunk["metadata"] = new_metadata
                split_chunks.append(new_chunk)

        if len(split_chunks) != len(chunks):
            logger.info(
                "large_chunks_split",
                original_count=len(chunks),
                split_count=len(split_chunks),
                max_size=max_size
            )
        return split_chunks

    def _split_large_chunk_content(self, content: str, max_size: int) -> List[str]:
        """确定性拆分单个大chunk，优先保留章节/条款/表格上下文。"""
        lines = [line.rstrip() for line in content.splitlines()]
        table_lines = [line for line in lines if line.strip().startswith("|") and line.strip().endswith("|")]
        if len(table_lines) >= 4:
            return self._split_markdown_table_chunk(content, max_size=max_size)

        normalized = re.sub(
            r'\n(?=(?:第[一二三四五六七八九十百]+[章节条]|[一二三四五六七八九十]+、|\d+(?:\.\d+)*\s+|附录|附表|表\s*\d+|公式|式\s*\d+))',
            '\n\n',
            content
        )
        units = [part.strip() for part in re.split(r'\n\s*\n', normalized) if part.strip()]
        if len(units) <= 1:
            units = [part.strip() for part in re.split(r'(?<=[。；;])\s*', content) if part.strip()]

        parts = []
        current = ""
        for unit in units:
            candidate = f"{current}\n\n{unit}".strip() if current else unit
            if len(candidate) <= max_size:
                current = candidate
                continue
            if current:
                parts.append(current)
            if len(unit) <= max_size:
                current = unit
            else:
                hard_parts = [unit[i:i + max_size] for i in range(0, len(unit), max_size)]
                parts.extend(hard_parts[:-1])
                current = hard_parts[-1]
        if current:
            parts.append(current)
        return parts or [content]

    def _split_markdown_table_chunk(self, content: str, max_size: int) -> List[str]:
        """拆长Markdown表格；每段重复表名前缀和表头，保证单块可读。"""
        lines = [line.rstrip() for line in content.splitlines() if line.strip()]
        first_table_idx = next((i for i, line in enumerate(lines) if line.strip().startswith("|")), 0)
        prefix = "\n".join(lines[:first_table_idx]).strip()
        table = lines[first_table_idx:]
        if len(table) < 3:
            return [content[i:i + max_size] for i in range(0, len(content), max_size)]

        header = table[:2]
        rows = table[2:]
        parts = []
        current_rows = []
        for row in rows:
            candidate_lines = ([prefix] if prefix else []) + header + current_rows + [row]
            candidate = "\n".join(candidate_lines).strip()
            if len(candidate) <= max_size:
                current_rows.append(row)
                continue
            if current_rows:
                parts.append("\n".join(([prefix] if prefix else []) + header + current_rows).strip())
            current_rows = [row]
        if current_rows:
            parts.append("\n".join(([prefix] if prefix else []) + header + current_rows).strip())
        return parts or [content]

    def _merge_small_chunks(self, chunks: List[Dict[str, Any]], min_size: int = 150) -> List[Dict[str, Any]]:
        """合并过小的分块"""
        if not chunks:
            return chunks
        
        merged = []
        buffer = None
        
        for chunk in chunks:
            content_len = len(chunk.get("content", ""))
            
            if content_len < min_size:
                if buffer:
                    # 合并到buffer
                    buffer["content"] += "\n\n" + chunk["content"]
                    buffer["original_content"] = buffer["content"]
                    # 合并topic
                    if chunk.get("metadata", {}).get("topic"):
                        existing_topic = buffer.get("metadata", {}).get("topic", "")
                        new_topic = chunk["metadata"]["topic"]
                        if existing_topic and new_topic not in existing_topic:
                            buffer["metadata"]["topic"] = f"{existing_topic}; {new_topic}"
                else:
                    buffer = chunk.copy()
            else:
                if buffer:
                    # 先检查buffer是否足够大
                    if len(buffer.get("content", "")) >= min_size:
                        merged.append(buffer)
                    else:
                        # buffer太小，合并到当前chunk
                        chunk["content"] = buffer["content"] + "\n\n" + chunk["content"]
                        chunk["original_content"] = chunk["content"]
                    buffer = None
                merged.append(chunk)
        
        # 处理剩余的buffer
        if buffer:
            if merged and len(buffer.get("content", "")) < min_size:
                # 合并到最后一个chunk
                merged[-1]["content"] += "\n\n" + buffer["content"]
                merged[-1]["original_content"] = merged[-1]["content"]
            else:
                merged.append(buffer)
        
        return merged

    def _split_into_segments(self, content: str, max_chars: int) -> List[str]:
        """将长文档预分割成较小的片段"""
        segments = []
        
        # 先按双换行分割成段落
        paragraphs = re.split(r'\n\s*\n', content)
        
        current_segment = ""
        for para in paragraphs:
            # 表格内容（以[表格开头）尽量保持完整
            is_table = para.strip().startswith("[表格")
            if len(current_segment) + len(para) + 2 <= max_chars:
                current_segment += para + "\n\n"
            else:
                if current_segment.strip():
                    segments.append(current_segment.strip())
                # 表格内容即使超长也尽量保持完整（不按句子切分）
                if is_table:
                    # 表格直接作为一个段落，即使超长
                    if len(para) > max_chars:
                        # 如果表格实在太长，单独作为一个segment
                        segments.append(para.strip())
                        current_segment = ""
                    else:
                        current_segment = para + "\n\n"
                # 如果单个段落超长，强制按句子切分
                elif len(para) > max_chars:
                    sentences = re.split(r'([。！？.!?])', para)
                    sub_segment = ""
                    for i in range(0, len(sentences), 2):
                        sent = sentences[i]
                        if i + 1 < len(sentences):
                            sent += sentences[i + 1]
                        if len(sub_segment) + len(sent) <= max_chars:
                            sub_segment += sent
                        else:
                            if sub_segment.strip():
                                segments.append(sub_segment.strip())
                            sub_segment = sent
                    if sub_segment.strip():
                        current_segment = sub_segment + "\n\n"
                    else:
                        current_segment = ""
                else:
                    current_segment = para + "\n\n"
        
        if current_segment.strip():
            segments.append(current_segment.strip())
        
        return segments if segments else [content]


    def _create_semantic_parser(self):
        """创建语义分块解析器"""
        from llama_index.core.node_parser import SemanticSplitterNodeParser

        embed_model = self._get_embedding_model()
        return SemanticSplitterNodeParser(
            embed_model=embed_model,
            buffer_size=1,
            breakpoint_percentile_threshold=95
        )

    def _create_markdown_parser(self):
        """创建Markdown分块解析器"""
        from llama_index.core.node_parser import MarkdownNodeParser
        return MarkdownNodeParser()

    def _create_hybrid_parser(self):
        """创建混合分块解析器"""
        from llama_index.core.node_parser import HierarchicalNodeParser
        return HierarchicalNodeParser.from_defaults(
            chunk_sizes=[1024, 256, 64]
        )

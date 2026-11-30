from app.knowledge_base.document_processor import DocumentProcessor


def test_preprocess_toc_never_deletes_split_line_body_sections():
    content = """中华人民共和国国家生态环境标准
目
次
前
言........................................................ii
1
适用范围....................................................1
2
规范性引用文件..............................................1

ii
前
言
这是必须保留的前言正文。

1
适用范围
这是必须保留的第一章正文。

6
性能指标
性能指标应分别符合表2中的要求。
检测项目
7.14
24 h 漂移
20%量程

7
检测方法
这是第七章正文。
"""

    processed = DocumentProcessor()._preprocess_content(content)

    assert "这是必须保留的前言正文" in processed
    assert "这是必须保留的第一章正文" in processed
    assert "性能指标应分别符合表2中的要求" in processed
    assert "24 h 漂移" in processed
    assert "这是第七章正文" in processed
    assert "适用范围....................................................1" not in processed


def test_preprocess_keeps_uncertain_toc_text_instead_of_deleting_body_range():
    content = """目录
第一部分 说明 1
第二部分 要求 3

前言
正文开头不能被删除。

1 总则
总则的完整正文。
"""

    processed = DocumentProcessor()._preprocess_content(content)

    # 没有点引导符的非标准目录宁可残留，也不能导致正文被范围删除。
    assert "第一部分 说明 1" in processed
    assert "第二部分 要求 3" in processed
    assert "正文开头不能被删除" in processed
    assert "总则的完整正文" in processed


def test_preprocess_keeps_quoted_xml_markup_in_standards():
    content = """8.3.2 报文头
报文头在标记<Head>…..</Head>之间，其文件格式如下所示：
<?xml version="1.0" encoding="gb2312"?>
  <Head fsfid="" jsfid="" wjscsj="" jls="" />
所有的传输数据放置在标记<Data>…..</Data>之间，每条记录放在<Item>……</Item>。
附录C 给出 <script> 与 <body> 用法的说明。
"""

    processed = DocumentProcessor()._preprocess_content(content)

    assert '<?xml version="1.0" encoding="gb2312"?>' in processed
    assert "<Head" in processed and "<Data>" in processed and "<Item>" in processed
    assert "<script>" in processed and "<body>" in processed


def test_preprocess_strips_real_html_document():
    content = """<!DOCTYPE html>
<html><head><style>p{color:red}</style></head>
<body><nav>导航</nav><script>alert(1)</script><p>正文保留</p></body></html>
"""

    processed = DocumentProcessor()._preprocess_content(content)

    assert "正文保留" in processed
    assert "alert(1)" not in processed
    assert "导航" not in processed
    assert "color:red" not in processed


def test_numeric_and_formula_heavy_segment_is_not_toc():
    content = """10.1 结果计算
C
1
=
m
1
/ V
表1 测定结果
1
0.021
0.002
2
0.203
0.016
3
1.01
0.068
正文中的公式、数字和表格必须保留。
"""

    assert DocumentProcessor()._is_toc_content(content) is False


def test_dotted_contents_segment_is_toc():
    content = """目 次
前言................................ii
1 适用范围..........................1
2 规范性引用文件....................2
3 术语和定义........................3
4 方法原理..........................4
"""

    assert DocumentProcessor()._is_toc_content(content) is True


def test_fullwidth_ascii_is_normalized_for_retrieval():
    from app.knowledge_base.document_processor import DocumentProcessor

    raw = "ＧＢ３０９６—２００８ 声环境质量标准\n表１ 环境噪声限值\n４ａ类 ７０ ６０ ５０\nｄＢ（Ａ）"
    out = DocumentProcessor._normalize_fullwidth_ascii(raw)

    assert "GB3096" in out
    assert "表1" in out
    assert "4a类" in out
    assert "70 60 50" in out
    assert "dB(A)" in out
    # 中文标点不应被改动
    preserved = "中文，标点。"
    assert DocumentProcessor._normalize_fullwidth_ascii(preserved) == preserved


def test_standard_number_dash_is_normalized():
    from app.knowledge_base.document_processor import DocumentProcessor

    norm = DocumentProcessor._normalize_dash_in_standard_numbers
    assert norm("GB 3096—2008") == "GB 3096-2008"
    assert norm("GB 3096—93，GB／T 14623—93") == "GB 3096-93，GB／T 14623-93"
    # 中文正文里的一字线不应被改成连字符
    assert norm("——标准名称修订为《…》") == "——标准名称修订为《…》"

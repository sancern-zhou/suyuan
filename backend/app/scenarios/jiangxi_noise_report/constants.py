"""Small shared constants safe to import in the short-lived report sandbox."""

SCHEMA_WEEKLY = "jiangxi_noise_weekly_report/v1"
SCHEMA_MONTHLY = "jiangxi_noise_monthly_report/v1"
EVENT_WEEKLY = "jiangxi.noise.weekly.evidence_ready"
EVENT_MONTHLY = "jiangxi.noise.monthly.evidence_ready"

CITY_CODES = (
    ("360100", "南昌市"),
    ("360200", "景德镇市"),
    ("360300", "萍乡市"),
    ("360400", "九江市"),
    ("360500", "新余市"),
    ("360600", "鹰潭市"),
    ("360700", "赣州市"),
    ("360800", "吉安市"),
    ("360900", "宜春市"),
    ("361000", "抚州市"),
    ("361100", "上饶市"),
)
CITY_NAME_BY_CODE = dict(CITY_CODES)

# 平台以 dayTime_/nightTime_ 的 30~35 后缀区分功能区类别。
AREA_CLASS_SERIES = (
    ("30", "0类"),
    ("31", "1类"),
    ("32", "2类"),
    ("33", "3类"),
    ("34", "4a类"),
    ("35", "4b类"),
)
FUNCTION_AREA_LIMITS = {
    "0类": (50.0, 40.0),
    "1类": (55.0, 45.0),
    "2类": (60.0, 50.0),
    "3类": (65.0, 55.0),
    "4a类": (70.0, 55.0),
    "4b类": (70.0, 60.0),
}
FUNCTION_AREA_ORDER = ("0类", "1类", "2类", "3类", "4a类", "4b类")

SOURCE_TYPES = ("交通", "工业", "施工", "生活", "自然")

MISSING_VALUE = -99.0
DAY_WEIGHT = 0.6
NIGHT_WEIGHT = 0.4

WEEKDAYS = "一二三四五六日"

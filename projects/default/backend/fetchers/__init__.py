"""风清气智专属后台任务。"""

from .annual_ytd import AnnualYtdConsultationFileFetcher
from .consultation import ConsultationFileFetcher
from .monthly import MonthlyConsultationFileFetcher

FETCHERS = {
    "consultation": ConsultationFileFetcher,
    "monthly_consultation": MonthlyConsultationFileFetcher,
    "annual_ytd_consultation": AnnualYtdConsultationFileFetcher,
}

"""江西周报和月报的证据事件入口。"""


def register():
    from app.fetchers.jiangxi_noise_evidence import (
        build_monthly_evidence_event,
        build_weekly_evidence_event,
    )
    from app.scenarios.jiangxi_noise_report.constants import (
        EVENT_MONTHLY,
        EVENT_WEEKLY,
    )
    from app.scheduled_tasks.event_builders import register_manual_event_builder

    register_manual_event_builder(EVENT_WEEKLY, build_weekly_evidence_event)
    register_manual_event_builder(EVENT_MONTHLY, build_monthly_evidence_event)

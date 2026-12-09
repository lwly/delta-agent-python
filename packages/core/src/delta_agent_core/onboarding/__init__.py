"""项目 onboarding（T14，P1-18 F-34）：只读扫描 + LLM 草案 + 状态机。"""

from .index import (
    OnboardingState,
    confirm_drafts,
    load_state,
    maybe_onboard,
    parse_sections,
    run_onboarding,
    skip_onboarding,
)
from .scan import ScanResult, scan_project

__all__ = [
    "OnboardingState",
    "ScanResult",
    "confirm_drafts",
    "load_state",
    "maybe_onboard",
    "parse_sections",
    "run_onboarding",
    "scan_project",
    "skip_onboarding",
]

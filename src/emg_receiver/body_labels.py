"""Shared camera label modes and thresholds for live and recorded poses."""

SIT_TO_STAND = "sit_to_stand"
BEND_KNEE_TO_STAND = "bend_knee_to_stand"
DEFAULT_LABEL_MODE = SIT_TO_STAND
STANDING = "STANDING"
SITTING = "SITTING"
BEND_KNEE = "BEND_KNEE"
UNKNOWN = "UNKNOWN"
STANDING_KNEE_ANGLE_DEGREES = 135.0
BEND_KNEE_STANDING_DEGREES = 130.0
RISE_LOOKBACK_NS = 700_000_000
# Stand-to-sit onset: earliest hip angle below this within the lookback.
SIT_LOOKBACK_NS = 1_500_000_000
SIT_ONSET_HIP_DEGREES = 160.0
# Stairs step-down onset (STANDING -> BEND_KNEE): same rule, own window and threshold.
STEP_DOWN_LOOKBACK_NS = RISE_LOOKBACK_NS
STEP_DOWN_ONSET_HIP_DEGREES = 165.0

LABEL_MODES = {
    SIT_TO_STAND: {
        "id": SIT_TO_STAND,
        "label": "髖關節起立／坐下（原模式）",
        "description": "沿用原姿態判定與髖角最低點回溯，儲存坐下 → 起立事件。",
        "from_state": SITTING,
        "event_label": "RISE",
        "summary_key": "sit_to_stand_count",
        "angle_field": "hip_angle",
        "angle_label": "HIP",
        "state_label": f"{STANDING_KNEE_ANGLE_DEGREES:g}° SITTING / STANDING",
        "lowering": {
            "event_label": "SIT",
            "to_state": SITTING,
            "lookback_ns": SIT_LOOKBACK_NS,
            "onset_hip_degrees": SIT_ONSET_HIP_DEGREES,
        },
    },
    BEND_KNEE_TO_STAND: {
        "id": BEND_KNEE_TO_STAND,
        "label": "膝蓋彎曲／站立（模擬樓梯）",
        "description": (
            f"取左右膝較小角度；>{BEND_KNEE_STANDING_DEGREES:g}° 為 STANDING，否則 BEND KNEE。"
            f"上樓（BEND KNEE → STANDING）回溯 {RISE_LOOKBACK_NS / 1_000_000_000:g} 秒取膝角最小影格的時間；"
            f"下樓（STANDING → BEND KNEE）回溯 {STEP_DOWN_LOOKBACK_NS / 1_000_000_000:g} 秒取髖角第一次 "
            f"< {STEP_DOWN_ONSET_HIP_DEGREES:g}° 的影格。"
        ),
        "from_state": BEND_KNEE,
        "event_label": "BEND KNEE → STANDING",
        "summary_key": "bend_knee_to_standing_count",
        "angle_field": "knee_angle",
        "angle_label": "MIN KNEE",
        "state_label": "BEND KNEE / STANDING",
        "lowering": {
            "event_label": "STANDING → BEND KNEE",
            "to_state": BEND_KNEE,
            "lookback_ns": STEP_DOWN_LOOKBACK_NS,
            "onset_hip_degrees": STEP_DOWN_ONSET_HIP_DEGREES,
        },
    },
}


def body_state_from_knee_angle(knee_angle: float) -> str:
    return STANDING if knee_angle >= STANDING_KNEE_ANGLE_DEGREES else SITTING


def bent_knee_state(left_angle: float | None, right_angle: float | None) -> tuple[str, float | None]:
    if left_angle is None or right_angle is None:
        return UNKNOWN, None
    angle = min(left_angle, right_angle)
    return (STANDING if angle > BEND_KNEE_STANDING_DEGREES else BEND_KNEE), angle


def session_label_mode(manifest: dict) -> str:
    return manifest.get("settings", {}).get("plugin_settings", {}).get("mediapipe_body_state", {}).get(
        "label_mode", DEFAULT_LABEL_MODE,
    )

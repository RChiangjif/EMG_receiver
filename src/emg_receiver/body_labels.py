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
    },
    BEND_KNEE_TO_STAND: {
        "id": BEND_KNEE_TO_STAND,
        "label": "膝蓋彎曲／站立（模擬樓梯）",
        "description": f"取左右膝較小角度；>{BEND_KNEE_STANDING_DEGREES:g}° 為 STANDING，否則 BEND KNEE。BEND KNEE → STANDING 時，回溯 {RISE_LOOKBACK_NS / 1_000_000_000:g} 秒取髖關節角度最低影格的時間。",
        "from_state": BEND_KNEE,
        "event_label": "BEND KNEE → STANDING",
        "summary_key": "bend_knee_to_standing_count",
        "angle_field": "knee_angle",
        "angle_label": "MIN KNEE",
        "state_label": "BEND KNEE / STANDING",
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

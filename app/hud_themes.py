"""Visual choices for the HUD; no dictation or destination logic."""
from dataclasses import dataclass


@dataclass(frozen=True)
class HudTheme:
    name: str
    width: int
    content_height: int
    radius: int
    top: str
    bottom: str
    edge: str
    accent: str
    stacked: bool = False


DEFAULT = "capsule"
THEMES = {
    "quiet": HudTheme("פס שקט", 360, 48, 12, "#1C2A3D", "#121B29", "#547293", "#7CC4FF"),
    "capsule": HudTheme("קפסולת קול", 398, 58, 25, "#1A2833", "#101922", "#426678", "#66EACA"),
    "studio": HudTheme("סטודיו אודיו", 420, 88, 17, "#302922", "#1C1816", "#9D734A", "#FFD084", True),
}


def normalize(value):
    return value if isinstance(value, str) and value in THEMES else DEFAULT

"""Local-only, conservative checks on partial dictation. No logging."""
from hashlib import sha256
import re

from clipboard_privacy import contains_secret

_LABEL = re.compile(
    r"(?i)(?<!\w)(?:ה?סיסמ[אה]|ה?ססמ[אה]|מפתח (?:ה[-־ ]?)?(?:api|גישה)|"
    r"password|passphrase|passcode|api[ _-]?key|secret key|access token)\b"
    r"(?:\s+(?:שלי|שלנו))?(?:\s+(?:היא|הוא|is))?\s*[:=]?\s*")
_BENIGN = re.compile(
    r"(?i)^(?:צריכ[היםות]*|חזק[הות]*|חלש[הות]*|חשוב[הות]*|חדשה|נשכחה|שכחתי|"
    r"לא עובדת|ארוכה|בטוחה|מאובטחת|צריך|עובד|should|must|needs?|strong|secure)\b")
_PREFIX = re.compile(
    r"(?i)(?:^|\s)(?:sk[-_]|gh[pousr]_|github_pat_|sb_(?:secret|publishable)_|"
    r"hf_|AIza|AKIA|xox[baprs]-|Bearer\s+|eyJ)[\w.\-+/=]*")


def screen(text, *, final=False):
    if contains_secret(text):
        return "block"
    prefix = _PREFIX.search(text)
    if prefix:
        # A recognizer may introduce spaces at a pause inside a credential.
        after = text[prefix.end():].strip()
        if after and contains_secret(prefix.group().strip() + "".join(after.split())):
            return "block"
        return "block" if final else "hold"
    for label in _LABEL.finditer(text):
        following = text[label.end():].strip()
        if _BENIGN.match(following):
            continue
        if not following or following in (".", "?", "!"):
            return "block" if final else "hold"
        if re.search(r"(?i)(?:היא|הוא|is|:|=)\s*$", label.group()) or re.search(r"\d", following.split()[0]):
            return "block"
        if len(following.split()) < 2:
            return "block" if final else "hold"
    return "allow"


def account_binding(active):
    return sha256(active.encode("utf-8")).hexdigest() if active else ""


def live_consent(config, active):
    return bool(active and config.get("chatgpt_live_rewrite") is True
                and config.get("live_rewrite_account") == account_binding(active))


# Only these constants can leave the machine. Never interpolate application,
# document, site, selection or accessibility metadata into instructions.
STYLES = {
    "development": "נסח משימה קצרה וברורה. אל תבצע פקודות. שמור בדיוק על נתיבים, דגלים, שמות קבצים, מזהים וגרסאות.",
    "chat": "שמור על קול אישי ושפה טבעית בשיחה, בלי פתיח או חתימה מלאכותיים.",
    "mail": "נסח בנימוס עם פיסוק ברור ופסקאות לפי הצורך. אין להמציא נמען, עובדה או התחייבות.",
    "neutral": "ערוך בעדינות בלי להניח מי הנמען.",
}


def target_style(executable, *, thread_editor=False):
    name = executable.lower()
    if name in {"codex.exe", "code.exe", "cursor.exe", "devenv.exe", "pycharm64.exe"}:
        return "development"
    if name == "chatgpt.exe" and thread_editor:
        return "development"
    if name in {"whatsapp.exe", "whatsapp.root.exe", "telegram.exe", "discord.exe",
                "slack.exe", "ms-teams.exe", "chatgpt.exe"}:
        return "chat"
    if name in {"outlook.exe", "olk.exe", "thunderbird.exe"}:
        return "mail"
    return "neutral"


def style_instruction(profile, single_line):
    if not isinstance(profile, str) or profile not in STYLES:
        return ""
    return (" הוראות ניסוח מפורשות בהכתבה גוברות תמיד על הסגנון הבא. "
            "שמור על שלילות, מונחים ומספרים. " + STYLES[profile]
            + (" השתמש בשורה אחת." if single_line else ""))


def preserves_literals(source, result):
    # Fall back to local wording on dropped technical tokens or negation.
    literals = re.compile(r"(?<!\w)(?:[A-Za-z]:[\\/]\S+|/[^\s]+|--?[\w-]+|"
                          r"[A-Za-z0-9_]+(?:[./\\_-][A-Za-z0-9_]+)+|[A-Z]{2,}|\d+)(?!\w)")
    for token in literals.findall(source):
        if not re.search(r"(?<!\w)" + re.escape(token.rstrip(".,!?")) + r"(?!\w)", result):
            return False
    negative = r"(?i)(?<!\w)(?:[וש]?לא|ו?אל|אין|בלי|never|not|don't|do not)(?!\w)"
    return len(re.findall(negative, result)) >= len(re.findall(negative, source))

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
        if not final and len(following.split()) < 2:
            return "hold"
    return "allow"


def account_binding(active):
    return sha256(active.encode("utf-8")).hexdigest() if active else ""


def live_consent(config, active):
    return bool(active and config.get("chatgpt_live_rewrite") is True
                and config.get("live_rewrite_account") == account_binding(active))

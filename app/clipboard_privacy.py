"""Local, Qt-free screening for recognized text.

Reject the whole item rather than retaining a partly redacted credential. This
is a conservative syntax filter, not a password detector: arbitrary passwords,
unknown token formats, images and encoded/obfuscated secrets can be missed.
Never log a match or return credential fragments to callers.
"""
import csv
import re
from urllib.parse import unquote


_TOKEN_PATTERNS = tuple(re.compile(pattern) for pattern in (
    # Supabase API keys (including publishable keys as a privacy preference),
    # management access tokens, and OAuth tokens. Match inside snippets, too.
    r"sb_(?:secret|publishable)_[A-Za-z0-9_-]{12,}",
    r"sb[pour]_[A-Za-z0-9_-]{24,}",
    # Other common provider tokens without a label or Authorization header.
    r"AIza[A-Za-z0-9_-]{35}",
    r"(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}",
    r"(?:gsk_|hf_|npm_|pplx-|xai-)[A-Za-z0-9_-]{24,}",
    # GitHub classic/OAuth/app tokens and fine-grained personal access tokens.
    r"gh[pousr]_[A-Za-z0-9]{36,}(?![A-Za-z0-9_])",
    r"github_pat_[A-Za-z0-9_]{60,}(?![A-Za-z0-9_])",
    # Telegram: a full 35-character tail beginning with A, including API URLs.
    # The end guard prevents matching a prefix of ordinary delivery-ID hashes.
    r"(?<![0-9])[0-9]{6,16}:A[A-Za-z0-9_-]{34}(?![A-Za-z0-9_-])",
    # Meta Graph access tokens have no fixed total length.
    r"(?<![A-Za-z0-9_])EAA[A-Za-z0-9]{40,}(?![A-Za-z0-9_])",
    # Common OpenAI-style secret keys, AWS access-key IDs and Slack tokens.
    r"(?:(?<![A-Za-z0-9_])sk-|sk-(?:proj|ant|or|svcacct)-)[A-Za-z0-9_-]{20,}",
    r"(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9_])",
    r"(?<![A-Za-z0-9_])xox[baprs]-[A-Za-z0-9-]{20,}",
    # Cloud infrastructure, developer tools, CI and package registries.
    r"(?:cf[ua]t_|do[por]_v1_|vcp_|dckr_pat_|sntry[su]_|lin_api_|"
    r"shp(?:at|ca|pa|ss)_|ntn_|whsec_|pypi-AgEI|(?:sk|rk)_org_)[A-Za-z0-9_-]{20,}",
    r"gl(?:pat|rt|rtr|ptt|oas|dt|cbt|jsrt|ft|imt|agent|wt|soat|ffct|hcat)-[A-Za-z0-9_-]{16,}",
    r"(?<!\w)[A-Za-z0-9]{75}(?:AZDO[A-Za-z0-9]|[A-Za-z0-9]AZDO)[A-Za-z0-9]{4}(?!\w)",
    r"(?<!\w)(?:AQ\.|ya29\.|GOCSPX-|1//)[A-Za-z0-9_.-]{20,}",
    r"(?i)[?&]sig=[A-Za-z0-9%_+/-]{32,}={0,2}(?=&|\s|$)",
    # Messaging, mail, incoming webhooks and OTP provisioning.
    r"(?:xapp-|xoxe[.-])[\w.-]{20,}",
    r"SG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}",
    r"(?<!\w)re_[A-Za-z0-9]{8}_[A-Za-z0-9]{20,}",
    r"(?i)\bhooks\.slack(?:-gov)?\.com/services/[\w-]+/[\w-]+/[\w-]{16,}",
    r"(?i)\bdiscord(?:app)?\.com/api(?:/v\d+)?/webhooks/\d{15,22}/[\w.-]{30,}",
    r"(?i)\botpauth://[ht]otp/[^\s?#]*\?[^\s#]*\bsecret=[A-Z2-7]{8,}",
    # Signed JWTs: require the JSON base64 prefix for header and payload.
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{16,}",
    r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----",
    r"(?i)\b(?:Bearer|Basic)[ \t]+[A-Za-z0-9_+/=-]{16,}",
    # User/password URLs; ordinary URLs and email addresses remain eligible.
    r"(?i)\b(?:https?|ftp|postgres(?:ql)?|mysql|mariadb|sftp|smtps?|mssql|sqlserver|mongodb(?:\+srv)?|rediss?|amqps?)://[^\s/@:]*:[^\s/@]+@",
))

# Keep contextual rules separate from provider signatures used for cleanup.
# Bound optional prefixes to avoid quadratic rescanning of large snippets.
_ASSIGNMENT = re.compile(
    r"(?i)(?<!\w)(?:[a-z0-9]{1,32}[_-]){0,8}"
    r"(?:(?P<password>password|passwd|pwd|passphrase|passcode|סיסמ[אה]|ססמ[אה])|"
    r"api[ _-]?(?:key|token|secret)|(?:access|refresh|auth|bot|id|session|personal_access)[ _-]?token|"
    r"client[ _-]?secret|secret[ _-]?(?:access[ _-]?)?key|service[ _-]?role[ _-]?key|"
    r"supabase[_-]?(?:anon[_-]?)?key|jwt[_-]?secret|accountkey|sharedaccesskey|"
    r"private[_-]?key|webhook[_-]?secret|token|secret|מפתח[ ]?api)"
    r"""["']?\s*[:=]\s*(?:"([^"\r\n]+)"|'([^'\r\n]+)'|([^\s,;'"&]+))"""
)
_LITERAL = re.compile(r"[A-Za-z0-9_+/.=:-]{8,}")
_REFERENCE = re.compile(
    r"(?i)(?:\$\{?[\w.]+\}?|<[^>]+>|(?:process\.env|os\.environ|env)\b.*|"
    r"[\w.]+\([^)]*\)|example|placeholder|your[_-]?(?:password|token|api_key)|null|none|true|false|\*+)"
)
_EMAIL_PAIR = re.compile(
    r"(?im)^[ \t]*[^\s@:,|]{1,128}@[\w.-]{1,253}\.[a-z]{2,63}"
    r"(?:[ \t]*[:|][ \t]*|\t+|[ \t]*\r?\n[ \t]*)([^\s]{4,512})[ \t]*\r?$"
)
_LOGIN_PAIR = re.compile(r"(?m)^[\w.@-]{1,128}(?:[:|\t]|\r?\n)(?=(\S{8,512})\r?$)")
_PASSWORD_HEADER = re.compile(r"(?i)password|passwd|סיסמ[אה]")
_LOGIN_FIELDS = {"username", "login_username", "url", "login_uri", "email", "שם משתמש"}
_PASSWORD_FIELDS = {"password", "login_password", "passwd", "סיסמה", "סיסמא"}


def _has_password_columns(text):
    """Recognize password-manager exports, including quoted CSV fields."""
    if "\n" not in text or not _PASSWORD_HEADER.search(text):
        return False
    lines = text.splitlines()
    for delimiter in (",", "\t", ";"):
        if delimiter not in text:
            continue
        columns = []
        try:
            for row in csv.reader(lines, delimiter=delimiter):
                if columns and any(i < len(row) and row[i].strip() for i in columns):
                    return True
                if not columns and len(row) > 1:
                    header = [field.strip().lower() for field in row]
                    if _LOGIN_FIELDS.intersection(header):
                        columns = [i for i, field in enumerate(header) if field in _PASSWORD_FIELDS]
        except csv.Error:
            if columns:
                return True
    return False


def _looks_like_password(value):
    # Only a single copied value. Do not classify prose, email, file paths,
    # bare hexadecimal hashes or UUIDs solely by their length.
    if not 8 <= len(value) <= 512 or any(c.isspace() for c in value):
        return False
    if ("://" in value or re.match(r"^(?:[a-zA-Z]:[\\/]|\\\\|/|\./|\.\./)", value)
            or re.fullmatch(r"[^@]+@[\w.-]+\.[A-Za-z]{2,}", value)
            or re.fullmatch(r"[a-fA-F0-9-]{24,}", value)):
        return False
    upper = any(c.isupper() for c in value)
    lower = any(c.islower() for c in value)
    digit = any(c.isdigit() for c in value)
    symbol = any(c in "!@#$%^&*+=?~|{}[]<>" for c in value)
    if value.startswith(("<", "sourceMessageId=", "deliveryId=")):
        return False
    if upper and lower and symbol and len(value) >= 12 and len(set(value)) >= 8:
        if sum(c in "!@#$%^&*+=?~|" for c in value) >= 2:
            return True
    if upper and lower and digit and len(set(value)) >= 6:
        if (len(value) >= 12 and re.search(r"\d.*[a-zA-Z]", value)
                and any(c in "._-," for c in value) and not value.endswith((".py", ".txt", ".md", ".json"))):
            return True
        if (len(value) >= 16 and value.isalnum() and len(set(value)) >= 12
                and len(re.findall(r"\d[a-zA-Z]", value)) >= 2):
            return True
    if symbol and digit and (upper or lower) and len(set(value)) >= 6:
        return True
    return (len(value) >= 28 and upper and lower and digit and len(set(value)) >= 12
            and re.fullmatch(r"[A-Za-z0-9_+/=-]+", value) is not None)


_INVISIBLE = re.compile(r"[\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]")


def _has_signature(value):
    return any(pattern.search(value) for pattern in _TOKEN_PATTERNS)


def _has_context(text):
    # Avoid expensive label and login searches in separator-free text.
    assignments = _ASSIGNMENT.finditer(text) if ":" in text or "=" in text else ()
    for match in assignments:
        value = next(group for group in match.groups()[1:] if group is not None)
        if _REFERENCE.fullmatch(value):
            continue
        if match["password"]:
            # A literal password label is itself strong evidence, even for a
            # short PIN or a passphrase whose first word is only one letter.
            if value not in {"=", "==", ">", "{"}:
                return True
        elif _LITERAL.fullmatch(value) and (
            len(value) >= 24 or
            (any(c.isalpha() for c in value) and any(c.isdigit() for c in value))
        ):
            return True
    if not any(separator in text for separator in (":", "\n", "|", "\t")):
        return False
    email_pairs = _EMAIL_PAIR.finditer(text) if "@" in text else ()
    for match in email_pairs:
        value = match[1]
        if (not _REFERENCE.fullmatch(value) and "://" not in value
                and not re.fullmatch(r"[^@]+@[\w.-]+\.[a-zA-Z]{2,}", value)):
            return True
    if any(_looks_like_password(m[1]) for m in _LOGIN_PAIR.finditer(text)):
        return True
    return _has_password_columns(text)


def contains_secret(text: str) -> bool:
    """Whether text contains a recognizable credential; no I/O or Qt imports.

    One URL-decoding pass also catches credentials copied in query strings.
    Generic assignments need a literal with letters and digits, or a long
    (24+ character) literal. This avoids blocking ordinary code identifiers.
    """
    # Direction controls and zero-width characters can be introduced by RTL
    # editors. Normalize only the inspection copy, never the delivered text.
    plain = _INVISIBLE.sub("", text)
    if _looks_like_password(plain.strip()) or _has_signature(plain) or _has_context(plain):
        return True
    # Also inspect the original above: a percent escape inside a literal
    # password may decode into a delimiter or whitespace.
    decoded = unquote(plain)
    if decoded == plain:
        return False
    decoded = _INVISIBLE.sub("", decoded)
    return _looks_like_password(decoded.strip()) or _has_signature(decoded) or _has_context(decoded)

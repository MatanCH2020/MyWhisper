"""Local, Qt-free screening for new clipboard-history text.

Reject the whole item rather than retaining a partly redacted credential. This
is a conservative syntax filter, not a password detector: arbitrary passwords,
unknown token formats, images and encoded/obfuscated secrets can be missed.
Never log a match or return credential fragments to callers.
"""
import re
from urllib.parse import unquote


_TOKEN_PATTERNS = tuple(re.compile(pattern) for pattern in (
    # GitHub classic/OAuth/app tokens and fine-grained personal access tokens.
    r"(?<![A-Za-z0-9_])gh[pousr]_[A-Za-z0-9]{36,}(?![A-Za-z0-9_])",
    r"(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{60,}(?![A-Za-z0-9_])",
    # Telegram: a full 35-character tail beginning with A, including API URLs.
    # The end guard prevents matching a prefix of ordinary delivery-ID hashes.
    r"(?<![0-9])[0-9]{6,16}:A[A-Za-z0-9_-]{34}(?![A-Za-z0-9_-])",
    # Meta Graph access tokens have no fixed total length.
    r"(?<![A-Za-z0-9_])EAA[A-Za-z0-9]{40,}(?![A-Za-z0-9_])",
    # Common OpenAI-style secret keys, AWS access-key IDs and Slack tokens.
    r"(?<![A-Za-z0-9_])sk-(?:(?:proj|svcacct)-)?[A-Za-z0-9_-]{20,}",
    r"(?<![A-Za-z0-9_])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9_])",
    r"(?<![A-Za-z0-9_])xox[baprs]-[A-Za-z0-9-]{20,}",
    # Signed JWTs: require the JSON base64 prefix for header and payload.
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{16,}",
    r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----",
    r"(?i)\b(?:Bearer|Basic)[ \t]+[A-Za-z0-9_+/=-]{16,}",
    # User/password URLs; ordinary URLs and email addresses remain eligible.
    r"(?i)\b(?:https?|ftp|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqps?)://[^\s/@:]+:[^\s/@]+@",
))

# Literal credential assignments in shell/env/JSON/config or URL query strings.
# Do not match variable references, calls or ordinary prose mentioning a token.
_ASSIGNMENT = re.compile(
    r"(?i)(?<![\w])(?:[A-Za-z0-9]{1,32}[_-]){0,8}"
    r"(?:api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
    r"client[_-]?secret|secret[_-]?key|password|passwd|bot[_-]?token)"
    r"[\"']?\s*[:=]\s*"
    r"(?:\"(?P<double>[^\"\r\n]+)\"|'(?P<single>[^'\r\n]+)'|"
    r"(?P<bare>[A-Za-z0-9_+/.=:-]+)(?=$|[\s&,;}]))"
)
_LITERAL = re.compile(r"[A-Za-z0-9_+/.=:-]{8,}")


def contains_secret(text: str) -> bool:
    """Whether text contains a recognizable credential; no I/O or Qt imports.

    One URL-decoding pass also catches credentials copied in query strings.
    Generic assignments need a literal with letters and digits, or a long
    (24+ character) literal. This avoids blocking ordinary code identifiers.
    """
    decoded = unquote(text)
    if any(pattern.search(decoded) for pattern in _TOKEN_PATTERNS):
        return True
    for match in _ASSIGNMENT.finditer(decoded):
        value = next(group for group in match.groups() if group is not None)
        if _LITERAL.fullmatch(value) and (
            len(value) >= 24 or
            (any(c.isalpha() for c in value) and any(c.isdigit() for c in value))
        ):
            return True
    return False

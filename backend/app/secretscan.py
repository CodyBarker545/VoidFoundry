"""Credential-value detection for text leaving the machine or entering a patch.

Narrower than knowledge.SENSITIVE (which also rejects documents that merely talk about
passwords): this looks for things shaped like actual secret values.
"""
import re

SECRET_VALUE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:sk|rk|pk)-(?:live|test|proj|ant)?[-_]?[A-Za-z0-9_-]{16,}"
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"
    r"|\bAKIA[A-Z0-9]{16}\b|\bAIza[0-9A-Za-z_-]{30,}"
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}"
    r"|(?i:\bbearer\s+[A-Za-z0-9._~+/=-]{20,})"
    r"|(?i:\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret)"
    r"\s*[:=]\s*[\"']?[^\s\"']{6,})"
)


def find_secret(text: str) -> bool:
    return bool(SECRET_VALUE.search(text))

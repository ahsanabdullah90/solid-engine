from __future__ import annotations

import re
from pathlib import Path

SENSITIVE_PATTERNS = re.compile(
    r"(passport|cnic|nadra|ssn|social.?security|iban|routing.?number|bank.?statement|"
    r"tax.?return|medical|prescription|lab.?report|password|recovery.?key|private.?key)",
    re.IGNORECASE,
)


def is_text_sensitive(text: str) -> bool:
    """True if any sensitive keyword appears anywhere in the text (no length limit)."""
    return bool(SENSITIVE_PATTERNS.search(text))


def cloud_filename(name: str) -> str:
    """File name only, for cloud payloads: folders and the user's name are removed."""
    base = Path(name.replace("\\", "/")).name
    user = Path.home().name
    if user and len(user) >= 3:
        base = re.sub(re.escape(user), "[user]", base, flags=re.IGNORECASE)
    return base


def is_private_content(
    local_only: bool,
    text: str,
    category_sensitive: bool = False,
    private_categories_stay_local: bool = True,
) -> bool:
    """Single rule for whether a file must stay on this computer."""
    if local_only:
        return True
    if is_text_sensitive(text):
        return True
    return bool(category_sensitive and private_categories_stay_local)
